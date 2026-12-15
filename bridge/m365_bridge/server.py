"""OpenAI-compatible HTTP endpoint (127.0.0.1 only) in front of the Bridge.

Playwright's sync API must stay on the thread that started it, so every Copilot call runs on one worker thread;
HTTP handler threads hand requests to it and wait. While a reply is pending, streaming responses send SSE comments so
the client does not time out.
"""
from __future__ import annotations

import json

import queue
import threading
import time
import traceback
import uuid
from concurrent.futures import Future, TimeoutError as FutureTimeout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from m365_cli import log
from m365_cli.backends.base import BackendError

_log = log.get("bridge")
KEEPALIVE_SECS = 10


class Worker(threading.Thread):
    """Owns the backend (created by `factory` on this thread) and runs jobs one at a time."""

    def __init__(self, factory):
        super().__init__(daemon=True, name="copilot-worker")
        self.factory = factory
        self.jobs: queue.Queue = queue.Queue()
        self.ready = Future()
        self.bridge = None

    def run(self):
        try:
            self.bridge = self.factory()
            self.ready.set_result(True)
        except BaseException as ex:  # noqa: BLE001
            self.ready.set_exception(ex)
            return
        while True:
            fn, fut = self.jobs.get()
            if fn is None:
                break
            if not fut.set_running_or_notify_cancel():
                continue
            try:
                fut.set_result(fn(self.bridge))
            except BaseException as ex:  # noqa: BLE001
                fut.set_exception(ex)

    def submit(self, fn) -> Future:
        fut = Future()
        self.jobs.put((fn, fut))
        return fut

    def stop(self):
        self.jobs.put((None, None))


def _tokens(chars: int) -> int:
    return max(1, chars // 4)


def make_handler(worker: Worker, models: list):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):
            _log.debug("http: " + fmt, *args)

        # ---------------------------------------------------------- helpers
        def _json(self, code: int, obj: dict):
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _error(self, code: int, msg: str):
            self._json(code, {"error": {"message": msg, "type": "m365_bridge_error", "code": code}})

        # ---------------------------------------------------------- routes
        def do_GET(self):
            path = self.path.split("?")[0].rstrip("/")
            if path in ("/v1/models", "/models"):
                self._json(200, {"object": "list", "data": [
                    {"id": m, "object": "model", "created": 0, "owned_by": "microsoft-365-copilot"} for m in models]})
            elif path in ("/health", "/v1/health"):
                self._json(200, {"ok": True, "ready": worker.ready.done() and not worker.ready.exception()})
            else:
                self._error(404, f"no route {self.path}")

        def do_POST(self):
            path = self.path.split("?")[0].rstrip("/")
            if path not in ("/v1/chat/completions", "/chat/completions"):
                self._error(404, f"no route {self.path}")
                return
            try:
                req = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            except ValueError:
                self._error(400, "invalid JSON")
                return
            model = req.get("model") or (models[0] if models else "copilot")
            _log.info("request: %d messages, %d tools, stream=%s", len(req.get("messages") or []),
                      len(req.get("tools") or []), bool(req.get("stream")))
            fut = worker.submit(lambda b: b.complete(req))
            if req.get("stream"):
                self._stream(fut, model, req)
            else:
                self._plain(fut, model)

        # ---------------------------------------------------------- responses
        def _result(self, fut):
            try:
                return fut.result(), None
            except BackendError as ex:
                return None, str(ex)
            except Exception as ex:  # noqa: BLE001
                _log.error("bridge failure: %s", traceback.format_exc())
                return None, f"{type(ex).__name__}: {ex}"

        @staticmethod
        def _tool_calls(res):
            return [{"id": c.id, "type": "function",
                     "function": {"name": c.name, "arguments": json.dumps(c.args, ensure_ascii=False)}}
                    for c in res.calls]

        def _plain(self, fut, model):
            res, err = self._result(fut)
            if err:
                self._error(502, err)
                return
            msg = {"role": "assistant", "content": res.text or None}
            if res.calls:
                msg["tool_calls"] = self._tool_calls(res)
            self._json(200, {
                "id": "chatcmpl-" + uuid.uuid4().hex, "object": "chat.completion", "created": int(time.time()),
                "model": model,
                "choices": [{"index": 0, "message": msg, "finish_reason": "tool_calls" if res.calls else "stop"}],
                "usage": {"prompt_tokens": _tokens(res.prompt_chars), "completion_tokens": _tokens(res.reply_chars),
                          "total_tokens": _tokens(res.prompt_chars) + _tokens(res.reply_chars)}})

        def _stream(self, fut, model, req):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            cid, created = "chatcmpl-" + uuid.uuid4().hex, int(time.time())

            def send(obj):
                self.wfile.write(b"data: " + json.dumps(obj, ensure_ascii=False).encode("utf-8") + b"\n\n")
                self.wfile.flush()

            def chunk(delta, finish=None, usage=None):
                d = {"id": cid, "object": "chat.completion.chunk", "created": created, "model": model,
                     "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
                if usage is not None:
                    d["usage"] = usage
                send(d)

            try:
                chunk({"role": "assistant", "content": ""})
                while True:
                    try:
                        fut.result(timeout=KEEPALIVE_SECS)
                        break
                    except FutureTimeout:
                        try:
                            self.wfile.write(b": copilot is still answering\n\n")
                            self.wfile.flush()
                        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                            _log.info("client closed the stream (stopped in OpenCode): stopping Copilot")
                            if not fut.cancel() and worker.bridge is not None:
                                worker.bridge.cancel()
                            return
                    except Exception:  # noqa: BLE001  (error: reported below)
                        break
                res, err = self._result(fut)
                if err:
                    send({"error": {"message": err, "type": "m365_bridge_error"}})
                    self.wfile.write(b"data: [DONE]\n\n")
                    return
                if res.text:
                    chunk({"content": res.text})
                for i, tc in enumerate(self._tool_calls(res)):
                    chunk({"tool_calls": [{"index": i, **tc}]})
                usage = {"prompt_tokens": _tokens(res.prompt_chars), "completion_tokens": _tokens(res.reply_chars),
                         "total_tokens": _tokens(res.prompt_chars) + _tokens(res.reply_chars)}
                chunk({}, "tool_calls" if res.calls else "stop",
                      usage if (req.get("stream_options") or {}).get("include_usage") else None)
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                _log.warning("client closed the stream before the reply was sent")

    return Handler


def serve(worker: Worker, host: str, port: int, models: list) -> ThreadingHTTPServer:
    httpd = ThreadingHTTPServer((host, port), make_handler(worker, models))
    httpd.daemon_threads = True
    return httpd
