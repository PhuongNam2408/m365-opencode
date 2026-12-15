"""m365-opencode: OpenCode with Microsoft 365 Copilot (through Edge) as its model.

    m365-opencode [opencode args]   start OpenCode (starts the bridge in a minimized window when needed)
    m365-opencode login             open Edge (visible) so you sign in once; password/MFA are yours to type
    m365-opencode serve [--port N]  only the bridge: http://127.0.0.1:N/v1 (Edge hidden; --show to watch it)
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import sys
from pathlib import Path

from m365_cli import log, paths
from m365_cli.backends.base import BackendError

from .core import Bridge
from .server import Worker, serve

DEFAULT_PORT = 4143
# OpenCode model id -> Copilot model picker name ("" = "model"/"model_fallbacks" from the config)
DEFAULT_MODELS = {"copilot": "", "opus": "Opus 5.5", "sonnet": "Sonnet 5.5", "gpt": "GPT-6.2 Sol", "auto": "Auto"}
VERSION = "0.1.0"


def load_config(path: str | None) -> dict:
    """--config, else bridge.json next to the program, else <user dir>/bridge.json, else defaults."""
    for p in ([Path(path)] if path else [paths.app_dir() / "bridge.json", paths.user_dir() / "bridge.json"]):
        if p.is_file():
            return json.loads(p.read_text(encoding="utf-8-sig"))
        if path:
            raise SystemExit(f"Không đọc được file cấu hình {p}")
    return {}


def make_backend(cfg: dict, headless: bool, model: str | None):
    fake = os.environ.get("M365_BRIDGE_FAKE_BACKEND")      # tests: scripted Copilot, no browser
    if fake:
        from m365_cli.backends.fake import FakeBackend
        return FakeBackend(fake)
    from m365_cli.backends.edge import EdgeBackend
    return EdgeBackend(
        url=cfg.get("copilot_url", "https://m365.cloud.microsoft/chat"),
        profile_dir=str(paths.profile_dir(cfg)),
        headless=headless,
        selectors_path=str(paths.resource_dir() / "selectors.json"),
        reply_timeout=cfg.get("reply_timeout_sec", 300),
        reply_hard_cap=cfg.get("reply_hard_cap_sec", 2400),
        max_message_chars=cfg.get("max_message_chars", 15000),
        model=model if model is not None else cfg.get("model", ""),
        channel=cfg.get("browser_channel", "msedge"),
        window=cfg.get("window", "normal"),
        account=cfg.get("account", ""),
        fallback_models=cfg.get("model_fallbacks", []),
    )


def cmd_login(cfg: dict) -> int:
    be = make_backend(cfg, headless=False, model=None)
    try:
        be.login()
    finally:
        be.close()
    print("Xong. Từ giờ chỉ cần chạy: m365-opencode (trong thư mục dự án).")
    return 0


def cmd_serve(cfg: dict, args) -> int:
    headless = not args.show and cfg.get("headless", True)
    models = cfg.get("models") or DEFAULT_MODELS

    def factory():
        be = make_backend(cfg, headless=headless, model=args.model)
        be.new_chat()                                   # sign-in check + model choice before taking requests
        if getattr(be, "model_warning", None):
            print("Cảnh báo:", be.model_warning)
        print(f"Copilot sẵn sàng · model: {getattr(be, 'current_model', '') or 'mặc định'}")
        bridge = Bridge(be, models)
        bridge.fresh = True
        return bridge

    worker = Worker(factory)
    worker.start()
    print("Đang mở Copilot (Edge " + ("ẩn" if headless else "hiện") + ")…")
    try:
        worker.ready.result()
    except BackendError as ex:
        print("Lỗi:", ex)
        if "login" in str(ex).lower() or "đăng nhập" in str(ex).lower():
            print("Chạy: m365-opencode login   (đăng nhập một lần trong cửa sổ Edge)")
        return 1
    port = args.port or int(cfg.get("port", DEFAULT_PORT))
    try:
        httpd = serve(worker, "127.0.0.1", port, list(models))
    except OSError as ex:
        print(f"Không mở được cổng {port} ({ex}). Có thể một m365-bridge khác đang chạy; "
              f"hoặc đặt \"port\" khác trong bridge.json (và M365_BRIDGE_PORT cho m365-opencode).")
        worker.submit(lambda b: b.backend.close()).result(timeout=15)
        worker.stop()
        return 1
    print(f"m365-bridge {VERSION} đang chạy: http://127.0.0.1:{port}/v1   (Ctrl+C để dừng)")
    print(f"Log: {log.current_path()}")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("Dừng.")
    finally:
        httpd.server_close()
        done = worker.submit(lambda b: b.backend.close())
        worker.stop()
        try:
            done.result(timeout=15)
        except Exception:  # noqa: BLE001
            pass
    return 0


def _utf8_output() -> None:
    """Vietnamese text must never crash a print: output to a pipe or file on Windows gets the ANSI code page (cp1252
    on the GitHub runner, 10/12: --help died with UnicodeEncodeError). Pipes and files get UTF-8; a console keeps its
    own encoding, with unknown characters replaced."""
    for stream in (sys.stdout, sys.stderr):
        try:
            if stream.isatty():
                stream.reconfigure(errors="replace")
            elif (stream.encoding or "").replace("-", "").lower() != "utf8":
                stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError, OSError):
            pass


def main(argv=None) -> int:
    _utf8_output()
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] not in ("serve", "login", "-h", "--help", "--bridge-version"):
        from .launcher import launch
        return launch(argv)
    if argv[0] == "--bridge-version":
        print(VERSION)
        return 0
    ap = argparse.ArgumentParser(prog="m365-opencode", description=__doc__.splitlines()[0])
    ap.add_argument("command", choices=["serve", "login"])
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--show", action="store_true", help="hiện cửa sổ Edge (mặc định chạy ẩn)")
    ap.add_argument("-m", "--model", default=None, help="model Copilot (vd: Opus 5.5, GPT-6.2 Sol, Auto)")
    ap.add_argument("--config", default=None)
    args = ap.parse_args(argv)
    cfg = load_config(args.config)
    log.setup(paths.user_dir(), cfg.get("log_level", "INFO"))
    log.get("bridge").info("m365-bridge %s: %s (python %s)", VERSION, args.command, sys.version.split()[0])
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, signal.default_int_handler)
    return cmd_login(cfg) if args.command == "login" else cmd_serve(cfg, args)


if __name__ == "__main__":
    sys.exit(main())
