"""More unit tests: English-only user text, launcher, HTTP edge cases, protocol and conversation corner cases."""
import io
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import tokenize
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

BRIDGE = Path(__file__).resolve().parent.parent
REPO = BRIDGE.parent
sys.path.insert(0, str(BRIDGE))

from m365_bridge.backends.base import BackendError, ModelLimitError  # noqa: E402
from m365_bridge import __main__ as entry, launcher, protocol as P  # noqa: E402
from m365_bridge.__main__ import main  # noqa: E402
from m365_bridge.core import Bridge  # noqa: E402
from m365_bridge.server import Worker, serve  # noqa: E402

from test_bridge import Stub, TOOLS, SCHEMAS, SYSTEM, block  # noqa: E402

VI = re.compile(r"[àáạảãâầấậẩẫăằắặẳẵèéẹẻẽêềếệểễìíịỉĩòóọỏõôồốộổỗơờớợởỡùúụủũưừứựửữỳýỵỷỹđ]", re.I)

# Every bridge module can print, log or send text the user may read: all of them are checked, except page_js.py
# (regexes that match Copilot's own Vietnamese UI). f-string pieces count too (Python 3.12+ tokenizes them apart).
SKIP = {"m365_bridge/backends/page_js.py"}
# Strings that must stay Vietnamese: they MATCH what Copilot's Vietnamese UI or the model may write, never shown.
ALLOWED = {("m365_bridge/protocol.py", '"có"'), ("m365_bridge/backends/edge.py", '"quá nhiều yêu cầu"'),
           ("m365_bridge/protocol.py", 'r"^\\s*(sorry, )?something went wrong\\b|^\\s*(rất tiếc, )?đã xảy ra lỗi"'),
           ("m365_bridge/protocol.py", 'r"\\bsandbox\\b|execution environment|môi trường|"'),
           ("m365_bridge/protocol.py", 'r"đã (tạo|sửa|cập nhật|thêm|ghi|lưu)"'),
           ("m365_bridge/protocol.py", 'r"\\b(sửa|thêm|tạo|đổi|xóa|xoá|viết|ghi)\\b"'),
           ("m365_bridge/protocol.py", 'r"(cung cấp|dán|gửi|tải lên)[^.?!\\n]{0,40}(còn lại|đầy đủ|còn thiếu|toàn bộ)"'),
           ("m365_bridge/backends/edge.py", 'r"reading|looking|gathering|writing|đang)\\b"')}
STRING_TOKENS = {tokenize.STRING, getattr(tokenize, "FSTRING_MIDDLE", -1)}
UNACCENTED = re.compile(r"\b(sau|truoc|giay|khong|chua)\b")


def user_strings():
    for path in sorted((BRIDGE / "m365_bridge").rglob("*.py")):
        rel = path.relative_to(BRIDGE).as_posix()
        if rel in SKIP:
            continue
        with open(path, "rb") as fh:
            for tok in tokenize.tokenize(fh.readline):
                if tok.type in STRING_TOKENS:
                    yield rel, tok


class EnglishOnly(unittest.TestCase):
    def test_no_vietnamese_in_user_visible_strings(self):
        found = [f"{rel}:{tok.start[0]}: {tok.string[:80]}" for rel, tok in user_strings()
                 if (VI.search(tok.string) or UNACCENTED.search(tok.string)) and (rel, tok.string) not in ALLOWED]
        self.assertEqual(found, [], "Vietnamese text the user could see:\n" + "\n".join(found))

    def test_scanner_sees_fstrings(self):
        """The 0.1.1 log line 'opened ... sau 2.4s' was an f-string the first version of the check never saw."""
        self.assertTrue(any(rel == "m365_bridge/backends/edge.py" and "after" in tok.string and "open browser" not in tok.string
                            for rel, tok in user_strings() if tok.type != tokenize.STRING) or not hasattr(tokenize, "FSTRING_MIDDLE"))

    def test_installer_config_and_scripts_are_ascii(self):
        """makensis on Windows reads a BOM-less UTF-8 script as ANSI (garbled installer pages, 1.0 report)."""
        for rel in ["packaging/installer.nsi", "config/opencode.jsonc", "scripts/m365.bat",
                    "packaging/m365-opencode.cmd"]:
            text = (REPO / rel).read_text(encoding="utf-8")
            bad = [(i, line) for i, line in enumerate(text.splitlines(), 1) if any(ord(c) > 127 for c in line)]
            self.assertEqual(bad, [], rel)

    def test_installer_language_is_english(self):
        text = (REPO / "packaging" / "installer.nsi").read_text(encoding="utf-8")
        self.assertIn('MUI_LANGUAGE "English"', text)
        self.assertNotIn('"Vietnamese"', text)

    def test_cli_messages_are_english(self):
        env = dict(os.environ, PYTHONIOENCODING="cp1252")
        out = subprocess.run([sys.executable, "-m", "m365_bridge", "bridge", "--help"], capture_output=True, env=env,
                             cwd=str(BRIDGE), timeout=60).stdout.decode("utf-8")
        self.assertIsNone(VI.search(out), out)
        self.assertIn("show the Edge window", out)


class Commands(unittest.TestCase):
    """`m365 bridge` and `m365 login` are ours; everything else, also `serve`, is OpenCode's."""

    def test_opencode_commands_go_to_opencode(self):
        for argv in ([], ["serve"], ["run", "x"], ["auth", "login"], ["D:\\project"], ["--version"]):
            with mock.patch.object(launcher, "launch", return_value=7) as launch:
                self.assertEqual(main(argv), 7, argv)
            launch.assert_called_once_with(argv)

    def test_own_commands_stay_here(self):
        for name in ("bridge", "login"):
            with mock.patch.object(launcher, "launch") as launch, mock.patch.object(entry.log, "setup"), \
                    mock.patch.object(entry, "cmd_bridge", return_value=3), \
                    mock.patch.object(entry, "cmd_login", return_value=3):
                self.assertEqual(main([name]), 3)
            launch.assert_not_called()

    def test_help_shows_both_without_starting_the_bridge(self):
        with mock.patch.object(launcher, "find_opencode", return_value="opencode.exe"), \
                mock.patch.object(launcher.subprocess, "call", return_value=0) as call, \
                mock.patch.object(launcher, "start_bridge") as bridge, mock.patch("sys.stdout", io.StringIO()) as out:
            self.assertEqual(main(["--help"]), 0)
        call.assert_called_once_with(["opencode.exe", "--help"])
        bridge.assert_not_called()
        self.assertIn("m365 bridge", out.getvalue())


class SelfContained(unittest.TestCase):
    def test_nothing_refers_to_the_old_tool(self):
        """This project stands alone: no import, link or path of the retired m365-cli."""
        old = re.compile(r"m365[-_]cli|M365_CLI|Copilot_CLI_DIY", re.I)
        # e2e_local.json: one PC's own test settings, never in git
        files = [p for d in ("bridge", "config", "devtools", "packaging", "scripts", "testplans", ".github")
                 for p in (REPO / d).rglob("*") if p.is_file() and p.suffix != ".pyc"
                 and p.name != "e2e_local.json"] + [REPO / "README.md"]
        hits = [f"{p.relative_to(REPO)}:{i}" for p in files if p != Path(__file__).resolve()
                for i, line in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines(), 1)
                if old.search(line) and "releases up to 0.1.2" not in line]
        self.assertEqual(hits, [])


class LauncherTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_config_created_once_with_port(self):
        with mock.patch.object(Path, "home", return_value=self.home), mock.patch("sys.stdout", io.StringIO()) as out:
            target = launcher.ensure_config(4999)
        text = target.read_text(encoding="utf-8")
        self.assertIn("http://127.0.0.1:4999/v1", text)
        self.assertIn('"m365"', text)
        self.assertIn("Created the OpenCode config", out.getvalue())

    def test_existing_config_without_provider_is_left_alone(self):
        target = self.home / ".config" / "opencode" / "opencode.jsonc"
        target.parent.mkdir(parents=True)
        target.write_text('{"model": "openai/gpt-x"}', encoding="utf-8")
        with mock.patch.object(Path, "home", return_value=self.home), mock.patch("sys.stdout", io.StringIO()) as out:
            launcher.ensure_config(4143)
        self.assertEqual(target.read_text(encoding="utf-8"), '{"model": "openai/gpt-x"}')
        self.assertIn('has no "m365" provider', out.getvalue())

    def test_existing_json_config_is_respected(self):
        plain = self.home / ".config" / "opencode" / "opencode.json"
        plain.parent.mkdir(parents=True)
        plain.write_text('{"providers": {"m365": {}}}', encoding="utf-8")
        with mock.patch.object(Path, "home", return_value=self.home), mock.patch("sys.stdout", io.StringIO()) as out:
            launcher.ensure_config(4143)
        self.assertFalse((plain.parent / "opencode.jsonc").exists())
        self.assertEqual(out.getvalue(), "")

    def test_missing_opencode_is_reported_in_english(self):
        with mock.patch.object(launcher, "find_opencode", return_value=None), \
                mock.patch("sys.stdout", io.StringIO()) as out, mock.patch.object(launcher.log, "setup"):
            self.assertEqual(launcher.launch(["run", "x"]), 1)
        self.assertIn("opencode.exe not found", out.getvalue())

    def test_bridge_that_dies_at_start_is_reported(self):
        port = _free_port()
        with mock.patch.object(launcher, "_self_cmd", return_value=[sys.executable, "-c", "import sys; sys.exit(3)"]), \
                mock.patch("sys.stdout", io.StringIO()) as out:
            self.assertFalse(launcher.start_bridge(port))
        self.assertIn("m365 login", out.getvalue())

    def test_running_bridge_is_reused(self):
        be = Stub(["ok"])
        worker = Worker(lambda: Bridge(be))
        worker.start()
        worker.ready.result()
        httpd = serve(worker, "127.0.0.1", 0, ["copilot"])
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            self.assertTrue(launcher._health(httpd.server_address[1]))
            self.assertFalse(launcher._health(_free_port()))
        finally:
            httpd.shutdown()
            httpd.server_close()
            worker.stop()

    def test_find_opencode_prefers_the_installed_copy(self):
        app = self.home / "app"
        (app / "opencode").mkdir(parents=True)
        exe = app / "opencode" / "opencode.exe"
        exe.write_bytes(b"x")
        with mock.patch.object(launcher.paths, "app_dir", return_value=app):
            self.assertEqual(launcher.find_opencode(), str(exe))


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class ServerEdgeCases(unittest.TestCase):
    def start(self, replies):
        self.be = Stub(replies)
        self.worker = Worker(lambda: Bridge(self.be))
        self.worker.start()
        self.worker.ready.result()
        self.httpd = serve(self.worker, "127.0.0.1", 0, ["copilot"])
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.worker.stop()

    def post(self, body: bytes, path="/v1/chat/completions"):
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=body,
                                     headers={"Content-Type": "application/json"})
        return urllib.request.urlopen(req, timeout=10)

    def test_unknown_route_and_bad_json(self):
        self.start([])
        with self.assertRaises(urllib.error.HTTPError) as e:
            self.post(b"{}", "/v1/nope")
        self.assertEqual(e.exception.code, 404)
        with self.assertRaises(urllib.error.HTTPError) as e:
            self.post(b"{not json")
        self.assertEqual(e.exception.code, 400)

    def test_copilot_error_is_a_clear_error_response(self):
        self.start([BackendError("Copilot did not answer (timed out)."), BackendError("again")])
        body = json.dumps({"messages": [SYSTEM, {"role": "user", "content": "hi"}], "tools": TOOLS}).encode()
        with self.assertRaises(urllib.error.HTTPError) as e:
            self.post(body)
        self.assertEqual(e.exception.code, 502)
        self.assertIn("again", json.loads(e.exception.read())["error"]["message"])

    def test_stream_error_ends_the_stream(self):
        self.start([BackendError("x"), BackendError("Copilot gave an empty answer.")])
        body = json.dumps({"stream": True, "messages": [SYSTEM, {"role": "user", "content": "hi"}]}).encode()
        text = self.post(body).read().decode()
        self.assertIn("Copilot gave an empty answer.", text)
        self.assertTrue(text.rstrip().endswith("data: [DONE]"))

    def test_health(self):
        self.start([])
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/health", timeout=5) as r:
            self.assertEqual(json.loads(r.read()), {"ok": True, "ready": True})

    def test_two_clients_are_served_one_after_the_other(self):
        self.start(["a", "b"])
        results = []

        def call(text):
            body = json.dumps({"messages": [SYSTEM, {"role": "user", "content": text}]}).encode()
            results.append(json.loads(self.post(body).read())["choices"][0]["message"]["content"])
        ts = [threading.Thread(target=call, args=(t,)) for t in ("one", "two")]
        [t.start() for t in ts]
        [t.join(15) for t in ts]
        self.assertEqual(sorted(results), ["a", "b"])
        self.assertEqual(self.be.chats, 2)


class ProtocolCorners(unittest.TestCase):
    def test_bold_markers_and_crlf(self):
        reply = "Ok.\r\n```\r\n**[[TOOL read]]**\r\npath: a.py\r\n**[[END]]**\r\n```"
        self.assertEqual(P.parse_reply(reply, SCHEMAS).calls[0].args, {"path": "a.py"})

    def test_block_without_code_fence_still_parses(self):
        self.assertEqual(P.parse_reply("[[TOOL read]]\npath: a\n[[END]]", SCHEMAS).calls[0].args, {"path": "a"})

    def test_tilde_fence_inside_value(self):
        reply = block("[[TOOL edit]]\npath: README.md\n[[ARG oldString]]\nx\n[[ARG newString]]\n~~~\ncode\n~~~\n[[END]]")
        self.assertEqual(P.parse_reply(reply, SCHEMAS).calls[0].args["newString"], "~~~\ncode\n~~~")

    def test_blank_lines_inside_values_are_kept(self):
        reply = block("[[TOOL edit]]\npath: a\n[[ARG oldString]]\na\n\nb\n[[ARG newString]]\nc\n[[END]]")
        self.assertEqual(P.parse_reply(reply, SCHEMAS).calls[0].args["oldString"], "a\n\nb")

    def test_types(self):
        schema = {"t": {"properties": {"n": {"type": "integer"}, "f": {"type": "number"}, "b": {"type": "boolean"},
                                       "a": {"type": "array"}, "o": {"type": "object"}, "u": {"type": ["string", "null"]}}}}
        args = P.parse_reply('[[TOOL t]]\nn: 7\nf: 1.5\nb: yes\na: ["x", "y"]\no: {"k": 1}\nu: hi\n[[END]]', schema).calls[0].args
        self.assertEqual(args, {"n": 7, "f": 1.5, "b": True, "a": ["x", "y"], "o": {"k": 1}, "u": "hi"})
        self.assertEqual(P.parse_reply("[[TOOL t]]\na: x, y\nn: seven\n[[END]]", schema).calls[0].args,
                         {"a": ["x", "y"], "n": "seven"})

    def test_some_good_some_bad_blocks_returns_the_good_ones(self):
        reply = block("[[TOOL read]]\npath: a\n[[END]]") + "\n" + block("[[TOOL nope]]\nx: 1\n[[END]]")
        p = P.parse_reply(reply, SCHEMAS)
        self.assertEqual((len(p.calls), len(p.errors)), (1, 1))

    def test_tool_descriptions_are_compact(self):
        long = {"type": "function", "function": {"name": "x", "description": "d" * 5000,
                                                 "parameters": {"properties": {"p": {"type": "string",
                                                                                     "description": "e" * 900}}}}}
        self.assertLess(len(P.describe_tools([long])), 800)

    def test_list_content_and_images(self):
        m = {"role": "user", "content": [{"type": "text", "text": "xem"}, {"type": "image_url", "image_url": {}}]}
        self.assertIn("attachment not supported", P.render_message(m, {}))


class ConversationCorners(unittest.TestCase):
    def req(self, *msgs, tools=TOOLS):
        return {"model": "copilot", "messages": [SYSTEM, *msgs], "tools": tools}

    def test_reopen_failure_replays_in_a_new_chat(self):
        class Reopenless(Stub):
            chat_url = "https://x/chat/conversation/1"

            def open_chat(self, url):
                return False
        be = Reopenless(["a", "b", "c"])
        br = Bridge(be)
        r = self.req({"role": "user", "content": "one"})
        br.complete(r)
        br.complete(self.req({"role": "user", "content": "other session"}))       # the page moves away
        r["messages"] += [{"role": "assistant", "content": "a"}, {"role": "user", "content": "two"}]
        br.complete(r)
        self.assertEqual(be.chats, 3)
        self.assertIn("one", be.sent[-1])

    def test_many_sessions_keep_at_most_twenty_chats(self):
        be = Stub(["x"] * 30)
        br = Bridge(be)
        for i in range(25):
            br.complete(self.req({"role": "user", "content": f"session {i}"}))
        self.assertLessEqual(len(br.convs), 20)

    def test_quota_on_every_model_is_an_error(self):
        be = Stub([ModelLimitError("q")] * 5)
        be.use_next_model = lambda: None
        with self.assertRaises(BackendError):
            Bridge(be).complete(self.req({"role": "user", "content": "hi"}))

    def test_unusable_reply_asks_once_with_the_errors(self):
        be = Stub(["[[TOOL nope]]\nx: 1\n[[END]]", "Không cần công cụ."])
        r = Bridge(be).complete(self.req({"role": "user", "content": "hi"}))
        self.assertEqual(r.text, "Không cần công cụ.")
        self.assertIn("Unknown tool", be.sent[1])

    def test_developer_role_counts_as_system(self):
        be = Stub(["ok"])
        Bridge(be).complete({"messages": [{"role": "developer", "content": "DEV RULES"},
                                          {"role": "user", "content": "hi"}], "tools": TOOLS})
        self.assertIn("DEV RULES", be.sent[0])

    def test_title_without_message_tags(self):
        r = Bridge(Stub([])).complete({"messages": [{"role": "system", "content": P.TITLE_MARK + " ..."},
                                                    {"role": "user", "content": "x" * 100}]})
        self.assertTrue(r.text.endswith("…") and len(r.text) <= 60)

    def test_huge_tool_result_is_cut_before_sending(self):
        be = Stub([block("[[TOOL read]]\npath: big\n[[END]]"), "done"])
        br = Bridge(be)
        req = self.req({"role": "user", "content": "đọc"})
        c = br.complete(req).calls[0]
        req["messages"] += [{"role": "assistant", "content": "", "tool_calls": [
            {"id": c.id, "type": "function", "function": {"name": "read", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": c.id, "content": "L" * 100000}]
        br.complete(req)
        self.assertLess(len(be.sent[1]), 15000)
        self.assertIn("characters cut", be.sent[1])


if __name__ == "__main__":
    unittest.main()
