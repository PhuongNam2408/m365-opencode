"""OpenAI chat messages <-> plain text that Microsoft 365 Copilot can read and write.

Copilot has no native tool calling. The first message of a Copilot chat teaches it a text protocol whose markers
survive Copilot's markdown rendering:

    [[TOOL read]]
    filePath: src/app.py
    limit: 200
    [[END]]

    [[TOOL edit]]
    filePath: src/app.py
    [[ARG oldString]]
    ····return 1
    [[ARG newString]]
    ····return 2
    [[END]]

Tool results go back as [[RESULT <tool> <call id>]] ... [[END RESULT]] blocks.
"""
from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass, field

TOOL_START_RE = re.compile(r"^[ \t>`*]*\[\[\s*TOOL\s+([A-Za-z_][A-Za-z0-9_.\-]*)\s*\]\][ \t`*]*$", re.M | re.I)
END_RE = re.compile(r"^[ \t>`*]*\[\[\s*END\s*\]\][ \t`*]*$", re.M | re.I)
ARG_RE = re.compile(r"^[ \t>`*]*\[\[\s*ARG\s+([A-Za-z_][A-Za-z0-9_]*)\s*\]\][ \t`*]*$", re.I)
KV_RE = re.compile(r"^[ \t]*([A-Za-z_][A-Za-z0-9_]*)[ \t]*:[ \t]?(.*)$")
VISIBLE_INDENT_RE = re.compile(r"^[·→]+", re.M)
INLINE_DOTS_RE = re.compile(r"·{2,}")

TITLE_MARK = "You name conversations"


def decode_indent(text: str) -> str:
    """'····x' -> '    x', '→x' -> '\\tx' at line starts; a run of 2+ '·' inside a line becomes spaces."""
    text = VISIBLE_INDENT_RE.sub(lambda m: m.group(0).replace("·", " ").replace("→", "\t"), text)
    return INLINE_DOTS_RE.sub(lambda m: " " * len(m.group(0)), text)


def _strip_fences(lines: list) -> list:
    """Drop a stray ``` line at the start or end of a value (the block's own fence); ~~~ lines are content."""
    out = list(lines)
    while out and out[0].strip().startswith("```"):
        out.pop(0)
    while out and out[-1].strip().startswith("```"):
        if sum(1 for x in out if x.strip().startswith("```")) % 2 == 0:
            break
        out.pop()
    return out


@dataclass
class Call:
    name: str
    args: dict = field(default_factory=dict)
    id: str = ""


@dataclass
class Parsed:
    text: str
    calls: list
    errors: list


# ------------------------------------------------------------------ values


def _coerce(value: str, schema: dict):
    """A text value -> the JSON type the tool's schema asks for (strings stay as written)."""
    t = schema.get("type") if isinstance(schema, dict) else None
    if isinstance(t, list):
        t = next((x for x in t if x != "null"), None)
    v = value.strip()
    if t in ("integer", "number"):
        try:
            return int(v) if t == "integer" else float(v)
        except ValueError:
            try:
                return json.loads(v)
            except ValueError:
                return value
    if t == "boolean":
        return v.lower() in ("true", "yes", "1", "có")
    if t in ("array", "object"):
        try:
            return json.loads(v)
        except ValueError:
            if t == "array":
                return [x.strip() for x in v.split(",") if x.strip()]
            return value
    return value


def _clean_scalar(v: str) -> str:
    v = v.strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'`":
        v = v[1:-1]
    return v


def parse_reply(reply: str, tools: dict) -> Parsed:
    """Copilot's reply -> prose + tool calls. `tools`: name -> JSON schema of its parameters."""
    reply = reply.replace("\r\n", "\n").replace(" ", " ")
    calls, errors, prose = [], [], []
    pos = 0
    while True:
        m = TOOL_START_RE.search(reply, pos)
        if not m:
            prose.append(reply[pos:])
            break
        prose.append(reply[pos:m.start()])
        end = END_RE.search(reply, m.end())
        nxt = TOOL_START_RE.search(reply, m.end())
        name = m.group(1)
        if not end or (nxt and nxt.start() < end.start()):
            errors.append(f"[[TOOL {name}]] has no [[END]] line.")
            pos = m.end()
            continue
        real = next((t for t in tools if t.lower() == name.lower()), None)
        if real is None:
            errors.append(f"Unknown tool '{name}'. Available tools: {', '.join(tools)}.")
            pos = end.end()
            continue
        props = (tools[real] or {}).get("properties", {}) or {}
        args, section, buf = {}, None, []

        def close():
            args[section] = _coerce(decode_indent("\n".join(_strip_fences(buf))), props.get(section, {}))

        for line in reply[m.end():end.start()].strip("\n").split("\n"):
            am = ARG_RE.match(line)
            if am:
                if section:
                    close()
                section, buf = am.group(1), []
                continue
            if section:
                buf.append(line)
                continue
            if not line.strip() or line.strip().startswith(("```", "~~~")):
                continue
            km = KV_RE.match(line)
            if km:
                key = km.group(1)
                args[key] = _coerce(_clean_scalar(km.group(2)), props.get(key, {}))
            else:
                errors.append(f"[[TOOL {real}]]: cannot read line: {line.strip()[:80]}")
        if section:
            close()
        # names Copilot wrote in another case than the schema's
        for key in list(args):
            if key not in props:
                fix = next((p for p in props if p.lower() == key.lower()), None)
                if fix:
                    args[fix] = args.pop(key)
        missing = [p for p in (tools[real] or {}).get("required", []) or [] if p not in args]
        if missing:
            errors.append(f"[[TOOL {real}]] is missing required argument(s): {', '.join(missing)}.")
            pos = end.end()
            continue
        calls.append(Call(real, args, "call_" + uuid.uuid4().hex[:12]))
        pos = end.end()
    text = re.sub(r"```[a-zA-Z]*\s*```", "", "".join(prose)).strip()
    return Parsed(text, calls, errors)


# ------------------------------------------------------------------ prompts

PROTOCOL = """# How this conversation works (read carefully)
You are the language model behind OpenCode, a coding agent running on the user's computer. This chat is your API:
you cannot run anything yourself. When you need a tool, write tool blocks at the END of your reply and stop. The
harness runs them and sends the results in the next message.

Every tool block goes in its OWN code block: a line with ``` at the very start of the line (nothing before it),
then the block, then a line with ``` at the start of the line. Never use ````. If a value itself contains a line
starting with ``` (for example Markdown with code), write ~~~ instead of ``` inside the value.

```
[[TOOL read]]
path: src/app.py
limit: 200
[[END]]
```

```
[[TOOL edit]]
path: src/app.py
[[ARG oldString]]
def total(xs):
····return sum(xs)
[[ARG newString]]
def total(xs):
····return sum(xs, 0)
[[END]]
```

Rules:
- First line [[TOOL <tool name>]], last line [[END]].
- `name: value` lines come first, right after [[TOOL ...]]; [[ARG]] sections come after them.
- `name: value` only for short one-line values. File contents, code, oldString/newString, shell commands with
  quotes and anything with several lines go in an [[ARG name]] section: everything up to the next [[ARG ...]] or
  [[END]] is taken literally.
- The chat removes leading spaces, so inside [[ARG]] sections write every leading space as '·' and every leading tab
  as '→' (example above: '····return' = four spaces). Spaces inside a line stay normal.
- Arrays and objects: write JSON after the colon.
- Argument names must be exactly the ones listed below. Required arguments are marked *.
- Several independent tool blocks may go in one reply (each in its own code block). After the last one, stop.
- Results arrive as [[RESULT <tool> <id>]] ... [[END RESULT]]. Then continue the task.
- When the user asks you to change, add or create something in files, DO it with the tools (edit/write) in
  this reply; never only show the code. Each user message is a new request: a limit in an earlier one ("do not
  change anything") does not carry over.
- Do NOT use this chat's own code interpreter, Python sandbox or file tools: they run on Microsoft's servers, not
  on the user's computer, and the user never sees their files. Only tool blocks reach the user's computer.
- You DO have access to the user's files and shell through these tools. Never say a file is not accessible or
  that you cannot edit it: read it or edit it with a tool block.
- Answer in the language the user writes in.
- When the task is done (or you need the user), answer normally with no tool block.
- Never claim you ran a tool or saw a result you have not received.
"""


def _short(text: str, limit: int) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def describe_tools(tools: list, desc_chars: int = 400) -> str:
    """OpenAI `tools` -> a compact list (names, arguments, types, short descriptions)."""
    lines = ["# Available tools"]
    for t in tools:
        fn = t.get("function", t)
        params = fn.get("parameters") or {}
        req = set(params.get("required") or [])
        lines.append(f"\n## {fn['name']}\n{_short(fn.get('description', ''), desc_chars)}")
        for name, sch in (params.get("properties") or {}).items():
            typ = sch.get("type", "")
            if isinstance(typ, list):
                typ = "/".join(x for x in typ if x != "null")
            if "enum" in sch:
                typ = "one of " + ", ".join(map(str, sch["enum"]))
            lines.append(f"- {name}{'*' if name in req else ''} ({typ or 'any'}): {_short(sch.get('description', ''), 160)}")
    return "\n".join(lines)


def tool_schemas(tools: list) -> dict:
    out = {}
    for t in tools or []:
        fn = t.get("function", t)
        out[fn["name"]] = fn.get("parameters") or {}
    return out


def _content(c) -> str:
    if c is None:
        return ""
    if isinstance(c, str):
        return c
    parts = []
    for p in c:
        if isinstance(p, dict):
            if p.get("type") == "text":
                parts.append(p.get("text", ""))
            elif p.get("type") in ("image_url", "image", "file"):
                parts.append("[attachment not supported by this bridge]")
        else:
            parts.append(str(p))
    return "\n".join(parts)


RESULT_CAP = 12000


def cut_result(text: str, cap: int = 0) -> str:
    """A tool result longer than `cap` (default RESULT_CAP) keeps its head and tail; a note says what was cut, so the
    model can read the rest with offset/limit or a narrower search."""
    cap = cap or RESULT_CAP
    if len(text) <= cap:
        return text
    page = _cut_file_page(text, cap)
    if page is not None:
        return page
    head, tail = text[:cap * 3 // 4], text[-(cap // 6):]
    cut = len(text) - len(head) - len(tail)
    return (f"{head}\n… [bridge: {cut} characters cut from the middle of this result ({len(text)} in all); "
            f"read narrower parts (offset/limit, a more specific pattern) if you need them] …\n{tail}")


_READ_HEAD = re.compile(r"^Read file (?P<path>.+), lines (?P<a>\d+)-(?P<b>\d+)(?P<rest>.*)$")
_NUMBERED = re.compile(r"^(\d+): ")


def _cut_file_page(text: str, cap: int):
    """OpenCode's read result ("Read file p, lines A-B" + "N: line" ... + an optional continue note), too long:
    keep the lines from A on that fit, contiguous, and say exactly where to go on. No tail: a tail with the last
    lines and OpenCode's 'Continue with offset' made the model believe it had read up to there (16/12 r12 e16)."""
    lines = text.split("\n")
    m = _READ_HEAD.match(lines[0])
    if not m or len(lines) < 3 or not _NUMBERED.match(lines[1]):
        return None
    kept, size, last = [], len(lines[0]) + 300, None
    for ln in lines[1:]:
        n = _NUMBERED.match(ln)
        if not n:
            break
        if size + len(ln) + 1 > cap and kept:
            break
        kept.append(ln)
        size += len(ln) + 1
        last = int(n.group(1))
    if last is None:
        return None
    per_line = max(1, (size - len(lines[0]) - 300) // len(kept))
    fit = max(20, (cap - 400) // per_line)
    head = f"Read file {m.group('path')}, lines {m.group('a')}-{last}{m.group('rest')}"
    note = (f"[bridge: this result was cut after line {last} to fit the chat (the read asked for lines "
            f"{m.group('a')}-{m.group('b')}). Lines after {last} were NOT shown. Continue reading with offset: "
            f"{last + 1}, limit: {fit}]")
    return "\n".join([head] + kept + [note])


def encode_indent(text: str) -> str:
    def rep(m):
        return m.group(0).replace(" ", "·").replace("\t", "→")
    return re.sub(r"^[ \t]+", rep, text, flags=re.M)


def render_call(name: str, args: dict) -> str:
    """One call in the protocol: one-line values first, then [[ARG]] sections (a section runs to the next marker)."""
    out, sections = [f"[[TOOL {name}]]"], []
    for k, v in (args or {}).items():
        if isinstance(v, str) and ("\n" in v or v != v.strip() or len(v) > 120):
            sections += [f"[[ARG {k}]]", encode_indent(v)]
        elif isinstance(v, str):
            out.append(f"{k}: {v}")
        else:
            out.append(f"{k}: {json.dumps(v, ensure_ascii=False)}")
    return "\n".join(out + sections + ["[[END]]"])


def render_message(m: dict, names: dict, result_cap: int = 0) -> str:
    """One OpenAI message as text for Copilot. `names`: tool_call_id -> tool name (for results)."""
    role = m.get("role")
    text = _content(m.get("content"))
    if role == "tool":
        tid = m.get("tool_call_id", "")
        return f"[[RESULT {names.get(tid, 'tool')} {tid}]]\n{cut_result(text, result_cap)}\n[[END RESULT]]"
    if role == "assistant":
        blocks = [text] if text.strip() else []
        for tc in m.get("tool_calls") or []:
            fn = tc.get("function", {})
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except ValueError:
                args = {"arguments": fn.get("arguments")}
            blocks.append(render_call(fn.get("name", "?"), args))
        return "(your earlier reply)\n" + "\n".join(blocks)
    if role == "system":
        return f"# Harness note\n{text}"
    return text


def first_message(system: str, tools: list) -> str:
    """Opening of a Copilot chat: protocol, tools, then OpenCode's own system prompt."""
    parts = [PROTOCOL]
    if tools:
        parts.append(describe_tools(tools))
    else:
        parts.append("# Available tools\n(none in this request: answer in text only)")
    if system.strip():
        parts.append("# OpenCode instructions\n" + system.strip())
    return "\n\n".join(parts)


ESCAPED_MARKER_RE = re.compile(r"\\\[TOOL|\\\[\\\[(?:ARG|END|TOOL)")
INLINE_CODE_RE = re.compile(r"(?<!`)`[^`\n]+`(?!`)")
MARKER_RE = re.compile(r"\[\[TOOL |\[\[END\]\]")


def looks_mangled(reply: str) -> bool:
    """A reply with no usable tool call that looks like one the chat UI garbled: markdown-escaped markers, markers in
    the middle of a line, or TOOL and END on one line (seen when the block was not in a code block)."""
    if ESCAPED_MARKER_RE.search(reply):
        return True
    text = INLINE_CODE_RE.sub("", reply.replace("\r\n", "\n"))
    has_end = "[[END]]" in text
    for line in text.split("\n"):
        if "[[TOOL" in line and "[[END]]" in line:
            return True
        for m in MARKER_RE.finditer(line if has_end else ""):
            if line[:m.start()].strip(" \t"):
                return True
    return False


MANGLED = ("The chat displayed your tool blocks wrongly (they were merged into one line), so nothing was run. "
           "Send the same tool blocks again, each in its own code block that opens with ``` at the very start of a "
           "line and closes with ``` at the start of a line; inside values write ~~~ instead of ```.")

FIX_FORMAT = ("Your last reply could not be used:\n{errors}\nResend the tool block(s) in the exact format "
              "([[TOOL name]] ... [[END]], multi-line values in [[ARG name]] sections, each block in its own "
              "``` code block), or answer without tools.")


# Copilot's own error card ("Something went wrong. Please try again." + "Share feedback"), in its English or
# Vietnamese UI: not an answer. Only a short reply that STARTS like the card counts (a model may say "try again").
ERROR_CARD = re.compile(r"^\s*(sorry, )?something went wrong\b|^\s*(rất tiếc, )?đã xảy ra lỗi", re.I)


def is_error_card(reply: str) -> bool:
    text = reply.strip()
    return len(text) < 300 and "[[TOOL" not in text and bool(ERROR_CARD.search(text))


# A reply that claims it cannot reach the files instead of calling a tool (seen with the Auto model, 15/12).
NO_ACCESS = re.compile(r"(isn't|is not|not) (accessible|available)|can(no|')t (access|edit|modify|read|open)|"
                       r"(don't|do not) have (access|the ability)|unable to (access|edit|modify|read)|"
                       r"(provide|share|paste|upload|send) (me )?(the )?(contents?|text) of|"
                       r"(provide|share|paste|upload) (me )?(the|these|those|that|this) files?\b|"
                       r"\bsandbox\b|execution environment|môi trường|"
                       r"\bneed to (inspect|read|see|open|check|view|look at)\b|has(n't| not) been (read|opened)|"
                       r"can(no|')t verify|(provide|share|paste|upload|send) (me )?[\w./\\-]+\.\w{1,6}\b", re.I)
NUDGE_TOOLS = ("You do have access to the files: this harness runs your tool blocks on the user's computer. "
               "Your own sandbox or code interpreter is NOT the user's computer. "
               "Do the request now with tool blocks (format above); do not describe the change instead.")


def claims_no_access(reply: str) -> bool:
    return "[[TOOL" not in reply and bool(NO_ACCESS.search(reply))


# Stops in the middle of a file and asks the USER for the rest (Auto, 16/12 n9 e16: "The supplied content only reaches
# line 875 ... Please provide the remaining lines of devices.py"), although the read tool would give it.
WANTS_REST = re.compile(r"\b(provide|share|paste|upload|send|supply)\b[^.?!\n]{0,30}\b(remaining|rest of|remainder|"
                        r"missing|next|complete|full|entire)\b[^.?!\n]{0,30}\b(lines?|parts?|sections?|contents?|"
                        r"excerpts?|text|files?|[\w-]+\.\w{1,6})\b|"
                        r"(cung cấp|dán|gửi|tải lên)[^.?!\n]{0,40}(còn lại|đầy đủ|còn thiếu|toàn bộ)", re.I)
NUDGE_READ_ON = ("The user will not paste anything: the rest of the file is on the user's computer and you can read it. "
                 "Go on yourself with read tool blocks, offset = the line after the last one you have (or grep for a "
                 "name), until you have what the request needs.")


def asks_for_the_rest(reply: str) -> bool:
    return "[[TOOL" not in reply and bool(WANTS_REST.search(reply))


# A reply that says files were created/changed although no tool ran for this request (Auto model, 15/12 r6).
CLAIMS_DONE = re.compile(r"\b(created|updated|modified|edited|wrote|written|added|fixed|saved)\b|"
                         r"đã (tạo|sửa|cập nhật|thêm|ghi|lưu)", re.I)
NUDGE_NOT_DONE = ("No tool was run for this request, so nothing was created or changed on the user's computer yet. "
                  "Do it now with tool blocks (format above).")


def claims_done_without_tools(reply: str) -> bool:
    return "[[TOOL" not in reply and bool(CLAIMS_DONE.search(reply))


# The user asked for a change and the reply only shows or describes it (code block, "replace X with Y") with no
# tool block (Auto after a bridge restart, 16/12 r11 e17).
CHANGE_ASK = re.compile(r"\b(fix|change|create|edit|rewrite|rename|append|update|replace|remove|delete|write|"
                        r"refactor|implement|insert)\b|(?:^|[.!?\n]\s*|\b(?:and|then|please|now|also)\s+)add\b|"
                        r"\b(sửa|thêm|tạo|đổi|xóa|xoá|viết|ghi)\b", re.I)
SHOWS_CHANGE = re.compile(r"```|\breplace\b|\bchange\b .* \bto\b|\bthay\b", re.I | re.S)
NUDGE_APPLY = ("You did not do what the user asked: no tool block was in your reply, so nothing was read or changed. "
               "Use the tools now (read, grep, edit, write, ...; format above) on the user's computer.")


def describes_change_only(reply: str, ask: str) -> bool:
    """The user ORDERED a change (not a question) and the reply has no tool block: whatever it says ("Please provide
    calc.py so I can fix it", code shown, "the fix is ..."), nothing was done (16/12 r11 e17, r15 e09)."""
    ask = ask or ""
    return "[[TOOL" not in reply and bool(CHANGE_ASK.search(ask)) and "?" not in ask
