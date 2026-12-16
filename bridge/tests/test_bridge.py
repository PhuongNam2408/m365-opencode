import json
import os
import sys
import threading
import unittest
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from m365_bridge.backends.base import Backend, ModelLimitError, ThrottledError  # noqa: E402
from m365_bridge import protocol as P  # noqa: E402
from m365_bridge.core import Bridge  # noqa: E402
from m365_bridge.server import Worker, serve  # noqa: E402

READ = {"type": "function", "function": {"name": "read", "description": "Read a file.", "parameters": {
    "type": "object", "required": ["path"],
    "properties": {"path": {"type": "string"}, "offset": {"type": "integer"}, "limit": {"type": "integer"}}}}}
EDIT = {"type": "function", "function": {"name": "edit", "description": "Edit a file.", "parameters": {
    "type": "object", "required": ["path", "oldString", "newString"],
    "properties": {"path": {"type": "string"}, "oldString": {"type": "string"}, "newString": {"type": "string"},
                   "replaceAll": {"type": "boolean"}}}}}
TOOLS = [READ, EDIT]
SCHEMAS = P.tool_schemas(TOOLS)
SYSTEM = {"role": "system", "content": "You are OpenCode."}


def block(text):
    return "```\n" + text + "\n```"


class Stub(Backend):
    max_message_chars = 15000

    def __init__(self, replies):
        self.replies = list(replies)
        self.sent, self.chats, self.model, self.next_calls = [], 0, "Opus 5.5", 0

    def new_chat(self):
        self.chats += 1

    def send(self, text, progress=None):
        self.sent.append(text)
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return r

    def stop(self):
        self.stopped = getattr(self, "stopped", 0) + 1

    def close(self):
        self.closed = getattr(self, "closed", 0) + 1

    def use_next_model(self):
        self.next_calls += 1
        self.model = "Auto"
        return "Auto"


class Throttled(unittest.TestCase):
    """16/12 n7: "We're temporarily unable to respond to this volume of requests" reached OpenCode as the answer."""
    NOTICE = "We're temporarily unable to respond to this volume of requests. Please try again later.\n\nShare feedback"
    REQ = {"messages": [SYSTEM, {"role": "user", "content": "Fix the add function in calc.py"}], "tools": TOOLS}

    def _bridge(self, replies, waits=(0, 0, 0)):
        be = Stub(replies)
        br = Bridge(be)
        br.THROTTLE_WAITS = waits
        return be, br

    def test_waits_and_sends_the_same_message_again(self):
        be, br = self._bridge([ThrottledError("x"), ThrottledError("x"), block("[[TOOL read]]\npath: calc.py\n[[END]]")])
        res = br.complete(self.REQ)
        self.assertEqual(res.calls[0].name, "read")
        self.assertEqual((len(be.sent), len(set(be.sent)), be.chats), (3, 1, 1))          # same message, same chat

    def test_gives_up_with_a_clear_error_and_no_browser_restart(self):
        be, br = self._bridge([ThrottledError("x")] * 4)
        with self.assertRaisesRegex(ThrottledError, "Wait a few minutes"):
            br.complete(self.REQ)
        self.assertEqual(len(be.sent), 4)
        self.assertFalse(hasattr(be, "closed"))

    def test_stop_in_opencode_ends_the_wait(self):
        be, br = self._bridge([ThrottledError("x")] * 4, waits=(60, 60, 60))
        threading.Timer(0.3, br.cancel).start()
        self.assertTrue(br.complete(self.REQ).aborted)
        self.assertEqual(len(be.sent), 1)

    def test_the_notice_is_recognised(self):
        from m365_bridge.backends.edge import EdgeBackend
        be = EdgeBackend.__new__(EdgeBackend)
        be.sel = {"limit_patterns": ["now using auto"]}
        with self.assertRaises(ThrottledError):
            be._notice_reply(self.NOTICE)
        answer = "HTTP 429 means too many requests. " + "The server asks the client to slow down. " * 10
        self.assertEqual(be._notice_reply(answer), answer)


class ParseTests(unittest.TestCase):
    def test_fenced_block_with_args_and_indent(self):
        reply = ("Sửa lại.\n\n" + block("[[TOOL edit]]\npath: a.py\n[[ARG oldString]]\n····return a - b\n"
                                       "[[ARG newString]]\n····return a + b\n→x = 1\n[[END]]"))
        p = P.parse_reply(reply, SCHEMAS)
        self.assertEqual(p.errors, [])
        self.assertEqual(p.text, "Sửa lại.")
        self.assertEqual(p.calls[0].args, {"path": "a.py", "oldString": "    return a - b",
                                           "newString": "    return a + b\n\tx = 1"})

    def test_types_case_and_quotes(self):
        p = P.parse_reply(block("[[TOOL Read]]\nPath: 'x y.py'\nlimit: 20\n[[END]]"), SCHEMAS)
        self.assertEqual((p.calls[0].name, p.calls[0].args), ("read", {"path": "x y.py", "limit": 20}))

    def test_two_blocks_one_reply(self):
        p = P.parse_reply(block("[[TOOL read]]\npath: a\n[[END]]") + "\n" + block("[[TOOL read]]\npath: b\n[[END]]"),
                          SCHEMAS)
        self.assertEqual([c.args["path"] for c in p.calls], ["a", "b"])
        self.assertNotEqual(p.calls[0].id, p.calls[1].id)

    def test_errors(self):
        self.assertIn("Unknown tool", P.parse_reply("[[TOOL nope]]\nx: 1\n[[END]]", SCHEMAS).errors[0])
        self.assertIn("missing required", P.parse_reply("[[TOOL read]]\nlimit: 3\n[[END]]", SCHEMAS).errors[0])
        self.assertIn("no [[END]]", P.parse_reply("[[TOOL read]]\npath: a\n", SCHEMAS).errors[0])

    def test_garbled_reply_is_noticed(self):
        self.assertTrue(P.looks_mangled(r"\[TOOLread]]path:x\[\[END]]"))
        self.assertTrue(P.looks_mangled("xem [[TOOL read]] path: a [[END]]"))
        self.assertFalse(P.looks_mangled("Đã xong, không cần công cụ."))

    def test_render_roundtrip(self):
        args = {"path": "a.py", "oldString": "  x\n  y", "newString": "z", "replaceAll": True}
        p = P.parse_reply(block(P.render_call("edit", args)), SCHEMAS)
        self.assertEqual(p.calls[0].args, args)

    def test_long_result_is_cut_with_note(self):
        text = "a" * 30000
        out = P.cut_result(text, 12000)
        self.assertLess(len(out), 12500)
        self.assertIn("characters cut", out)
        self.assertEqual(P.cut_result("short", 12000), "short")


class BridgeTests(unittest.TestCase):
    def first(self, user="xem add"):
        return {"model": "copilot", "messages": [SYSTEM, {"role": "user", "content": user}], "tools": TOOLS}

    def test_tool_loop_sends_only_new_messages(self):
        be = Stub([block("[[TOOL read]]\npath: a.py\n[[END]]"), "Xong."])
        br = Bridge(be)
        req = self.first()
        r1 = br.complete(req)
        self.assertEqual((r1.calls[0].name, be.chats), ("read", 1))
        self.assertIn("[[TOOL", be.sent[0])                       # protocol + tools in the first message
        self.assertIn("You are OpenCode.", be.sent[0])
        call = r1.calls[0]
        req["messages"] += [{"role": "assistant", "content": "", "tool_calls": [
            {"id": call.id, "type": "function", "function": {"name": "read", "arguments": json.dumps(call.args)}}]},
            {"role": "tool", "tool_call_id": call.id, "content": "1: def add(a, b): return a - b"}]
        r2 = br.complete(req)
        self.assertEqual((r2.text, r2.calls, be.chats), ("Xong.", [], 1))
        self.assertTrue(be.sent[1].startswith(f"[[RESULT read {call.id}]]"))
        self.assertNotIn("You are OpenCode.", be.sent[1])

    def test_unknown_history_opens_a_new_chat_and_replays(self):
        be = Stub(["một", "hai"])
        br = Bridge(be)
        br.complete(self.first("câu 1"))
        other = {"model": "copilot", "tools": TOOLS, "messages": [
            SYSTEM, {"role": "user", "content": "khác"}, {"role": "assistant", "content": "ừ"},
            {"role": "user", "content": "tiếp"}]}
        br.complete(other)
        self.assertEqual(be.chats, 2)
        self.assertIn("Conversation so far", be.sent[1])
        self.assertIn("khác", be.sent[1])

    def test_follow_up_user_message_continues_the_chat(self):
        be = Stub(["Chào anh.", "Được."])
        br = Bridge(be)
        req = self.first("chào")
        br.complete(req)
        req["messages"] += [{"role": "assistant", "content": "Chào anh."}, {"role": "user", "content": "tiếp nhé"}]
        br.complete(req)
        self.assertEqual((be.chats, be.sent[1]), (1, "tiếp nhé"))

    def test_title_request_needs_no_copilot(self):
        be = Stub([])
        r = Bridge(be).complete({"messages": [
            {"role": "system", "content": "You name conversations so the user can find them"},
            {"role": "user", "content": "Here is the first message:\n\n<message>\nSửa hàm add\n</message>"}]})
        self.assertEqual((r.text, be.sent), ("Sửa hàm add", []))

    def test_garbled_reply_is_retried_once(self):
        be = Stub([r"\[TOOLread]]path:a\[\[END]]", block("[[TOOL read]]\npath: a\n[[END]]")])
        r = Bridge(be).complete(self.first())
        self.assertEqual(r.calls[0].args, {"path": "a"})
        self.assertEqual(be.sent[1], P.MANGLED)

    def test_model_limit_moves_to_next_model_and_replays(self):
        be = Stub([ModelLimitError("Model đã hết lượt"), "Xong."])
        r = Bridge(be).complete(self.first())
        self.assertEqual((r.text, be.next_calls, be.chats), ("Xong.", 1, 2))
        self.assertIn("xem add", be.sent[1])

    def test_long_first_message_is_split(self):
        be = Stub(["ok"] * 10)
        be.max_message_chars = 4000
        req = self.first("x" * 5000)
        self.assertEqual(Bridge(be).complete(req).text, "ok")
        self.assertGreaterEqual(len(be.sent), 2)
        self.assertTrue(all(len(s) <= 4000 for s in be.sent))

    def test_model_id_maps_to_picker_and_gets_its_own_chat(self):
        be = Stub(["a", "b"])
        br = Bridge(be, {"copilot": "", "gpt": "GPT-6.2 Sol"})
        br.complete(self.first())
        req = self.first()
        req["model"] = "gpt"
        br.complete(req)
        self.assertEqual((be.model, be.chats), ("GPT-6.2 Sol", 2))

    def test_client_abort_drops_the_reply_and_keeps_the_chat(self):
        be = Stub(["một", "hai"])
        br = Bridge(be)
        orig = be.send

        def send(text, progress=None):
            r = orig(text)
            if len(be.sent) == 1:
                br.cancel()                    # the client went away while Copilot answered
            return r
        be.send = send
        req = self.first("câu 1")
        self.assertTrue(br.complete(req).aborted)
        self.assertEqual(be.stopped, 1)
        req["messages"] += [{"role": "user", "content": "câu 2"}]
        self.assertEqual(br.complete(req).text, "hai")
        self.assertEqual((be.chats, be.sent[1]), (1, "câu 2"))     # same chat, only the new message

    def test_browser_failure_restarts_once_and_replays(self):
        from m365_bridge.backends.base import BackendError
        be = Stub([BackendError("page crashed"), "ok"])
        r = Bridge(be).complete(self.first())
        self.assertEqual((r.text, be.closed, be.chats), ("ok", 1, 2))
        be2 = Stub([BackendError("x"), BackendError("y")])
        with self.assertRaises(BackendError):
            Bridge(be2).complete(self.first())

    def test_copilot_error_card_is_retried_in_a_new_chat(self):
        """15/12 e06: "Something went wrong. Please try again.Share feedback" reached OpenCode as the answer."""
        be = Stub(["Something went wrong. Please try again.Share feedback", "real answer"])
        br = Bridge(be)
        br.CARD_PAUSE = 0
        r = br.complete(self.first())
        self.assertEqual((r.text, be.chats), ("real answer", 2))
        self.assertEqual(be.sent[0], be.sent[1])                    # the same request, replayed in the new chat

    def test_vietnamese_error_card_too(self):
        be = Stub(["Rất tiếc, đã xảy ra lỗi. Vui lòng thử lại.", "ok"])
        br = Bridge(be)
        br.CARD_PAUSE = 0
        self.assertEqual(br.complete(self.first()).text, "ok")

    def test_error_card_three_times_is_an_error_not_an_answer(self):
        from m365_bridge.backends.base import BackendError
        be = Stub(["Something went wrong. Please try again."] * 3 + ["never"])
        br = Bridge(be)
        br.CARD_PAUSE = 0
        with self.assertRaises(BackendError) as cm:
            br.complete(self.first())
        self.assertIn("error card", str(cm.exception))
        self.assertEqual(be.chats, 3)

    def test_answer_that_mentions_try_again_is_kept(self):
        be = Stub(["The build failed: something went wrong in the linker. Please try again after cleaning."])
        self.assertTrue(Bridge(be).complete(self.first()).text.startswith("The build failed"))

    def test_no_access_claim_gets_one_nudge(self):
        """15/12 e01 r4 (Auto model): "I couldn't edit calc.py because the file isn't accessible" and no tool."""
        edit = block("[[TOOL read]]\npath: calc.py\n[[END]]")
        be = Stub(["I couldn't edit calc.py because the file isn't accessible in the current environment.", edit])
        r = Bridge(be).complete(self.first())
        self.assertEqual([c.name for c in r.calls], ["read"])
        self.assertIn("You do have access", be.sent[1])

    def test_no_access_claim_twice_is_returned_not_looped(self):
        be = Stub(["The file is not accessible.", "Still not accessible, sorry.", "Not accessible at all."])
        r = Bridge(be).complete(self.first())
        self.assertEqual((r.text, len(be.sent)), ("Not accessible at all.", 3))   # 2 nudges, then the reply

    def test_plain_answer_mentioning_access_words_is_not_nudged_when_no_tools(self):
        be = Stub(["Admins cannot access that setting."])
        req = self.first()
        req.pop("tools", None)
        self.assertEqual(Bridge(be).complete(req).text, "Admins cannot access that setting.")

    def test_claimed_change_without_tools_gets_one_nudge(self):
        """15/12 e15 r6 (Auto): 'Created table.py ...' with no tool block: nothing existed."""
        write = block("[[TOOL read]]\npath: table.py\n[[END]]")
        be = Stub(["Created table.py with all 300 entries.", write])
        r = Bridge(be).complete(self.first("create table.py"))
        self.assertEqual([c.name for c in r.calls], ["read"])
        self.assertIn("No tool was run", be.sent[1])

    def test_summary_after_tool_results_is_not_nudged(self):
        be = Stub([block("[[TOOL read]]\npath: a.py\n[[END]]"), "Fixed add in a.py."])
        br = Bridge(be)
        req = self.first()
        r = br.complete(req)
        req["messages"] += [{"role": "assistant", "content": None, "tool_calls": [
            {"id": r.calls[0].id, "type": "function", "function": {"name": "read", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": r.calls[0].id, "content": "def add(a, b): return a + b"}]
        self.assertEqual(br.complete(req).text, "Fixed add in a.py.")
        self.assertEqual(len(be.sent), 2)

    def test_summary_of_earlier_real_changes_is_not_nudged(self):
        """15/12 r7 e03 turn 3: 'Summarise...' -> 'Added div to calc.py ...' after real edits in earlier turns."""
        be = Stub(["Summary: I added div(a, b) to calc.py earlier."])
        req = self.first("Summarise this session")
        req["messages"][1:1] = [{"role": "user", "content": "add div"},
                                {"role": "assistant", "content": None, "tool_calls": [
                                    {"id": "t1", "type": "function", "function": {"name": "edit", "arguments": "{}"}}]},
                                {"role": "tool", "tool_call_id": "t1", "content": "ok"},
                                {"role": "assistant", "content": "Added div."}]
        self.assertTrue(Bridge(be).complete(req).text.startswith("Summary:"))
        self.assertEqual(len(be.sent), 1)

    def test_asking_the_user_for_file_contents_gets_a_nudge(self):
        """15/12 r7 e05 (Auto): 'Please provide the contents of these two files' instead of reading them."""
        read = block("[[TOOL read]]\npath: notes.txt\n[[END]]")
        be = Stub(["Please provide the contents of these two files:\nnotes.txt\nreadme.md", read])
        r = Bridge(be).complete(self.first("append a line to notes.txt"))
        self.assertEqual([c.name for c in r.calls], ["read"])

    def test_asking_the_user_for_the_rest_of_a_file_gets_a_nudge(self):
        """16/12 n9 e16 (Auto): read up to line 875 of 4000, then asked the user for the remaining lines."""
        read = block("[[TOOL read]]\npath: devices.py\noffset: 876\n[[END]]")
        for ask in ("The supplied content only reaches line 875, so I can't reliably identify either name yet.\n\nPlease "
                    "provide the remaining lines of devices.py, including the final line.",
                    "Please upload the complete devices.py so I can read it end to end.",
                    "Anh gửi giúp phần còn lại của devices.py nhé."):
            be = Stub([ask, read])
            r = Bridge(be).complete(self.first("What is the last name in devices.py?"))
            self.assertEqual([c.name for c in r.calls], ["read"], ask)
            self.assertIn("Go on yourself", be.sent[1])

    def test_normal_answers_are_not_taken_as_asking_for_the_rest(self):
        for text in ("The last name is METER_4000; the remaining lines only hold numbers.",
                     "send_packet() sends the data. The next part of the file parses it.",
                     "I read the complete file: 4000 lines."):
            self.assertFalse(P.asks_for_the_rest(text), text)

    def test_sandbox_reply_is_nudged_up_to_twice(self):
        """16/12 r8 e05 / r7 e11 (Auto): work done in Copilot's own sandbox, 'couldn't access the Windows workspace'."""
        read = block("[[TOOL read]]\npath: notes.txt\n[[END]]")
        be = Stub(["I couldn't access the Windows workspace from the available execution environment.",
                   "The files were created in the sandbox.", read])
        r = Bridge(be).complete(self.first("append a line to notes.txt"))
        self.assertEqual([c.name for c in r.calls], ["read"])
        self.assertIn("sandbox or code interpreter is NOT", be.sent[1])

    def test_vietnamese_claim_without_tools_is_nudged(self):
        read = block("[[TOOL read]]\npath: calc.py\n[[END]]")
        be = Stub(["Đã tạo 2 file: calc.py và test_calc.py.", read])
        self.assertEqual([c.name for c in Bridge(be).complete(self.first("tạo class")).calls], ["read"])

    def test_shown_change_without_tools_gets_applied(self):
        """16/12 r11 e17 (Auto, after a bridge restart): the fixed function shown in a code block, no tool."""
        edit = block("[[TOOL edit]]\npath: calc.py\n[[ARG oldString]]\n····return a - b\n[[ARG newString]]\n"
                     "····return a + b\n[[END]]")
        shown = "```\ndef add(a, b):\n    return a + b\n```\nOnly change needed: replace return a - b with return a + b."
        be = Stub([shown, edit])
        r = Bridge(be).complete(self.first("Now fix the add function in calc.py"))
        self.assertEqual([c.name for c in r.calls], ["edit"])
        self.assertIn("You did not do what the user asked", be.sent[1])

    def test_explanation_for_a_question_is_kept(self):
        be = Stub(["```\ndef add(a, b): ...\n```\nadd returns a - b."])
        r = Bridge(be).complete(self.first("What does add in calc.py return?"))
        self.assertTrue(r.text.endswith("add returns a - b."))
        self.assertEqual(len(be.sent), 1)

    def test_change_ask_words(self):
        for ask in ("Now fix the add function in calc.py", "In calc.py fix add and add sub(a, b).",
                    "Add div(a, b) to calc.py", "Then add a test", "Sửa hàm add trong calc.py"):
            self.assertTrue(P.CHANGE_ASK.search(ask), ask)
        for ask in ("What does add in calc.py return?", "List the functions in calc.py", "Summarise the session"):
            self.assertFalse(P.CHANGE_ASK.search(ask), ask)

    def test_long_file_read_is_cut_contiguously_with_the_next_offset(self):
        """16/12 r12 e16: head + tail of a 500-line read made the model think it had read to the tail's last line."""
        body = [f"{n}: METER_{n:04d} = {{'baud': 19200, 'obis': '1.0.20.8.0', 'slot': 25}}" for n in range(3223, 3723)]
        text = "\n".join(["Read file devices.py, lines 3223-3722"] + body +
                         ["[Output truncated. Continue reading with offset: 3723]"])
        out = P.cut_result(text, 12000)
        self.assertLessEqual(len(out), 12000)
        lines = out.split("\n")
        last = int(lines[-2].split(":")[0])
        self.assertTrue(lines[0].startswith("Read file devices.py, lines 3223-"))
        self.assertIn(f"lines 3223-{last}", lines[0])
        self.assertIn(f"Continue reading with offset: {last + 1}", lines[-1])
        self.assertNotIn("3722:", out)                       # no tail
        self.assertNotIn("offset: 3723]", out)               # OpenCode's own note (past the cut) dropped
        nums = [int(l.split(":")[0]) for l in lines[1:-1]]
        self.assertEqual(nums, list(range(3223, last + 1)))   # contiguous

    def test_other_long_results_keep_head_and_tail(self):
        out = P.cut_result("x" * 30000, 12000)
        self.assertIn("characters cut from the middle", out)

    def test_asking_for_the_file_instead_of_fixing_gets_a_nudge(self):
        """16/12 r15 e09 (Auto): 'Please provide calc.py so I can fix the add(a, b) function.' + the code."""
        read = block("[[TOOL read]]\npath: calc.py\n[[END]]")
        be = Stub(["Please provide calc.py so I can fix the add(a, b) function.\nThe expected correction is:\n"
                   "def add(a, b):\n    return a + b", read])
        r = Bridge(be).complete(self.first("The add function in calc.py is wrong. Fix it (only edit the file)."))
        self.assertEqual([c.name for c in r.calls], ["read"])

    def test_question_about_a_fix_is_answered_not_nudged(self):
        be = Stub(["Change return a - b to return a + b."])
        r = Bridge(be).complete(self.first("How do I fix add in calc.py?"))
        self.assertEqual(len(be.sent), 1)

    def test_saying_it_needs_to_read_gets_a_nudge(self):
        """16/12 r15 e16 (Auto): 'I need to inspect the complete devices.py ... hasn't been read ... can't verify'."""
        read = block("[[TOOL read]]\npath: devices.py\n[[END]]")
        be = Stub(["To answer accurately, I need to inspect the complete devices.py file. The file hasn't been read "
                   "in this conversation, so I can't verify either name yet.", read])
        r = Bridge(be).complete(self.first("Read ALL of devices.py and tell me the name on its last line"))
        self.assertEqual([c.name for c in r.calls], ["read"])

    def test_long_chat_moves_to_a_new_chat(self):
        be = Stub(["a", "b"])
        br = Bridge(be)
        br.MAX_CHAT_TURNS = 1
        req = self.first("câu 1")
        br.complete(req)
        req["messages"] += [{"role": "assistant", "content": "a"}, {"role": "user", "content": "câu 2"}]
        br.complete(req)
        self.assertEqual(be.chats, 2)
        self.assertIn("câu 1", be.sent[1])                       # history replayed into the new chat

    def test_start_up_chat_is_reused(self):
        be = Stub(["a"])
        br = Bridge(be)
        br.fresh = True
        br.complete(self.first())
        self.assertEqual(be.chats, 0)


class CliTests(unittest.TestCase):
    def test_help_survives_a_non_utf8_pipe(self):
        """GitHub's Windows runner pipes output as cp1252: the Vietnamese --help must still print."""
        import subprocess
        env = dict(os.environ, PYTHONIOENCODING="cp1252", PYTHONUTF8="0")
        for args in (["bridge", "--help"], ["--bridge-version"]):
            r = subprocess.run([sys.executable, "-m", "m365_bridge"] + args, capture_output=True, env=env,
                               cwd=str(Path(__file__).resolve().parent.parent), timeout=60)
            self.assertEqual(r.returncode, 0, r.stderr.decode("utf-8", "replace"))
        self.assertIn(b"show the Edge window", subprocess.run(
            [sys.executable, "-m", "m365_bridge", "bridge", "--help"], capture_output=True, env=env,
            cwd=str(Path(__file__).resolve().parent.parent), timeout=60).stdout)


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.be = Stub([block("[[TOOL read]]\npath: a.py\n[[END]]"), "Xong rồi."])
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

    def post(self, body):
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}/v1/chat/completions",
                                     data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.read().decode("utf-8")

    def test_stream_tool_call_then_plain_answer(self):
        body = {"model": "copilot", "stream": True, "stream_options": {"include_usage": True},
                "messages": [SYSTEM, {"role": "user", "content": "đọc a.py"}], "tools": TOOLS}
        events = [json.loads(line[6:]) for line in self.post(body).splitlines()
                  if line.startswith("data: {")]
        tc = [e["choices"][0]["delta"]["tool_calls"][0] for e in events if e["choices"][0]["delta"].get("tool_calls")]
        self.assertEqual(tc[0]["function"]["name"], "read")
        self.assertEqual(json.loads(tc[0]["function"]["arguments"]), {"path": "a.py"})
        self.assertEqual(events[-1]["choices"][0]["finish_reason"], "tool_calls")
        self.assertIn("usage", events[-1])
        body["stream"] = False
        body["messages"] += [{"role": "assistant", "content": None, "tool_calls": [
            {"id": tc[0]["id"], "type": "function", "function": tc[0]["function"]}]},
            {"role": "tool", "tool_call_id": tc[0]["id"], "content": "x = 1"}]
        out = json.loads(self.post(body))
        self.assertEqual(out["choices"][0]["message"]["content"], "Xong rồi.")
        self.assertEqual(out["choices"][0]["finish_reason"], "stop")

    def test_models_list(self):
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/v1/models", timeout=5) as r:
            self.assertEqual([m["id"] for m in json.loads(r.read())["data"]], ["copilot"])


if __name__ == "__main__":
    unittest.main()
