"""Accounts whose Copilot lacks some or all of Auto / GPT / Sonnet / Opus, or has no model picker at all.
Each new chat re-selects the model, and the picker script waits up to 15 s for the picker: what an account lacks
must be learnt once, the fallback chain must still find what it has, and requests must still be answered."""
import sys
import unittest
from pathlib import Path

BRIDGE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BRIDGE))

from m365_bridge.backends import edge  # noqa: E402
from m365_bridge.backends.base import BackendError, ModelLimitError  # noqa: E402
from m365_bridge.core import Bridge  # noqa: E402
from m365_bridge.__main__ import DEFAULT_MODELS  # noqa: E402

from test_bridge import Stub, SYSTEM  # noqa: E402

CHAIN = ["Sonnet 5.5", "GPT-6.2 Sol", "Auto"]


def setUpModule():
    """Used-up models are saved in the user dir: tests use their own, never the user's ~/.m365."""
    import os
    import tempfile
    global _SAVED_HOME
    _SAVED_HOME = os.environ.get("M365_HOME")
    os.environ["M365_HOME"] = tempfile.mkdtemp(prefix="m365_models_")


def tearDownModule():
    import os
    if _SAVED_HOME is None:
        os.environ.pop("M365_HOME", None)
    else:
        os.environ["M365_HOME"] = _SAVED_HOME


class Menu:
    """The picker of one account, as SELECT_MODEL_JS reports it."""

    def __init__(self, offered=None, disabled=(), no_picker_times=None):
        self.offered = offered            # None: the page has no model picker
        self.disabled = set(disabled)
        self.no_picker_times = no_picker_times   # a picker that shows up only after this many tries
        self.calls = []

    def evaluate(self, _script, name):
        self.calls.append(name)
        if self.offered is None or (self.no_picker_times is not None and len(self.calls) <= self.no_picker_times):
            return {"ok": False, "error": "no model selector button", "buttons": []}
        if name not in self.offered:
            return {"ok": False, "error": "model not found", "available": list(self.offered)}
        if name in self.disabled:
            return {"ok": False, "error": "disabled", "model": self.offered[0]}
        return {"ok": True, "model": name, "changed": True}


def backend(menu, model="Opus 5.5", fallbacks=CHAIN):
    be = edge.EdgeBackend("https://x", "p", True, "", model=model, fallback_models=list(fallbacks), _sel={})
    be.page = menu
    be.debug_dir = ""
    return be


def new_chat(be, model):
    """What the bridge does for a new conversation: set the wanted model, then (re)select it."""
    be.model = model
    be._select_configured_model()
    return be.current_model


class AccountsWithoutModels(unittest.TestCase):
    def test_no_model_picker_at_all(self):
        menu = Menu(offered=None)
        be = backend(menu)
        self.assertEqual(new_chat(be, "Opus 5.5"), "")
        self.assertIn("default model", be.model_warning)
        self.assertEqual(len(menu.calls), edge.NO_PICKER_AFTER)      # 2 waits of 15 s, not 4
        for m in ("Opus 5.5", "GPT-6.2 Sol", "Auto"):                 # later chats: no wait at all
            self.assertEqual(new_chat(be, m), "")
        self.assertEqual(len(menu.calls), edge.NO_PICKER_AFTER)

    def test_menu_has_none_of_auto_gpt_sonnet_opus(self):
        menu = Menu(offered=["Quick response", "Think deeper"])
        be = backend(menu)
        self.assertEqual(new_chat(be, "Opus 5.5"), "")
        self.assertIn("default model", be.model_warning)
        first = len(menu.calls)
        self.assertEqual(first, 4)                                   # each name tried once
        new_chat(be, "Sonnet 5.5")
        new_chat(be, "Auto")
        self.assertEqual(len(menu.calls), first)                     # all known missing: no more tries

    def test_no_auto_no_opus_but_sonnet(self):
        menu = Menu(offered=["Sonnet 5.5", "Quick response"])
        be = backend(menu)
        self.assertEqual(new_chat(be, "Opus 5.5"), "Sonnet 5.5")
        self.assertIn("Opus 5.5 could not be selected; using Sonnet 5.5", be.model_warning)
        # second chat asking Opus again: Opus is skipped at once and Sonnet is still found (not skipped)
        before = len(menu.calls)
        self.assertEqual(new_chat(be, "Opus 5.5"), "Sonnet 5.5")
        self.assertEqual(menu.calls[before:], ["Sonnet 5.5"])

    def test_only_auto(self):
        menu = Menu(offered=["Auto"])
        self.assertEqual(new_chat(backend(menu), "Opus 5.5"), "Auto")

    def test_only_gpt(self):
        menu = Menu(offered=["GPT-6.2 Sol"])
        be = backend(menu)
        self.assertEqual(new_chat(be, "Opus 5.5"), "GPT-6.2 Sol")
        self.assertEqual(new_chat(be, "GPT-6.2 Sol"), "GPT-6.2 Sol")

    def test_model_outside_the_chain_falls_back_to_the_chain_start(self):
        menu = Menu(offered=["Sonnet 5.5"])
        be = backend(menu, model="Sonnet 5.5", fallbacks=["Auto"])
        self.assertEqual(new_chat(be, "Opus 5.5"), "Sonnet 5.5")

    def test_configured_default_model_means_copilots_default(self):
        """model "" (the 'copilot' id): a failed request for Opus ends on Copilot's own default, no more tries."""
        menu = Menu(offered=["Sonnet 5.5"])
        be = backend(menu, model="", fallbacks=CHAIN)
        self.assertEqual(new_chat(be, "Opus 5.5"), "")
        self.assertEqual(menu.calls, ["Opus 5.5"])

    def test_disabled_model_is_tried_again_next_chat(self):
        """Disabled = quota used up for now: not remembered as missing."""
        menu = Menu(offered=["Opus 5.5", "Sonnet 5.5"], disabled={"Opus 5.5"})
        be = backend(menu)
        self.assertEqual(new_chat(be, "Opus 5.5"), "Sonnet 5.5")
        self.assertIn("is disabled", be.model_warning)
        menu.disabled.clear()
        self.assertEqual(new_chat(be, "Opus 5.5"), "Opus 5.5")

    def test_picker_slow_once_is_not_taken_for_no_picker(self):
        menu = Menu(offered=["Opus 5.5", "Sonnet 5.5"], no_picker_times=1)
        be = backend(menu)
        self.assertEqual(new_chat(be, "Opus 5.5"), "Sonnet 5.5")     # 1st try: picker not there yet
        self.assertEqual(new_chat(be, "Opus 5.5"), "Opus 5.5")       # still selectable afterwards

    def test_menu_that_opens_empty_is_tried_once_more(self):
        """15/12 r4: 'model not found' with an empty menu (still rendering) although the account has Opus."""
        class Slow(Menu):
            def evaluate(self, script, name):
                if not self.calls:
                    self.calls.append(name)
                    return {"ok": False, "error": "model not found", "available": []}
                return super().evaluate(script, name)
        old_sleep, edge.time.sleep = edge.time.sleep, lambda s: None
        try:
            be = backend(Slow(offered=["Opus 5.5", "Auto"]))
            self.assertEqual(new_chat(be, "Opus 5.5"), "Opus 5.5")
            self.assertNotIn("opus 5.5", be.missing_models)
        finally:
            edge.time.sleep = old_sleep

    def test_names_match_ignoring_case_and_spaces(self):
        menu = Menu(offered=["Quick response"])
        be = backend(menu)
        new_chat(be, "Opus 5.5")
        self.assertRaises(BackendError, be.set_model, "opus  5.5")   # known missing, no new wait
        self.assertEqual(menu.calls.count("opus  5.5"), 0)


class UsedUpQuota(unittest.TestCase):
    """15/12 r4: GPT-6.2 Sol used up for the day -> new chat -> default model fails -> GPT-6.2 Sol again -> notice,
    for 11 minutes (OpenCode retried 9 times). A used-up model must be skipped until midnight."""
    NOTICE = ("You've used today's GPT 6.2 Sol access. You are now using Auto. "
              "GPT 6.2 Sol will be available again tomorrow.")

    def real_sel_backend(self, menu, model="Sonnet 5.5", fallbacks=("GPT-6.2 Sol", "Auto")):
        import json
        sel = json.loads((BRIDGE / "selectors.json").read_text(encoding="utf-8"))
        be = edge.EdgeBackend("https://x", "p", True, "", model=model, fallback_models=list(fallbacks), _sel=sel)
        be.page = menu
        be.debug_dir = ""
        return be

    def test_notice_marks_the_model_and_new_chats_skip_it(self):
        menu = Menu(offered=["GPT-6.2 Sol", "Auto"])          # no Sonnet on this account
        be = self.real_sel_backend(menu)
        self.assertEqual(new_chat(be, "Sonnet 5.5"), "GPT-6.2 Sol")
        with self.assertRaises(ModelLimitError):
            be._notice_reply(self.NOTICE)
        before = len(menu.calls)
        self.assertEqual(new_chat(be, "Sonnet 5.5"), "Auto")  # the default again, as the bridge does
        self.assertNotIn("GPT-6.2 Sol", menu.calls[before:])
        self.assertEqual(new_chat(be, "GPT-6.2 Sol"), "Auto")  # asked by name: still skipped today

    def test_notice_spelling_differs_from_the_menu(self):
        be = self.real_sel_backend(Menu(offered=["Auto"]))
        be.current_model = ""
        with self.assertRaises(ModelLimitError):
            be._notice_reply(self.NOTICE)
        self.assertTrue(be._is_exhausted("GPT-6.2 Sol"))
        self.assertTrue(be._is_exhausted("gpt 6.2 sol"))
        self.assertFalse(be._is_exhausted("Auto"))

    def test_used_up_until_midnight_only(self):
        be = self.real_sel_backend(Menu(offered=["GPT-6.2 Sol", "Auto"]))
        be._mark_exhausted("GPT-6.2 Sol")
        import time
        self.assertGreater(be.exhausted[edge._key("GPT-6.2 Sol")], time.time())
        be.exhausted[edge._key("GPT-6.2 Sol")] = time.time() - 1      # the next day
        self.assertEqual(new_chat(be, "GPT-6.2 Sol"), "GPT-6.2 Sol")


class UsedUpSurvivesRestart(unittest.TestCase):
    def test_a_new_bridge_process_still_skips_it(self):
        import json
        sel = json.loads((BRIDGE / "selectors.json").read_text(encoding="utf-8"))
        first = edge.EdgeBackend("https://x", "p", True, "", model="Opus 5.5", fallback_models=["Auto"], _sel=sel)
        first.page, first.debug_dir, first.current_model = Menu(offered=["Opus 5.5", "Auto"]), "", "Opus 5.5"
        with self.assertRaises(ModelLimitError):
            first._notice_reply("You've used your available priority access to the Opus model for today. "
                                "You can choose another available model or wait until tomorrow")
        menu = Menu(offered=["Opus 5.5", "Auto"])
        second = edge.EdgeBackend("https://x", "p", True, "", model="Opus 5.5", fallback_models=["Auto"], _sel=sel)
        second.page, second.debug_dir = menu, ""
        self.assertEqual(new_chat(second, "Opus 5.5"), "Auto")
        self.assertNotIn("Opus 5.5", menu.calls)

    def test_tests_never_touch_the_users_dir(self):
        import os
        self.assertIn("m365_models_", os.environ["M365_HOME"])


class StuckPage(unittest.TestCase):
    """16/12 r10 e02: after a tool result was sent, Copilot showed nothing for 5 minutes (the reply timeout)."""

    def _backend(self, states):
        be = backend(Menu(offered=["Auto"]))
        be.poll, be.start_timeout, be.reply_timeout = 0.01, 0.3, 60
        seq = iter(states)
        last = [None]

        def state():
            last[0] = next(seq, last[0])
            return last[0]
        be._state = state
        be._is_new_reply = lambda st, before_id, before_text: bool(st.get("new"))
        return be

    def test_no_sign_of_life_fails_fast(self):
        import time
        idle = {"stop": False, "activity": "a1", "reply": None, "notice": None, "copies": 0}
        be = self._backend([idle])
        t0 = time.time()
        with self.assertRaises(BackendError) as cm:
            be._wait_reply("x")
        self.assertLess(time.time() - t0, 5)
        self.assertIn("did not start answering", str(cm.exception))

    def test_answer_that_stops_moving_is_stopped_and_retried(self):
        """16/12 r16 e16: 72 characters, Stop visible, then nothing for 5 minutes."""
        import time
        stuck = {"stop": True, "activity": "a2", "reply": {"text": "```\n[[TOOL rea"}, "notice": None, "copies": 0,
                 "new": True}
        be = self._backend([stuck])
        be.stall_timeout = 0.3
        clicked = []
        be._click_stop = lambda: clicked.append(1)
        t0 = time.time()
        with self.assertRaises(BackendError) as cm:
            be._wait_reply("x")
        self.assertLess(time.time() - t0, 5)
        self.assertIn("stalled", str(cm.exception))
        self.assertTrue(clicked)

    def test_activity_without_new_text_is_not_a_stall(self):
        import itertools
        def states():
            for i in range(200):                     # ~2 s of a page that keeps moving, then the test ends
                yield {"stop": True, "activity": f"a{i}", "reply": {"text": "partial"}, "notice": None,
                       "copies": 0, "new": True}
            raise TimeoutError("still waiting: good")
        be = self._backend([])
        gen = states()
        be._state = lambda: next(gen)
        be.stall_timeout, be.reply_timeout = 0.3, 1.0
        be._click_stop = lambda: None
        with self.assertRaises(TimeoutError):           # never "stalled" while the page moves
            be._wait_reply("x")

    def test_thinking_with_stop_visible_is_not_cut(self):
        thinking = {"stop": True, "activity": "a1", "reply": None, "notice": None, "copies": 0}
        done = {"stop": False, "activity": "a2", "reply": {"text": "answer"}, "notice": None, "copies": 1, "new": True}
        be = self._backend([thinking] * 60 + [done] * 5)
        be._copy_reply = lambda *a, **k: "answer"
        try:
            be._wait_reply("x")
        except BackendError as ex:
            self.assertNotIn("did not start answering", str(ex))
        except Exception:      # noqa: BLE001 - later steps (Copy button) need a real page
            pass


class StatusLines(unittest.TestCase):
    def test_status_lines_are_not_answers(self):
        for t in ("Putting it together…", "Thinking...", "Working on it", "Searching the web…", "Đang suy nghĩ…"):
            self.assertTrue(edge.is_progress_text(t), t)
        for t in ("Fixed add in calc.py.", "You've used today's GPT 6.2 Sol access. You are now using Auto.",
                  "The answer is 42."):
            self.assertFalse(edge.is_progress_text(t), t)

    def test_waiting_goes_on_past_a_status_card(self):
        """16/12 r14 e16: 'Putting it together…' (20 characters) was taken as the reply."""
        be = backend(Menu(offered=["Auto"]))
        be.poll, be.start_timeout, be.reply_timeout = 0.01, 5, 60
        status = {"stop": False, "activity": "a1", "reply": None, "notice": "Putting it together…", "copies": 0}
        states = iter([status] * 400)
        be._state = lambda: next(states, None) or (_ for _ in ()).throw(TimeoutError("still waiting: good"))
        be._is_new_reply = lambda st, a, b: False
        with self.assertRaises(TimeoutError):          # would have returned the status text before the fix
            be._wait_reply("x")


class BridgeOnSuchAccounts(unittest.TestCase):
    def req(self, model, text="hi"):
        return {"model": model, "messages": [SYSTEM, {"role": "user", "content": text}]}

    def test_every_opencode_model_id_is_answered(self):
        """copilot / opus / sonnet / gpt / auto all work even if the account has none of them (default model)."""
        be = Stub([f"answer {i}" for i in range(len(DEFAULT_MODELS))])
        br = Bridge(be, DEFAULT_MODELS)
        for i, mid in enumerate(DEFAULT_MODELS):
            self.assertEqual(br.complete(self.req(mid, f"q{i}")).text, f"answer {i}")

    def test_quota_with_nothing_left_is_a_clear_error(self):
        be = Stub([ModelLimitError("You've reached your limit for Opus.")])
        be.use_next_model = lambda: None
        with self.assertRaises(BackendError) as cm:
            Bridge(be, DEFAULT_MODELS).complete(self.req("opus"))
        self.assertIn("limit", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
