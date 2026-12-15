"""Check finished e2e jobs: python devtools/verify_e2e.py testruns <tag>. Prints PASS/FAIL per case."""
import json
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
VI = re.compile(r"[àáạảãâầấậẩẫăằắặẳẵèéẹẻẽêềếệểễìíịỉĩòóọỏõôồốộổỗơờớợởỡùúụủũưừứựửữỳýỵỷỹđ]", re.I)
ANSI = re.compile(r"\x1b\[[0-9;]*m")


def check(case, d: Path):
    errs = []
    res = json.loads((d / "result.json").read_text(encoding="utf-8"))
    ch = case.get("checks", {})
    if res.get("error") and not ch.get("expect_error"):
        errs.append(f"job error: {res['error']}")
    slow = [t for t in (res.get("turn_secs") or []) if t > ch.get("max_turn_secs", 240)]
    if slow:
        errs.append(f"turn too slow: {slow} s (limit {ch.get('max_turn_secs', 240)} s per turn)")
    if ch.get("max_secs") and (res.get("secs") or 0) > ch["max_secs"]:
        errs.append(f"took {res.get('secs')} s (> {ch['max_secs']} s)")
    log = ANSI.sub("", (d / "opencode.log").read_text(encoding="utf-8", errors="replace")) if (d / "opencode.log").exists() else ""
    ws = d / "ws"
    src = REPO / "testdata" / case["workspace"]
    blog = "".join(p.read_text(encoding="utf-8", errors="replace") for p in sorted((d / "home" / "logs").glob("*.log"))) \
        if (d / "home" / "logs").exists() else ""
    blog += (d / "bridge.log").read_text(encoding="utf-8", errors="replace") if (d / "bridge.log").exists() else ""
    for n in ch.get("bridge_log_contains", []):
        if n not in blog:
            errs.append(f"bridge log lacks {n!r}")
    anyof = ch.get("bridge_log_any_of")
    if anyof and not any(n in blog for n in anyof):
        errs.append(f"bridge log has none of {anyof}")
    for n in ch.get("bridge_log_not_contains", []):
        if n in blog:
            errs.append(f"bridge log has {n!r}")
    for f in ch.get("files_exist", []):
        if not (ws / f).exists():
            errs.append(f"missing {f}")
    for f, needles in ch.get("file_contains", {}).items():
        text = (ws / f).read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n") if (ws / f).exists() else ""
        errs += [f"{f} lacks {n!r}" for n in needles if n not in text]
    for f, needles in ch.get("file_not_contains", {}).items():
        text = (ws / f).read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")
        errs += [f"{f} still has {n!r}" for n in needles if n in text]
    for n in ch.get("log_contains", []):
        if n.lower() not in log.lower():
            errs.append(f"output lacks {n!r}")
    for f in ch.get("unchanged", []):
        if (ws / f).read_bytes() != (src / f).read_bytes():
            errs.append(f"{f} changed")
    for f in ch.get("crlf_kept", []):
        b = (ws / f).read_bytes()
        if b.count(b"\n") != b.count(b"\r\n"):
            errs.append(f"{f} has bare LF line endings")
    if ch.get("bridge_output_english"):
        if VI.search(blog):
            errs.append("bridge console output has Vietnamese")
    return errs, res


def main():
    runs, tag = Path(sys.argv[1]), sys.argv[2]
    plan = json.loads((REPO / "testplans" / "opencode_e2e.json").read_text(encoding="utf-8"))
    n_ok = n = 0
    for c in plan["cases"]:
        d = runs / f"{c['id']}_{tag}"
        if not (d / "result.json").exists():
            continue
        n += 1
        errs, res = check(c, d)
        n_ok += not errs
        print(f"{'PASS' if not errs else 'FAIL'} {c['id']} ({res.get('secs')}s, turns {res.get('turn_secs')})"
              + ("" if not errs else ": " + "; ".join(errs)))
    print(f"{n_ok}/{n} passed")


main()
