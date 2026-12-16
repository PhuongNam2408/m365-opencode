"""Backend that drives the Microsoft 365 Copilot web chat in Microsoft Edge via Playwright.

Findings from testing the real page (copilot.cloud.microsoft, Dec 2026):
- The input is a Lexical contenteditable; a synthetic 'paste' event inserts multi-line text
  without triggering '@' / '/' pickers or sending on newline.
- Each reply is a [data-testid=markdown-reply] with a data-message-id.
- Code blocks are virtualised (only visible lines are in the DOM), so the reliable way to get
  the full raw reply is the message's Copy button; we intercept navigator.clipboard so the
  user's real clipboard is not touched.
- A 'Stop generating' button is visible while Copilot is still writing.
- The model picker resets to "Auto" on every new chat, so the model is re-selected each time.
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from urllib.parse import urlparse

from .. import log
from . import page_js as js
from .base import (Backend, BackendError, ChatLeftError, ModelLimitError, NotSignedIn, Progress,
                   ThrottledError)

# keep the page running at full speed even when the window is minimised or covered
BROWSER_ARGS = [
    "--disable-background-timer-throttling",
    "--disable-renderer-backgrounding",
    "--disable-backgrounding-occluded-windows",
]


_log = log.get("backend")
# what a page that failed to load shows, without the conversation: title, alerts and headings only (≤ 300 chars)
PAGE_PROBLEM_JS = """() => { const t = [document.title];
  for (const e of document.querySelectorAll('[role=alert], h1, h2, #loginHeader, [data-testid*=error]'))
    if (e.innerText) t.push(e.innerText);
  return t.join(' | ').replace(/\\s+/g, ' ').slice(0, 300); }"""
_GOTO_RETRY_DELAYS = (2, 5, 10)    # seconds before retries 1..3 of a failed navigation (tests patch this)
_NET_ERR_RE = re.compile(r"net::ERR_[A-Z0-9_]+")

_CONV_QUERY_RE = re.compile(r"[?&]conv=([^&#]+)")
_CONV_UUID_RE = re.compile(r"/([0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12})(?=[/?#]|$)")


def conversation_id(url: str) -> str:
    """Conversation id of a chat URL: the UUID path segment of the live page, or ?conv=<id> (test mock); else ""."""
    m = _CONV_UUID_RE.search(url or "") or _CONV_QUERY_RE.search(url or "")
    return m.group(1) if m else ""


_APOSTROPHES = re.compile("[\u2018\u2019\u02bc]")


def _norm_notice(text: str) -> str:
    """Lower-case, typographic apostrophes -> ', every whitespace run (incl. NBSP) -> one space."""
    return " ".join(_APOSTROPHES.sub("'", text or "").lower().split())


def is_limit_notice(text: str, patterns) -> bool:
    """True if the notice text contains any quota pattern (compared after normalisation)."""
    low = _norm_notice(text)
    return any(q in low for q in (_norm_notice(p) for p in patterns if p) if q)


# Copilot's own throttle notices (its English and Vietnamese UI): matched, never shown.
THROTTLE_MARKERS = ("volume of requests", "too many requests", "temporarily unable to respond",
                    "quá nhiều yêu cầu")


NO_PICKER_AFTER = 2      # 'no model picker' this many times in a row: the account has none
LOGIN_STILL_SEC = 12     # a sign-in page unchanged this long, with nothing to click: the user must sign in


def _used_up_file() -> Path:
    from .. import paths
    return paths.user_dir() / "models-used-up.json"


def _load_used_up() -> dict:
    """Used-up models survive a restart of the bridge (each `m365` may start a new one) until midnight."""
    try:
        data = json.loads(_used_up_file().read_text(encoding="utf-8"))
        return {k: float(v) for k, v in data.items() if float(v) > time.time()}
    except (OSError, ValueError, TypeError, AttributeError):
        return {}


def _save_used_up(exhausted: dict) -> None:
    try:
        _used_up_file().write_text(json.dumps({k: v for k, v in exhausted.items() if v > time.time()}),
                                   encoding="utf-8")
    except OSError:
        pass


def _key(name: str) -> str:
    """'GPT-6.2 Sol', 'GPT 6.2 Sol', 'gpt6.2sol' -> one key (menu names and notices spell models differently)."""
    return re.sub(r"[\s\-_]+", "", (name or "").lower())


# Copilot's status lines while it works (its English and Vietnamese UI): never an answer.
PROGRESS_TEXT = re.compile(r"^(putting it together|thinking|working on it|generating|searching|reasoning|analy[sz]ing|"
                           r"reading|looking|gathering|writing|đang)\b", re.I)


def is_progress_text(text: str) -> bool:
    t = " ".join((text or "").split())
    return len(t) <= 80 and (t.endswith(("…", "...")) or bool(PROGRESS_TEXT.match(t)))


def _norm(name: str) -> str:
    return " ".join((name or "").split()).lower()


def _is_ui_notice(text: str, patterns) -> bool:
    """A short card in Copilot's own words (a quota or throttle notice): its text may go to the INFO log. Anything
    else may be the model's reply (only its size is logged)."""
    if len(text) > 600 or "[[TOOL" in text:
        return False
    return is_limit_notice(text, patterns) or is_limit_notice(text, THROTTLE_MARKERS)


def usable_copy_text(got) -> bool:
    """A Copy-button result counts only if it is real text (not blank, not a stringified undefined/null/object)."""
    if not isinstance(got, str):
        return False
    g = got.strip()
    return bool(g) and g not in ("undefined", "null", "[object Object]")


class _ModelDisabled(BackendError):
    """The model's menu item exists but is disabled (quota used up)."""


class EdgeBackend(Backend):
    def __init__(self, url: str, profile_dir: str, headless: bool, selectors_path: str,
                 reply_timeout: int = 300, reply_hard_cap: int = 2400, max_message_chars: int = 15000, stable_secs: float = 0.8,
                 model: str = "", channel: str = "msedge", window: str = "normal", poll_secs: float = 0.25,
                 account: str = "", fallback_models: list | None = None, send_verify_secs: float = 10.0,
                 open_chat_wait: float = 20.0, _sel: dict | None = None):
        self.url = url
        self.profile_dir = profile_dir
        self.headless = headless
        self.sel = _sel if _sel is not None else json.loads(Path(selectors_path).read_text(encoding="utf-8"))
        self.reply_timeout = reply_timeout
        self.start_timeout = 90.0       # no sign of an answer this long after sending: the page is stuck
        self.stall_timeout = 90.0       # an answer whose text does not move this long while Stop shows: stuck
        self.reply_hard_cap = reply_hard_cap
        self.max_message_chars = max_message_chars
        self.stable_secs = stable_secs
        self.poll = poll_secs
        self.send_verify_secs = send_verify_secs
        self.reasoning_note_secs = 60.0   # at most one 'still reasoning' progress note per minute
        self.open_chat_wait = open_chat_wait
        self.model = model
        self.fallback_models = [m for m in (fallback_models or []) if m]
        self._chain = list(dict.fromkeys([model] + self.fallback_models))   # no repeats, order kept
        if not any((m or "").strip().lower() == "auto" for m in self._chain):
            # Auto ends every chain: when the chosen models are used up (weekly quota), Copilot still answers
            # with Auto, but only once Auto is really selected in the picker (on a work account, 10/12: the picker
            # stayed on the used-up model and every message got the same quota notice).
            self._chain.append("Auto")
        self._chain_pos = 0
        # What this account's picker lacks, learnt once per run so a new chat does not wait for it again:
        # model names not in the menu, and whether the page has no model picker at all (2 misses in a row).
        self.missing_models: set[str] = set()
        self.no_picker_misses = 0
        self.exhausted: dict[str, float] = _load_used_up()   # model key -> until when its quota is used up
        self.account = account
        self.channel = channel
        self.window = window
        self.current_model = ""
        self._pw = None
        self.ctx = None
        self.page = None
        self._stop_requested = False
        self._stop_clicked = False
        self.model_warning = None
        self.debug_dir = None
        self._prev_raw = None     # raw text and DOM text returned for the previous reply
        self._prev_dom = None
        self._parent = None
        self._children = []       # open child tabs (stop() reaches them too)
        self._owns_browser = True   # False for a child tab: close() closes only its page

    # ---------------------------------------------------------------- lifecycle
    def start(self) -> None:
        if self.page:
            return
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            raise BackendError("Playwright is not installed: .venv\\Scripts\\pip install -r requirements.txt")
        t0 = time.time()
        self._pw = sync_playwright().start()
        args = list(BROWSER_ARGS)
        if not self.headless:
            if self.window == "minimized":
                args.append("--start-minimized")
            elif self.window == "offscreen":
                args += ["--window-position=-2400,-2400", "--window-size=1280,900"]
            else:
                args.append("--start-maximized")
        def launch():
            return self._pw.chromium.launch_persistent_context(
                self.profile_dir, channel=self.channel or None, headless=self.headless,
                no_viewport=True, args=args)
        try:
            try:
                self.ctx = launch()
            except Exception as first:  # noqa: BLE001
                # an Edge left behind by a killed bridge may hold this profile: end it (only then), retry once
                from .. import procinfo
                n = procinfo.kill_browsers_using(self.profile_dir)
                if not n:
                    raise first
                _log.warning(f"ended {n} leftover browser process(es) holding profile {self.profile_dir}; retrying")
                time.sleep(2)
                self.ctx = launch()
        except Exception as ex:  # noqa: BLE001
            self._pw.stop()
            self._pw = None
            _log.warning(f"could not open the browser {self.channel} (profile {self.profile_dir}): "
                         + " | ".join(str(ex).splitlines()[:6]))
            msg = (str(ex).strip().splitlines() or [type(ex).__name__])[0]
            raise BackendError(f"Could not open the browser ({self.channel}). An Edge window may still be open with "
                               f"this profile (for example from an m365 that was killed): close the Edge windows "
                               f"using this profile and try again. Details: {msg}")
        self.ctx.add_init_script(js.CLIPBOARD_HOOK)
        self.page = self.ctx.pages[0] if self.ctx.pages else self.ctx.new_page()
        _log.info(f"open browser {self.channel} (headless={self.headless}, window={self.window}, "
                  f"profile {self.profile_dir}) after {time.time() - t0:.1f}s")

    def spawn_child(self) -> "EdgeBackend":
        """A new tab in the same browser context (same login), opened on a new chat with the parent's
        current model. The child has its own model-chain position; closing it closes only its tab."""
        self.start()
        child = EdgeBackend(self.url, self.profile_dir, self.headless, "", self.reply_timeout,
                            self.reply_hard_cap, self.max_message_chars, self.stable_secs, self.model, self.channel,
                            self.window, self.poll, self.account, self.fallback_models, self.send_verify_secs,
                            self.open_chat_wait, _sel=self.sel)
        child._chain = list(self._chain)
        child._chain_pos = self._chain_pos
        child.missing_models = self.missing_models          # shared: the same account
        child.no_picker_misses = self.no_picker_misses
        child.exhausted = self.exhausted
        child.debug_dir = self.debug_dir
        child._owns_browser = False
        child.ctx = self.ctx
        child.page = self.ctx.new_page()
        _log.info("open a child tab for a subagent")
        child._parent = self
        self._children.append(child)
        try:
            child.new_chat()
        except BaseException:
            child.close()
            raise
        return child

    def close(self) -> None:
        if not self._owns_browser:        # a child tab: close only its own page
            parent, page = self._parent, self.page
            self.ctx = self.page = None
            if parent is not None and self in parent._children:
                parent._children.remove(self)
            try:
                if page:
                    page.close()
            except Exception as ex:  # noqa: BLE001
                _log.warning(f"closing a child tab failed: {type(ex).__name__}: {ex}")
            return
        for child in list(self._children):
            child.close()
        try:
            if self.ctx:
                self.ctx.close()
        except Exception as ex:  # noqa: BLE001 - ending anyway: a browser that will not close is a log line
            _log.warning(f"closing the browser failed: {type(ex).__name__}: {ex}")
        finally:
            try:
                if self._pw:
                    self._pw.stop()
            except Exception as ex:  # noqa: BLE001
                _log.warning(f"stopping Playwright failed: {type(ex).__name__}: {ex}")
            self.ctx = self.page = self._pw = None

    # ---------------------------------------------------------------- helpers
    def _find(self, key: str, timeout: float = 0):
        """First selector in selectors[key] matching a visible element, else None."""
        deadline = time.time() + timeout
        while True:
            for s in self.sel.get(key, []):
                try:
                    loc = self.page.locator(s)
                    if loc.count() and loc.first.is_visible():
                        return s
                except Exception:  # noqa: BLE001 - page navigating
                    pass
            if time.time() >= deadline:
                return None
            time.sleep(0.2)

    def _on_login_page(self) -> bool:
        host = urlparse(self.page.url).hostname or ""
        return any(h in host for h in self.sel.get("login_hosts", []))

    def _stop_visible(self) -> bool:
        try:
            return bool(self.page.evaluate(js.ANY_VISIBLE_JS, self.sel["stop_button"]))
        except Exception:  # noqa: BLE001
            return False

    def _goto(self, url: str) -> None:
        """page.goto with retries on transient network / timeout errors; always fails as a BackendError."""
        attempts = len(_GOTO_RETRY_DELAYS) + 1
        for attempt in range(attempts):
            try:
                t0 = time.time()
                self.page.goto(url)
                _log.info(f"opened {url} after {time.time() - t0:.1f}s" + (f" (attempt {attempt + 1})" if attempt else ""))
                return
            except Exception as ex:  # noqa: BLE001 - Playwright's classes are not imported (py3.9 without playwright)
                text = str(ex)
                m = _NET_ERR_RE.search(text)
                timed_out = type(ex).__name__ == "TimeoutError" or "Timeout" in text
                _log.warning(f"opening {url}, attempt {attempt + 1}/{attempts}, failed: " + (str(text).splitlines() or [""])[0][:300]
                             + (f"; retrying in {_GOTO_RETRY_DELAYS[attempt]}s"
                                if (m or timed_out) and attempt < attempts - 1 else ""))
                if not (m or timed_out):
                    raise BackendError(f"Could not open Copilot: {ex}") from ex
                if attempt == attempts - 1:
                    what = m.group(0) if m else "timed out"
                    raise BackendError(f"Could not open Copilot: network error ({what}) after {attempts} attempts. "
                                       "Check the network / VPN connection and try again.") from ex
                time.sleep(_GOTO_RETRY_DELAYS[attempt])

    def _page_problem(self, what: str) -> None:
        """Log where the page is and the error text it shows (title, alerts, headings; never the conversation)."""
        try:
            url = self.page.url
            shown = self.page.evaluate(PAGE_PROBLEM_JS)
        except Exception as ex:  # noqa: BLE001
            url, shown = "?", f"(could not read the page: {type(ex).__name__})"
        _log.warning(f"{what}: page {url}; {len(shown)} characters of visible text")
        _log.debug(f"visible text (first 300 characters): \"{log.clip(shown)}\"")

    def _login_step(self, step: str) -> None:
        self.login_log.append(step)
        (_log.warning if "password" in step else _log.info)(f"sign-in: {step}")

    # ---------------------------------------------------------------- API
    def login(self) -> None:
        self.start()
        self._goto(self.url)
        print("Sign in with your work account in the browser window that just opened (including MFA).")
        print("This continues by itself once you reach the Copilot chat page (waiting up to 10 minutes)...")
        if self._find("input", timeout=600) is None:
            raise BackendError("Timed out waiting for sign-in.")
        time.sleep(3)
        print("Signed in.")

    def _pass_account_picker(self, timeout: float = 60) -> None:
        """Get through Microsoft's sign-in pages that need no secret:
        - "Pick an account": click the tile of the configured (already signed-in) account;
        - "Stay signed in?": answer No (keeps nothing extra, still finishes the sign-in).
        Never types a password or code: if one is asked for, stop and tell the user to run `login`."""
        deadline = time.time() + timeout
        self.login_log = []
        picks = 0                 # clicks so far: the wait after each doubles (3, 6, 12, ... capped at 30 s)
        just_picked = False       # one more check after the last click, even when the deadline has passed
        still_url, still_since = "", time.time()   # a sign-in page that stays put: nothing more can be done here
        while time.time() < deadline or just_picked:
            final = just_picked and time.time() >= deadline
            just_picked = False
            if self._find("input"):
                return
            if final:
                return
            if not self._on_login_page():
                still_url = ""
                time.sleep(1)
                continue
            if self.page.url != still_url:
                still_url, still_since = self.page.url, time.time()
            elif time.time() - still_since > LOGIN_STILL_SEC:
                self._login_step(f"sign-in page unchanged for {LOGIN_STILL_SEC} s (an email box or an account to pick)")
                self.debug_dump("login_still")
                raise NotSignedIn("Not signed in, or the session expired (Microsoft's sign-in page is waiting for you). "
                                  "Run: m365 login")
            try:
                if self.page.locator("input[type=password]:visible, input[name=otc]:visible").count():
                    self._login_step("password/code requested (stopped: never types passwords or codes)")
                    self.debug_dump("login_password")
                    raise NotSignedIn("Microsoft is asking for a password or verification code. Run: m365 login")
                kmsi = self.page.locator("#idBtn_Back:visible")
                if self.page.locator("#KmsiDescription, #KmsiCheckboxField").count() and kmsi.count():
                    kmsi.first.click(timeout=5000)          # "Stay signed in?" -> No
                    self._login_step("kmsi: No")
                    still_url = ""
                    time.sleep(2)
                    continue
                tile = None
                if self.account:
                    for sel in (f'[data-test-id="{self.account}"]', f'[data-test-id="{self.account.lower()}"]'):
                        if self.page.locator(sel).count():
                            tile = self.page.locator(sel).first
                            break
                    if tile is None:
                        loc = self.page.get_by_text(self.account, exact=False)
                        if loc.count():
                            tile = loc.first
                if tile is not None:
                    tile.click(timeout=5000)                 # trusted mouse click, not el.click()
                    self._login_step(f"picked {self.account}")
                    time.sleep(min(30, 3 * 2 ** picks))
                    picks += 1
                    just_picked = True
                    still_url = ""
                    self.debug_dump("after_pick")
                    continue
            except BackendError:
                raise
            except Exception as ex:  # noqa: BLE001 - page navigating mid-check
                self._login_step(f"retry: {type(ex).__name__}")
            time.sleep(1)

    def new_chat(self) -> None:
        self.start()
        self._goto(self.url)
        if self._on_login_page() or not self._find("input", timeout=5):
            self._pass_account_picker()
        if self._find("input", timeout=60) is None:
            self.debug_dump("new_chat")
            self._page_problem("Copilot's input box not found")
            if self._on_login_page():
                steps = "; ".join(getattr(self, "login_log", []) or []) or "no steps"
                raise NotSignedIn(f"Not signed in, or the session expired (tried: {steps}). Run: m365 login")
            raise BackendError("Copilot's input box was not found. The page may have changed: check selectors.json")
        self._select_configured_model()

    def _select_configured_model(self) -> None:
        self.current_model = ""
        self.model_warning = None
        if self.model:
            wanted = self.model
            # the fallbacks follow the wanted model in the chain (or start the chain when it is not in it)
            self._chain_pos = self._chain.index(wanted) if wanted in self._chain else -1
            wanted_disabled = False
            why = lambda: ("is disabled" if wanted_disabled else "could not be selected")
            while True:
                try:
                    self.set_model(self.model)
                    if self.model != wanted:
                        self.model_warning = f"Model {wanted} {why()}; using {self.current_model}"
                        _log.warning(f"model: {self.model_warning}")
                    break
                except BackendError as ex:
                    if self.model == wanted:
                        wanted_disabled = isinstance(ex, _ModelDisabled)
                    # disabled or failed for any other reason: walk the rest of the chain
                    if not self.use_next_model():   # exhausted (or the chain reaches the page default)
                        self.model_warning = f"Model {wanted} {why()}; using Copilot's default model"
                        _log.warning(f"model: {self.model_warning}")
                        break

    @property
    def chat_url(self) -> str:
        if not self.page:
            return ""
        try:
            url = self.page.url
        except Exception:  # noqa: BLE001
            return ""
        return url if conversation_id(url) else ""

    def conversation_key(self) -> str:
        if not self.page:
            return ""
        try:
            return conversation_id(self.page.url).lower()
        except Exception:  # noqa: BLE001
            return ""

    def open_chat(self, url: str) -> bool:
        """Navigate to a stored conversation. True only if Copilot shows at least one earlier reply and the page
        is still on that conversation (an unknown id makes the page fall back to a new chat)."""
        cid = conversation_id(url).lower()
        if not cid:
            return False
        try:
            self.start()
            self._goto(url)
            if self._on_login_page() or not self._find("input", timeout=5):
                self._pass_account_picker()
            def shown() -> bool:
                return cid in self.page.url.lower() and self._find("response") is not None
            deadline = time.time() + self.open_chat_wait
            while not shown():
                if time.time() >= deadline:
                    _log.info(f"reopen chat {cid}: conversation not found after {self.open_chat_wait:g}s")
                    return False
                time.sleep(0.3)
            time.sleep(1.0)                    # the page may still redirect right after it renders: check again
            ok = shown() and self._find("input", timeout=30) is not None
        except Exception as ex:  # noqa: BLE001 - login needed, navigation failed...: the caller starts a new chat
            _log.warning(f"reopen chat {cid} failed: {type(ex).__name__}: {' '.join(str(ex).split())[:200]}")
            return False
        _log.info(f"reopen chat {cid}: {'ok' if ok else 'failed (the conversation is gone)'}")
        if ok:
            self._prev_raw = self._prev_dom = None
            self._select_configured_model()      # the reopened chat shows the page default: apply -m / config / chain
        return ok

    def use_next_model(self):
        """Make the next name of [model] + fallback_models the model of the next new_chat().
        Returns it, or None when the chain is exhausted."""
        if self._chain_pos + 1 >= len(self._chain):
            return None
        self._chain_pos += 1
        self.model = self._chain[self._chain_pos]
        _log.info(f"next model for a new chat: {self.model or 'default'}")
        return self.model

    def switch_model_in_chat(self):
        """Try the chain models after the current position with set_model on the current page (no new chat).
        Returns the model now active; None when none could be selected. Raises ChatLeftError (state restored)
        when the page left the conversation: a different conversation id, or the id disappeared. A chat whose
        URL had no id yet and now has one is the same chat."""
        try:
            cid = conversation_id(self.page.url)
        except Exception:  # noqa: BLE001
            return None
        saved = (self.model, self._chain_pos, self.current_model)
        for pos in range(self._chain_pos + 1, len(self._chain)):
            try:
                active = self.set_model(self._chain[pos])
            except BackendError:        # _ModelDisabled included: locked or not in the menu
                continue
            except Exception:  # noqa: BLE001 - page re-rendering
                return None
            try:
                now = conversation_id(self.page.url)
                same = now == cid or not cid
                if cid and not now:
                    same = False
            except Exception:  # noqa: BLE001
                same = False
            if not same:
                self.model, self._chain_pos, self.current_model = saved
                _log.warning("model change in chat: the page left the conversation")
                raise ChatLeftError("The page left the conversation after the model was chosen.")
            return active
        return None

    def set_model(self, name: str) -> str:
        """Select a model by its menu name (e.g. 'Opus 5.5'). Returns the model now active. A model this account's
        menu lacks, or a page with no picker (seen twice), fails at once: the picker wait is 15 s per try."""
        if self.no_picker_misses >= NO_PICKER_AFTER:
            raise BackendError(f"Could not select model '{name}': this account's Copilot has no model picker.")
        if self._is_exhausted(name):
            raise _ModelDisabled(f"Model '{name}' is used up for today.")
        if _norm(name) in self.missing_models:
            raise BackendError(f"Could not select model '{name}': not offered to this account.")
        res = self.page.evaluate(js.SELECT_MODEL_JS, name)
        if res and res.get("error") == "model not found" and not res.get("available"):
            time.sleep(1.0)                               # the menu opened empty (still rendering): once more
            res = self.page.evaluate(js.SELECT_MODEL_JS, name)
        if res and res.get("error") == "no model selector button":
            self.no_picker_misses += 1
            if self.no_picker_misses == NO_PICKER_AFTER:
                _log.warning("model: no model picker on this page (twice): using Copilot's default model from now on")
        elif res:
            self.no_picker_misses = 0
            offered = [_norm(a) for a in (res.get("available") or [])]
            if not res.get("ok") and offered and _norm(name) not in offered:
                self.missing_models.add(_norm(name))
                _log.info(f"model '{name}' is not offered to this account (menu: {', '.join(res['available'])})")
        if res and res.get("error") == "disabled":
            _log.info(f"select model '{name}': disabled")
            raise _ModelDisabled(f"Model '{name}' is disabled.")
        if not res or not res.get("ok"):
            self.debug_dump("set_model")
            detail = ""
            if res and res.get("available"):
                detail = f" Available: {', '.join(res['available'])}"
            elif res and res.get("error"):
                detail = f" ({res['error']}; menu buttons seen: {res.get('buttons')}; lang={res.get('lang')})"
            _log.warning(f"select model '{name}' failed.{detail}")
            raise BackendError(f"Could not select model '{name}'.{detail}")
        self.model = name
        if name in self._chain:
            self._chain_pos = self._chain.index(name)
        self.current_model = res.get("model")
        _log.info(f"select model '{name}' -> '{self.current_model}'")
        return self.current_model

    def debug_dump(self, tag: str) -> None:
        """Save a screenshot + page URL for post-mortem when debug_dir is set (unattended runs)."""
        if not self.debug_dir or not self.page:
            return
        try:
            Path(self.debug_dir).mkdir(parents=True, exist_ok=True)
            stamp = time.strftime("%H%M%S")
            self.page.screenshot(path=str(Path(self.debug_dir) / f"debug_{tag}_{stamp}.png"))
            (Path(self.debug_dir) / f"debug_{tag}_{stamp}.txt").write_text(
                f"url: {self.page.url}\n", encoding="utf-8")
            try:
                dom = self.page.evaluate(js.DOM_SUMMARY_JS, self.sel.get("limit_patterns", []))
            except Exception as e:  # noqa: BLE001
                dom = {"error": str(e)}
            (Path(self.debug_dir) / f"debug_{tag}_{stamp}.json").write_text(
                json.dumps({"state": self._state(), "dom": dom}, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:  # noqa: BLE001 - diagnostics must never break the run
            pass

    def stop(self) -> None:
        """Ask Copilot to stop generating. Safe to call from a signal handler: it only sets a
        flag; the wait loop clicks Copilot's Stop button at its next poll."""
        self._stop_requested = True
        for child in list(self._children):
            child.stop()

    @property
    def stop_requested(self) -> bool:
        return self._stop_requested

    def _click_stop(self) -> None:
        if self._stop_clicked:
            return
        self._stop_clicked = True
        s = self._find("stop_button")
        if s:
            try:
                self.page.locator(s).first.click(timeout=2000)
                _log.info("pressed Copilot's Stop")
            except Exception as ex:  # noqa: BLE001
                _log.info(f"pressing Stop failed: {type(ex).__name__}")
        else:
            _log.info("stop: Stop button not found")

    def send(self, text: str, progress=None) -> str:
        sel = self._find("input", timeout=30)
        if sel is None:
            try:
                _log.warning(f"send: input box not found (page {self.page.url})")
            except Exception:  # noqa: BLE001
                pass
            if self._on_login_page():
                raise BackendError("The sign-in session expired. Run: m365 login")
            raise BackendError("Copilot's input box was not found (selectors.json > input).")
        self._stop_requested = False
        self._stop_clicked = False
        self._wait_not_busy(progress)
        st0 = self._state()
        before_id = st0["reply"]["id"] if st0["reply"] else None
        before_copies = st0["copies"]
        before_notice = st0.get("notice") or None
        before_text = st0["reply"]["text"] if st0["reply"] else ""

        _log.info(f"send {len(text)} characters")
        n = self.page.evaluate(js.PASTE_JS, [sel, text])
        if n is None or n < min(len(text.strip()), 10) // 2:
            _log.info("input box did not take a paste: typing instead")
            # paste event not accepted: fall back to native text insertion
            self.page.locator(sel).first.click()
            self.page.keyboard.press("Control+A")
            self.page.keyboard.press("Delete")
            self.page.keyboard.insert_text(text)
        cleared = self._send_verified(sel, len(text.strip()), before_id, before_text, before_notice)
        return self._wait_reply(before_id, progress, before_copies, before_notice, before_text, cleared)

    def _wait_not_busy(self, progress) -> None:
        """While Copilot is still generating, its Send button is replaced by Stop: a message sent now is lost."""
        if not self._stop_visible():
            return
        t0 = time.time()
        limit = 3 * self.reply_timeout
        while self._stop_visible():
            if time.time() - t0 > limit:
                self.debug_dump("busy")
                _log.warning(f"Copilot still answering the previous message after {limit:g}s: not sent")
                raise BackendError("Copilot is still answering the previous message; the new one was not sent.")
            if progress:
                progress(Progress("waiting", time.time() - t0, 0))
            time.sleep(self.poll)
        _log.info(f"waited {time.time() - t0:.1f}s for Copilot to finish the previous answer")

    @staticmethod
    def _is_new_reply(st, before_id, before_text) -> bool:
        # The chat list is virtualized, so the newest element may be an older reply: a reply is new only
        # if its text differs from the previous one, or it has a real message id that differs.
        r = st["reply"]
        if not r or not r["text"].strip():
            return False
        rid = r["id"]
        return r["text"] != before_text or bool(before_id and rid and rid != before_id)

    def _click_send(self, sel: str) -> None:
        btn = self._find("send_button")
        if btn:
            self.page.locator(btn).first.click()
        else:
            self.page.locator(sel).first.press("Enter")

    def _send_verified(self, sel, text_len, before_id, before_text, before_notice) -> bool:
        """Click Send and make sure the message left the input box (or Copilot started answering).
        Retries the click once. Returns True if the old notice card was seen to go away (or change)."""
        limit = min(10, max(1, text_len))
        cleared = False
        for attempt in (1, 2):
            self._click_send(sel)
            end = time.time() + self.send_verify_secs
            while True:
                st = self._state()
                nt = st.get("notice")
                if nt is not False and (nt is None or nt != before_notice):   # False = unknown (state read failed)
                    cleared = True
                try:
                    n = self.page.evaluate(js.INPUT_LEN_JS, sel)
                except Exception:  # noqa: BLE001
                    n = -1
                if 0 <= n < limit or st["stop"] or self._is_new_reply(st, before_id, before_text):
                    return cleared
                if time.time() >= end:
                    break
                time.sleep(self.poll)
            _log.info(f"message still in the input box after {self.send_verify_secs:g}s (send attempt {attempt}/2)")
        self.debug_dump("not_sent")
        raise BackendError("The message was not sent: the input box still has text.")

    def _notice_reply(self, notice: str) -> str:
        """A notice card is the reply; one that says the model's quota is used up raises ModelLimitError, one that
        says there are too many requests ThrottledError."""
        if _is_ui_notice(notice, self.sel.get("limit_patterns", [])):
            _log.info(f"Copilot notice ({len(notice)} characters): \"{' '.join(notice.split())}\"")
        else:                              # a card that may be the model's own words: its size only
            _log.info(f"Copilot notice card: {len(notice)} characters (not a quota or rate limit; "
                      "text not logged), taken as the answer")
        if len(notice) <= 600 and "[[TOOL" not in notice:
            if is_limit_notice(notice, self.sel.get("limit_patterns", [])):
                _log.info("notice: model quota used up" + (" (Copilot moved to Auto)"
                                                         if "now using auto" in _norm_notice(notice) else ""))
                self._mark_exhausted(self.current_model or self.model, notice)
                err = ModelLimitError("Model quota used up: " + notice.strip()[:200])
                err.auto_switched = "now using auto" in _norm_notice(notice)
                raise err
            if len(notice) < 300 and is_limit_notice(notice, THROTTLE_MARKERS):
                raise ThrottledError(" ".join(notice.split()))
        return notice

    def _mark_exhausted(self, name: str, notice: str = "") -> None:
        """A model whose quota is used up is skipped until local midnight (Copilot: "available again tomorrow"),
        so a new chat never selects it again (15/12: new chat -> default model -> used-up model -> notice, forever)."""
        names = {name} if name else set()
        for pat in (r"used today's (.+?) access", r"access to the (.+?) model"):
            m = re.search(pat, notice or "", re.I)
            if m:
                names.add(m.group(1))
        now = time.localtime()
        until = time.mktime((now.tm_year, now.tm_mon, now.tm_mday + 1, 0, 1, 0, 0, 0, -1))
        for n in names:
            if _key(n) and _key(n) != "auto":
                self.exhausted[_key(n)] = until
                _log.info(f"model '{n}' used up until midnight: skipped for new chats")
        _save_used_up(self.exhausted)

    def _is_exhausted(self, name: str) -> bool:
        until = self.exhausted.get(_key(name))
        return bool(until and time.time() < until)

    def _state(self):
        try:
            return self.page.evaluate(js.STATE_JS, [self.sel["response"], self.sel["stop_button"],
                                                    self.sel.get("copy_button", []),
                                                    self.sel.get("notice", []),
                                                    self.sel.get("notice_content", []),
                                                    self.sel.get("scroll_sentinel", [])])
        except Exception:  # noqa: BLE001 - page re-rendering
            return {"reply": None, "stop": False, "copies": 0, "notice": False,
                    "activity": None}   # notice False = unknown

    def _wait_reply(self, before_id, progress=None, before_copies: int = 0, before_notice=None,
                    before_text: str = "", notice_cleared: bool = False) -> str:
        t0 = time.time()
        deadline = t0 + self.reply_timeout
        hard_cap = t0 + self.reply_hard_cap
        last_sig = [None, None, False]   # (reply text, activity, stop) at the last poll
        moved = [False]                  # activity signature changed at least once
        alive = [False]                  # any sign that Copilot is answering (Stop seen, page activity changed)
        last_note = [t0]                 # when the "still reasoning" note was last sent
        seen_notice = [None, 0.0]   # notice text being watched, since when

        def is_new(st) -> bool:
            return self._is_new_reply(st, before_id, before_text)

        def steady_notice(st):
            """Text of a notice card (instead of a reply) that has stayed unchanged for 2 s, else None. A short
            status line ("Putting it together…") is Copilot still working, not an answer (16/12 r14 e16)."""
            n = st.get("notice")
            if n and is_progress_text(n):
                alive[0] = True
                extend()
                seen_notice[:] = [None, 0.0]
                return None
            if n and not st["stop"] and (n != before_notice or notice_cleared):
                if seen_notice[0] != n:
                    seen_notice[:] = [n, time.time()]
                elif time.time() - seen_notice[1] >= 2.0:
                    return n
            else:
                seen_notice[:] = [None, 0.0]
            return None

        def extend():
            """Progress: the deadline moves to reply_timeout from now, never past the absolute cap."""
            nonlocal deadline
            deadline = min(max(deadline, time.time() + self.reply_timeout), hard_cap)

        def watch(st):
            """Copilot visibly keeps working: new reply text, a changed newest-message signature, Stop newly
            visible, or Stop visible while nothing has rendered yet (no Copilot message element)."""
            text = st["reply"]["text"] if st.get("reply") else None
            act = st.get("activity")
            changed = (text != last_sig[0] or act != last_sig[1] or (st["stop"] and not last_sig[2])
                       or (st["stop"] and act is None))
            if last_sig[1] is not None and act != last_sig[1]:
                moved[0] = True   # the newest message really changed since we started waiting
            if st["stop"] or moved[0] or (last_sig[0] is not None and text != last_sig[0]):
                alive[0] = True
            last_sig[:] = [text, act, st["stop"]]
            if changed:
                extend()
            if act is not None and not is_new(st) and time.time() - last_note[0] >= self.reasoning_note_secs and progress:
                last_note[0] = time.time()
                progress(Progress("reasoning", time.time() - t0, 0))

        def give_up_tag(st):
            if time.time() >= hard_cap and moved[0]:
                return "hard_cap"
            return "stale" if st["reply"] and st["reply"]["text"] == before_text else "no_reply"

        tick = lambda stage, chars: progress and progress(Progress(stage, time.time() - t0, chars))
        # 1) wait for a new reply element
        while True:
            st = self._state()
            if self._stop_requested:
                self._click_stop()
                if time.time() - t0 > 3 and not is_new(st):
                    _log.info(f"stopped waiting for the answer after {time.time() - t0:.1f}s")
                    raise KeyboardInterrupt
            if is_new(st):
                break
            watch(st)   # Copilot is still working: keep waiting (up to the absolute cap)
            n = steady_notice(st)
            if n:
                return self._notice_reply(n)
            if not alive[0] and time.time() - t0 > self.start_timeout:
                # nothing at all for start_timeout s (no Stop, no new message, no page change): the page is stuck,
                # not thinking. Failing now lets the bridge restart the browser and replay (16/12 r10: 5 min lost).
                self.debug_dump("no_start")
                _log.warning(f"Copilot showed no sign of answering after {self.start_timeout:.0f}s")
                raise BackendError(f"Copilot did not start answering within {self.start_timeout:.0f} s.")
            if time.time() > deadline:
                tag = give_up_tag(st)
                self.debug_dump(tag)
                _log.warning(f"timed out waiting for the answer ({tag}) after {time.time() - t0:.0f}s")
                raise BackendError("Copilot did not answer (timed out). Check the browser window.")
            tick("waiting", 0)
            time.sleep(self.poll)
        # 2) wait until it is finished: Stop button gone and either a new Copy button appeared
        #    (the page adds it when the reply is complete) or the text stayed unchanged for a while
        text, since, saw_stop = st["reply"]["text"], time.time(), st["stop"]
        last_act = st.get("activity")
        fresh = True
        extend()
        while True:
            if self._stop_requested:
                self._click_stop()
                if not st["stop"]:
                    raise KeyboardInterrupt
            if time.time() > deadline:
                if not fresh or not text.strip():
                    self.debug_dump("stale" if not fresh else "no_text")
                    _log.warning(f"timed out waiting for the answer ({'stale' if not fresh else 'no_text'}) after "
                                 f"{time.time() - t0:.0f}s")
                    raise BackendError("Copilot did not answer (timed out).")
                if time.time() >= hard_cap:
                    self.debug_dump("hard_cap")
                _log.warning(f"answer unfinished after {time.time() - t0:.0f}s (timed out): taking what is there")
                break
            time.sleep(self.poll)
            st = self._state()
            watch(st)
            fresh = is_new(st)
            if not fresh:   # the newest element is the previous reply (or nothing): maybe a notice card
                n = steady_notice(st)
                if n:
                    return self._notice_reply(n)
                continue
            cur = st["reply"]
            if st.get("activity") != last_act:        # the page still moves (reasoning, tool cards): not stalled
                last_act, since = st.get("activity"), time.time()
            saw_stop = saw_stop or st["stop"]
            tick("writing", len(cur["text"]))
            if cur["text"] != text:
                text, since = cur["text"], time.time()
                extend()
                continue
            if st["stop"] and time.time() - since > self.stall_timeout:
                # Stop still showing but the text has not moved for stall_timeout s: the answer is stuck
                # (16/12 r16 e16: 72 characters, then nothing for 5 minutes). Stop it; the bridge retries.
                self._click_stop()
                self.debug_dump("stalled")
                _log.warning(f"answer stalled: no change for {self.stall_timeout:.0f}s with Stop visible")
                raise BackendError(f"Copilot's answer stalled for {self.stall_timeout:.0f} s.")
            if st["stop"] or not text.strip():
                continue
            if st["copies"] > before_copies:
                break
            quiet = self.stable_secs if saw_stop else max(self.stable_secs, 2.0)
            if time.time() - since >= quiet:
                break
        if self._stop_requested:
            _log.info(f"answer stopped after {time.time() - t0:.1f}s")
            raise KeyboardInterrupt
        tick("copying", len(text))
        # 3) the raw text via the Copy button of THIS reply (full code blocks), else from the DOM
        raw = None
        end = time.time() + 6
        while True:
            try:
                got = self.page.evaluate(js.COPY_LAST_JS, [self.sel.get("copy_button", []), self.sel["response"]])
            except Exception:  # noqa: BLE001
                got = None
            # a Copy text identical to the previous reply's is that reply's button, unless the replies really are alike
            if usable_copy_text(got) and not (got == self._prev_raw and text != self._prev_dom):
                raw = got
                break
            if time.time() >= end:
                break
            time.sleep(0.3)
        via = "clipboard"
        if not raw:
            via = "DOM"
            raw = self.page.evaluate(js.DOM_TEXT_JS, self.sel["response"]) or ""
        if not raw.strip():
            via = "visible text"
            raw = text or ""   # a visible reply is never lost
        if not raw.strip():
            _log.warning(f"empty answer after {time.time() - t0:.1f}s")
            raise BackendError("Copilot gave an empty answer.")
        _log.info(f"answer after {time.time() - t0:.1f}s: {len(raw.strip())} characters, read from {via}")
        self._prev_raw, self._prev_dom = raw, text
        return raw.strip()
