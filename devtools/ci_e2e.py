"""Windows end-to-end checks without Copilot, for CI (GitHub's Windows runner) or any Windows PC:
real OpenCode + real bridge + scripted Copilot (fake backend), and a probe of a real Edge start-up.
    python devtools/ci_e2e.py <opencode.exe> [case ...]     cases: fake_fix, launcher, edge_probe
Exit code 0 when every non-probe case passed. Prints a short report (and Markdown to $GITHUB_STEP_SUMMARY)."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
BRIDGE = REPO / "bridge"
FENCE = "`" * 3
EDIT = (f"Fixing add.\n\n{FENCE}\n[[TOOL edit]]\npath: calc.py\n[[ARG oldString]]\n····return a - b\n"
        f"[[ARG newString]]\n····return a + b\n[[END]]\n{FENCE}")
DONE = "Fixed: add now returns a + b."
PROMPT = "The add function in calc.py is wrong. Fix it (only edit the file)."


def health(port, secs):
    end = time.time() + secs
    while time.time() < end:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=3) as r:
                if r.status == 200:
                    return True
        except OSError:
            pass
        time.sleep(1)
    return False


def setup(tmp: Path, port: int):
    ws = tmp / "ws"
    shutil.copytree(REPO / "testdata" / "calc", ws)
    conf = (REPO / "config" / "opencode.jsonc").read_text(encoding="utf-8")
    (ws / "opencode.jsonc").write_text(conf.replace("http://127.0.0.1:4143/v1", f"http://127.0.0.1:{port}/v1"),
                                       encoding="utf-8")
    trace = tmp / "trace"
    script = tmp / "fake.json"
    script.write_text(json.dumps({"replies": [EDIT, DONE], "trace_dir": str(trace)}, ensure_ascii=False),
                      encoding="utf-8")
    env = dict(os.environ, M365_BRIDGE_FAKE_BACKEND=str(script), M365_HOME=str(tmp / "home"),
               PYTHONUNBUFFERED="1", PYTHONPATH=str(BRIDGE))
    return ws, trace, env


def check_fixed(ws: Path, out: str, trace: Path):
    errs = []
    code = (ws / "calc.py").read_text(encoding="utf-8")
    if "return a + b" not in code:
        errs.append("calc.py not fixed")
    if "a + b" not in out and "Fixed" not in out:
        errs.append("final answer not shown by OpenCode")
    if not (trace / "sent-1.txt").exists():
        errs.append("bridge never reached the (fake) Copilot")
    return errs


def case_fake_fix(oc: str, tmp: Path):
    port = 4150
    ws, trace, env = setup(tmp, port)
    blog = open(tmp / "bridge.log", "w", encoding="utf-8")
    br = subprocess.Popen([sys.executable, "-m", "m365_bridge", "serve", "--port", str(port)], cwd=BRIDGE, env=env,
                          stdout=blog, stderr=subprocess.STDOUT)
    try:
        if not health(port, 60):
            return ["bridge not healthy in 60 s"], (tmp / "bridge.log").read_text(encoding="utf-8")[-3000:]
        r = subprocess.run([oc, "run", "--standalone", "--auto", PROMPT], cwd=ws, env=env, capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=300)
        out = r.stdout + r.stderr
        return check_fixed(ws, out, trace), out[-3000:]
    finally:
        br.kill()


def case_launcher(oc: str, tmp: Path):
    port = 4161
    ws, trace, env = setup(tmp, port)
    env.update(M365_OPENCODE_SKIP_CONFIG="1", M365_BRIDGE_PORT=str(port),
               PATH=str(Path(oc).parent) + os.pathsep + env.get("PATH", ""))
    r = subprocess.run([sys.executable, "-m", "m365_bridge", "run", "--standalone", "--auto", PROMPT], cwd=ws, env=env,
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=400)
    out = r.stdout + r.stderr
    subprocess.run(["taskkill", "/F", "/T", "/FI", "WINDOWTITLE eq m365-opencode bridge*"], capture_output=True)
    return check_fixed(ws, out, trace), out[-3000:]


def case_edge_probe(oc: str, tmp: Path):
    """Real Edge, fresh profile, not signed in: start-up must END (ready or a clear message), never hang silently.
    Informational: the runner has no Microsoft account."""
    notes = []
    for mode, extra in (("offscreen", {}), ("headless", {"headless": True})):
        home = tmp / mode
        home.mkdir()
        (home / "bridge.json").write_text(json.dumps(dict(extra, startup_report_sec=30, auto_login=False)), encoding="utf-8")
        env = dict(os.environ, M365_HOME=str(home), PYTHONUNBUFFERED="1", PYTHONPATH=str(BRIDGE))
        env.pop("M365_BRIDGE_FAKE_BACKEND", None)
        port = 4170 + len(notes)
        t0 = time.time()
        p = subprocess.Popen([sys.executable, "-m", "m365_bridge", "serve", "--port", str(port)], cwd=BRIDGE, env=env,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                             errors="replace")
        try:
            out, _ = p.communicate(timeout=150)
            state = f"exited rc={p.returncode} after {time.time() - t0:.0f}s"
        except subprocess.TimeoutExpired:
            ready = health(port, 2)
            p.kill()
            out, _ = p.communicate()
            state = "READY (serving)" if ready else "STILL STARTING after 150s (hang)"
        logs = sorted((home / "logs").glob("*.log")) if (home / "logs").exists() else []
        tail = logs[-1].read_text(encoding="utf-8", errors="replace")[-2500:] if logs else "(no log)"
        notes.append(f"### {mode}: {state}\n```\n{out[-1500:]}\n--- log tail ---\n{tail}\n```")
    return [], "\n".join(notes)


CASES = {"fake_fix": case_fake_fix, "launcher": case_launcher, "edge_probe": case_edge_probe}


def main():
    oc, names = str(Path(sys.argv[1]).resolve()), sys.argv[2:] or list(CASES)
    report, bad = ["## Windows end-to-end (fake Copilot)"], 0
    for name in names:
        tmp = Path(tempfile.mkdtemp(prefix=f"e2e_{name}_"))
        t0 = time.time()
        try:
            errs, detail = CASES[name](oc, tmp)
        except Exception as ex:  # noqa: BLE001
            errs, detail = [f"{type(ex).__name__}: {ex}"], ""
        verdict = "PASS" if not errs else "FAIL"
        if name == "edge_probe":
            verdict = "INFO"
        else:
            bad += bool(errs)
        line = f"{verdict} {name} ({time.time() - t0:.0f}s)" + ("" if not errs else ": " + "; ".join(errs))
        print(line, flush=True)
        if errs or name == "edge_probe":
            print(detail, flush=True)
        report.append(f"- **{line}**" + (f"\n\n{detail}\n" if (errs or name == 'edge_probe') else ""))
    summ = os.environ.get("GITHUB_STEP_SUMMARY")
    if summ:
        with open(summ, "a", encoding="utf-8") as f:
            f.write("\n".join(report) + "\n")
    sys.exit(1 if bad else 0)


main()
