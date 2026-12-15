"""User input helpers: pasted blocks, @file mentions, splitting long messages (no I/O but reading mentioned files)."""
from __future__ import annotations

import re


BLOCK_MARK = '"""'
_TRAIL = ".,;:!?)]}'\""
_MENTION = re.compile(r'(?<![\w.@])@(?:"([^"\n]+)"|([^\s"@]+))')


def make_recap(text: str) -> str:
    """The request on one line; a long one is shortened to its first 400 and last 200 chars."""
    one = " ".join(text.split())
    if len(one) > 600:
        one = one[:400] + " … " + one[-200:]
    return one


def part_prefix(i: int, n: int, recap: str = "") -> str:
    if i == n:
        if recap:
            return f"[PART {n}/{n}: the last part. The original request again: «{recap}». Now carry out the request]\n"
        return f"[PART {n}/{n}: the last part. Now carry out the request]\n"
    return f'[PART {i}/{n}: just take it in, do NOT answer yet; reply with exactly "Received part {i}/{n}"]\n'


def _chunks(text: str, cap: int) -> list[str]:
    out, cur = [], ""
    for line in text.splitlines(keepends=True):
        if len(cur) + len(line) <= cap:
            cur += line
            continue
        if cur:
            out.append(cur)
            cur = ""
        while len(line) > cap:          # a single line longer than a part: hard split
            out.append(line[:cap])
            line = line[cap:]
        cur = line
    if cur:
        out.append(cur)
    return out


def split_message(text: str, budget: int, recap: str = "", lead: int = 0) -> list[str]:
    """Parts of at most `budget` chars (prefix included); bodies concatenate back to `text`. The last prefix
    restates `recap` when given. `lead` = number of parts sent before these (numbering only); with lead > 0
    even a text that fits gets a prefix."""
    if len(text) <= budget and not lead:
        return [text]
    n = 1 if lead else 2
    while True:
        t = n + lead
        longest = max(len(part_prefix(t - 1, t)), len(part_prefix(t, t, recap)))
        cap = budget - longest
        if cap < 1:
            raise ValueError("budget too small to split")
        chunks = _chunks(text, cap) or [""]
        if len(chunks) <= n:
            n = len(chunks)
            break
        n = len(chunks)
    t = n + lead
    return [part_prefix(i + lead, t, recap) + body for i, body in enumerate(chunks, 1)]
