"""The bridge: stateless OpenAI chat requests from OpenCode -> one stateful Copilot chat per OpenCode session.

OpenCode sends the whole conversation with every request. Copilot keeps its own history, so the bridge remembers what
each Copilot chat has already seen and sends only the new messages (tool results, the next user message). When the
history does not match any chat it knows (a new OpenCode session, a compacted one, a bridge restart), it opens a new
Copilot chat and replays the conversation into it.
"""
from __future__ import annotations

import hashlib
import threading

import time
from dataclasses import dataclass, field

from . import log
from .backends.base import BackendError, ModelLimitError, ThrottledError
from .inputs import split_message, make_recap

from . import protocol as P

_log = log.get("bridge")


def _h(text: str) -> str:
    return hashlib.sha1(" ".join((text or "").split()).encode("utf-8")).hexdigest()[:16]


def msg_key(m: dict) -> str:
    role = m.get("role", "")
    if role == "tool":
        return "tool:" + str(m.get("tool_call_id", ""))
    if role == "assistant":
        ids = [tc.get("id", "") for tc in m.get("tool_calls") or []]
        if ids:
            return "assistant:calls:" + ",".join(ids)
        return "assistant:" + _h(P._content(m.get("content")))
    return f"{role}:" + _h(P._content(m.get("content")))


@dataclass
class Conversation:
    system_hash: str
    keys: list
    chat_url: str = ""
    names: dict = field(default_factory=dict)      # tool_call_id -> tool name
    system: str = ""                               # hash of the system prompt it started with
    turns: int = 0                                 # messages sent to this Copilot chat
    used: float = field(default_factory=time.time)


@dataclass
class Result:
    text: str
    calls: list            # list[protocol.Call]
    prompt_chars: int = 0
    reply_chars: int = 0
    aborted: bool = False


class ErrorCard(BackendError):
    """Copilot kept answering with its error card instead of a reply."""


class Bridge:
    MAX_CONVERSATIONS = 20
    MAX_CHAT_TURNS = 150      # Copilot caps a conversation (~600 messages); move to a fresh chat well before that

    def __init__(self, backend, models: dict | None = None):
        self.backend = backend
        self.models = models or {}                  # OpenCode model id -> Copilot picker name
        self.default_model = getattr(backend, "model", None)
        self.fresh = False         # the browser is on an untouched new chat (set after start-up): reuse it once
        self._cancel = threading.Event()
        self.convs: list[Conversation] = []
        self.current: Conversation | None = None     # the chat the browser page is on

    def cancel(self) -> None:
        """From another thread (the client went away): stop Copilot's answer. The reply is then dropped and the chat
        is left as if this request never got an answer, so the client's next request still continues it."""
        self._cancel.set()
        try:
            self.backend.stop()
        except Exception:  # noqa: BLE001
            pass

    # -------------------------------------------------------------- entry point
    def complete(self, req: dict) -> Result:
        self._cancel.clear()
        self._sends = 0
        msgs = list(req.get("messages") or [])
        system_parts, i = [], 0
        while i < len(msgs) and msgs[i].get("role") in ("system", "developer"):
            system_parts.append(P._content(msgs[i].get("content")))
            i += 1
        system, rest = "\n\n".join(system_parts), msgs[i:]
        tools = req.get("tools") or []
        if system.lstrip().startswith(P.TITLE_MARK) and not tools:
            return Result(self._title(rest), [])
        schemas = P.tool_schemas(tools)
        keys = [msg_key(m) for m in rest]
        want = self._model_for(req.get("model") or "")
        shash = want                       # chats are matched on the model and the message history
        conv = self._match(shash, keys)
        if conv is not None and conv.turns >= self.MAX_CHAT_TURNS:
            _log.info("chat has %d turns: continuing in a new chat (history replayed)", conv.turns)
            self._forget(conv)
            conv = None
        elif conv is None and self.convs:
            self._log_miss(keys)
        elif conv is not None and conv.system != _h(system):
            _log.info("system prompt changed since this chat started; continuing the same chat")
        recovered = False
        cards = 0                                  # Copilot error cards seen for this request
        for attempt in range(4 + self.CARD_RETRIES):
            if self._cancel.is_set():
                return Result("", [], aborted=True)
            try:
                if conv is not None and self._enter(conv):
                    new = rest[len(conv.keys):]
                    text = "\n\n".join(P.render_message(m, conv.names) for m in new
                                       if m.get("role") != "assistant")
                    reply = self._send(text, self._recap(rest))
                else:
                    conv = self._open(shash, want)
                    conv.system = _h(system)
                    for m in rest:
                        for tc in (m.get("tool_calls") or []):
                            conv.names[tc.get("id", "")] = tc.get("function", {}).get("name", "tool")
                    text = self._replay_text(system, tools, rest, conv.names)
                    reply = self._send(text, self._recap(rest))
                if P.is_error_card(reply):
                    if cards >= self.CARD_RETRIES:
                        raise ErrorCard(f"Copilot answered with an error card {cards + 1} times: {reply.strip()[:120]}")
                    cards += 1
                    _log.warning("Copilot answered with its error card; retrying in a new chat (history replayed)")
                    self._forget(conv)
                    conv = None
                    time.sleep(self.CARD_PAUSE)
                    continue
                parsed = P.parse_reply(reply, schemas)
                for _retry in range(2):
                    if parsed.calls:
                        break
                    if parsed.errors:
                        _log.warning("reply unusable (%d format problem(s)); asking Copilot to resend",
                                     len(parsed.errors))
                        fix = P.FIX_FORMAT.format(errors="\n".join("- " + e for e in parsed.errors))
                    elif P.looks_mangled(reply):
                        _log.warning("tool blocks garbled by the chat UI; asking Copilot to resend")
                        fix = P.MANGLED
                    elif tools and P.asks_for_the_rest(reply):                      # at most twice
                        _log.warning("reply asks the user for the rest of a file; asking Copilot to read on")
                        fix = P.NUDGE_READ_ON
                    elif tools and P.claims_no_access(reply):                       # at most twice
                        _log.warning("reply says the files are not accessible; reminding Copilot it has tools")
                        fix = P.NUDGE_TOOLS
                    elif tools and _retry == 0 and rest and rest[-1].get("role") == "user" \
                            and not any(m.get("role") == "tool" for m in rest) \
                            and P.claims_done_without_tools(reply):
                        # no tool has ever run in this conversation: "Created table.py" cannot be true (a later
                        # summary of real earlier changes is fine: 15/12 r7 e03)
                        _log.warning("reply claims a change but no tool ran; asking Copilot to do it")
                        fix = P.NUDGE_NOT_DONE
                    elif tools and _retry == 0 and rest and rest[-1].get("role") == "user" \
                            and P.describes_change_only(reply, P._content(rest[-1].get("content"))):
                        _log.warning("reply shows the change instead of making it; asking Copilot to apply it")
                        fix = P.NUDGE_APPLY
                    else:
                        break
                    reply = self._send(fix, "")
                    parsed = P.parse_reply(reply, schemas)
                break
            except ModelLimitError as ex:
                if self._cancel.is_set():
                    return Result("", [], aborted=True)
                _log.warning("model limit: %s", str(ex)[:200])
                nxt = self.backend.use_next_model()
                if not nxt:
                    raise BackendError(f"Copilot: {ex}") from ex
                _log.info("switching to model %s in a new chat (history replayed)", nxt)
                self._forget(conv)
                conv = None
            except BackendError as ex:
                if self._cancel.is_set():
                    self._forget(conv)        # what reached Copilot is unknown: the next request replays
                    return Result("", [], aborted=True)
                if recovered or isinstance(ex, (ErrorCard, ThrottledError)):
                    raise
                recovered = True
                _log.warning("Copilot page failed (%s); restarting the browser and replaying the history",
                             str(ex)[:200])
                try:
                    self.backend.close()
                except Exception:  # noqa: BLE001
                    pass
                self.convs.clear()
                self.current, self.fresh, conv = None, False, None
        else:
            raise BackendError("Copilot kept refusing the request (model limits).")
        if self._cancel.is_set():
            _log.info("client went away: reply dropped, chat kept for the next request")
            conv.keys = [k for k in keys]          # the chat holds this request, not an answer the client saw
            return Result("", [], aborted=True)
        for c in parsed.calls:
            conv.names[c.id] = c.name
        conv.keys = keys + [self._reply_key(parsed)]
        conv.turns += self._sends
        conv.chat_url = self._chat_url() or conv.chat_url
        conv.used = time.time()
        return Result(parsed.text, parsed.calls, len(text), len(reply))

    # -------------------------------------------------------------- helpers
    @staticmethod
    def _reply_key(parsed: P.Parsed) -> str:
        if parsed.calls:
            return "assistant:calls:" + ",".join(c.id for c in parsed.calls)
        return "assistant:" + _h(parsed.text)

    @staticmethod
    def _title(rest: list) -> str:
        """Session titles are made here, without a Copilot round trip."""
        user = next((P._content(m.get("content")) for m in rest if m.get("role") == "user"), "")
        if "<message>" in user:
            user = user.split("<message>", 1)[1].split("</message>", 1)[0]
        line = " ".join(user.split())
        return (line[:57] + "…") if len(line) > 60 else (line or "New session")

    @staticmethod
    def _recap(rest: list) -> str:
        last = next((P._content(m.get("content")) for m in reversed(rest) if m.get("role") == "user"), "")
        return make_recap(last) if last else ""

    def _match(self, shash: str, keys: list):
        best = None
        for c in self.convs:
            n = len(c.keys)
            if c.system_hash == shash and n < len(keys) and keys[:n] == c.keys:
                if best is None or n > len(best.keys):
                    best = c
        return best

    def _log_miss(self, keys: list) -> None:
        """Why no known chat matched (hashes and roles only: no conversation text in the log)."""
        c = max(self.convs, key=lambda c: c.used)
        n = 0
        while n < min(len(c.keys), len(keys)) and c.keys[n] == keys[n]:
            n += 1
        kind = lambda k: k.split(":", 1)[0] + (":calls" if ":calls:" in k else "")
        _log.info("no chat matches this history: newest chat knows %d message(s), request has %d, they agree on the "
                  "first %d; next known %s, next sent %s", len(c.keys), len(keys), n,
                  kind(c.keys[n]) if n < len(c.keys) else "-", kind(keys[n]) if n < len(keys) else "-")

    def _chat_url(self) -> str:
        try:
            return self.backend.chat_url or ""
        except Exception:  # noqa: BLE001
            return ""

    def _enter(self, conv: Conversation) -> bool:
        """Put the browser on `conv`'s Copilot chat. False: it cannot be reopened (replay instead)."""
        if self.current is conv:
            return True
        if not conv.chat_url:
            return False
        try:
            ok = self.backend.open_chat(conv.chat_url)
        except BackendError:
            ok = False
        if ok:
            self.current = conv
            return True
        self._forget(conv)
        return False

    def _model_for(self, requested: str) -> str:
        """OpenCode model id -> Copilot picker name ("" = the configured default chain)."""
        return (self.models or {}).get(requested, "")

    def _open(self, shash: str, model: str = "") -> Conversation:
        if model and hasattr(self.backend, "model") and model != getattr(self.backend, "model", ""):
            _log.info("model for this chat: %s", model)
            self.backend.model = model
            self.fresh = False
        elif not model and self.default_model is not None and getattr(self.backend, "model", None) != self.default_model:
            self.backend.model = self.default_model
            self.fresh = False
        if self.fresh:
            self.fresh = False                      # start-up already opened this empty chat
        else:
            self.backend.new_chat()
        conv = Conversation(shash, [])
        self.convs.append(conv)
        if len(self.convs) > self.MAX_CONVERSATIONS:
            self.convs.sort(key=lambda c: c.used)
            self.convs.pop(0)
        self.current = conv
        return conv

    def _forget(self, conv) -> None:
        if conv in self.convs:
            self.convs.remove(conv)
        if self.current is conv:
            self.current = None

    CARD_RETRIES = 2          # Copilot's "Something went wrong" card: retried this often, each in a new chat
    CARD_PAUSE = 3.0
    REPLAY_BUDGET = 45000     # history replayed into a new chat: older tool results shrink first
    OLD_RESULT_CAP = 1500

    @classmethod
    def _replay_text(cls, system: str, tools: list, rest: list, names: dict) -> str:
        head = P.first_message(system, tools)
        if len(rest) == 1 and rest[0].get("role") == "user":
            return head + "\n\n# User request\n" + P._content(rest[0].get("content"))
        rendered = [P.render_message(m, names) for m in rest]
        if sum(map(len, rendered)) > cls.REPLAY_BUDGET:
            last_user = max((i for i, m in enumerate(rest) if m.get("role") == "user"), default=0)
            rendered = [P.render_message(m, names, cls.OLD_RESULT_CAP if i < last_user else 0)
                        for i, m in enumerate(rest)]
        return (head + "\n\n# Conversation so far (continue from the last message)\n" + "\n\n".join(rendered))

    THROTTLE_WAITS = (30, 60, 120)     # seconds before each new try when Copilot says "too many requests"

    def _send_patiently(self, part: str) -> str:
        """Send one message; while Copilot limits requests, wait and send it again in the same chat. Its notice is
        never an answer (16/12 n7: it was passed to OpenCode, and the nudge that followed made it worse)."""
        for wait in (*self.THROTTLE_WAITS, None):
            try:
                return self.backend.send(part)
            except ThrottledError as ex:
                if wait is None:
                    raise ThrottledError("Copilot is limiting requests (too many in a short time) and still refuses "
                                         f"after {sum(self.THROTTLE_WAITS)} s. Wait a few minutes, then send your "
                                         "message again.") from ex
                _log.warning("Copilot limits requests: sending again in %d s", wait)
                print(f"Copilot is limiting requests; trying again in {wait} s...", flush=True)
                if self._cancel.wait(wait):
                    raise                       # stopped in OpenCode meanwhile
        raise AssertionError("unreachable")

    def _send(self, text: str, recap: str) -> str:
        limit = int(getattr(self.backend, "max_message_chars", 15000) or 15000)
        parts = split_message(text, limit, recap)
        self._sends += len(parts)
        for i, part in enumerate(parts[:-1], 1):
            _log.info("sending part %d/%d (%d chars)", i, len(parts), len(part))
            self._send_patiently(part)
        t0 = time.time()
        reply = self._send_patiently(parts[-1])
        _log.info("sent %d chars in %d part(s), reply %d chars after %.1fs", len(text), len(parts), len(reply),
                  time.time() - t0)
        return reply
