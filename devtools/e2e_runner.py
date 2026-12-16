"""Runs the real end-to-end jobs on a Windows PC: the built m365.exe + OpenCode + the real Copilot in Edge.

    devtools\\start_e2e.bat                 set up .venv when missing, then watch testruns\\queue
    devtools\\start_e2e.bat login           once: sign in to Copilot in the test Edge profile

Everything lives in this repository folder: .venv, tools\\opencode, dist\\m365, testdata, testruns (results) and
.edge-profile (the signed-in test profile). Optional devtools\\e2e_local.json (not in git) holds bridge settings for
this PC, for example {"account": "me@example.com", "profile_dir": "..."}.

A job is a JSON file in testruns\\queue (devtools/make_e2e_jobs.py writes them), run one at a time in name order:
    {"id": "...", "kind": "build"}          PyInstaller -> dist\\m365\\m365.exe
    {"id": "...", "kind": "unit_tests"}     bridge unit tests
    {"id": "...", "kind": "opencode", "workspace": "calc", "prompt": "...", ...}
Results: testruns\\<id>\\result.json and the logs next to it. testruns\\cancel\\<id> stops a running job,
testruns\\STOP ends the runner. It restarts by itself when this file changes."""
from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import traceback
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
BRIDGE = REPO / "bridge"
RUNS = REPO / "testruns"
EXE = REPO / "dist" / "m365" / "m365.exe"
OPENCODE = REPO / "tools" / "opencode"
LOCAL = REPO / "devtools" / "e2e_local.json"
POLL = 2.0
RESERVED = {"queue", "running", "done", "cancel"}


def now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def write_json(path: Path, data: dict) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def bridge_config(extra: dict | None = None) -> dict:
    """bridge.json of a test run: this PC's settings, then the job's own."""
    cfg = {"profile_dir": str(REPO / ".edge-profile")}
    if LOCAL.is_file():
        cfg.update(json.loads(LOCAL.read_text(encoding="utf-8-sig")))
    cfg["auto_login"] = False            # unattended: an expired sign-in must fail fast, not wait for a user
    cfg.update(extra or {})
    cfg["profile_dir"] = str(Path(cfg["profile_dir"]).expanduser())
    return cfg


# ------------------------------------------------------------------ processes
def kill_tree(pid: int) -> None:
    subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True)


def kill_port(port: int) -> None:
    """Stop the bridge that m365.exe started in its own console."""
    ps = (f"Get-NetTCPConnection -LocalPort {port} -State Listen -ErrorAction SilentlyContinue | "
          "Select-Object -ExpandProperty OwningProcess -Unique")
    out = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True).stdout
    for pid in {int(x) for x in out.split() if x.isdigit()}:
        kill_tree(pid)


def free_port() -> int:
    """A port of its own for every job: never the bridge of the user or of another test run."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def run(cmd: list, jid: str, minutes: float, log, cwd: Path, env: dict):
    """Run a command; its exit code, "timeout" or "cancelled"."""
    proc = subprocess.Popen(cmd, cwd=str(cwd), env=env, stdout=log, stderr=subprocess.STDOUT,
                            stdin=subprocess.DEVNULL)
    end, cancel = time.time() + minutes * 60, RUNS / "cancel" / jid
    while True:
        try:
            return proc.wait(timeout=POLL)
        except subprocess.TimeoutExpired:
            why = "cancelled" if cancel.exists() else "timeout" if time.time() > end else ""
            if why:
                kill_tree(proc.pid)
                proc.wait(timeout=30)
                return why


# ------------------------------------------------------------------ jobs
def job_build(job: dict, out: Path) -> dict:
    with open(out / "build.log", "w", encoding="utf-8") as log:
        rc = run([sys.executable, "-m", "PyInstaller", "--noconfirm", str(REPO / "packaging" / "m365.spec")],
                 job["id"], job.get("timeout_min", 20), log, REPO, dict(os.environ))
    if rc != 0:
        return {"rc": rc, "error": f"build rc = {rc}"}
    shutil.copy2(REPO / "packaging" / "m365-opencode.cmd", EXE.parent)      # next to m365.exe, as installed
    env = dict(os.environ, PATH=str(OPENCODE) + os.pathsep + os.environ.get("PATH", ""))

    def says(*cmd) -> str:
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90, env=env)
        return f"rc={r.returncode}\n{r.stdout}{r.stderr}"
    version = says(str(EXE), "--bridge-version")
    alias = says("cmd", "/c", str(EXE.parent / "m365-opencode.cmd"), "--bridge-version")
    helps, serve = says(str(EXE), "--help"), says(str(EXE), "bridge", "--help")
    (out / "smoke.log").write_text("\n\n".join((version, alias, helps, serve)), encoding="utf-8")
    bad = [name for name, ok in (
        ("--bridge-version", version.startswith("rc=0")), ("m365-opencode alias", alias == version),
        ("--help (ours)", "m365 bridge" in helps), ("--help (OpenCode's)", "SUBCOMMANDS" in helps.upper()
                                                    or "COMMANDS" in helps.upper()),
        ("bridge --help", serve.startswith("rc=0") and "--port" in serve)) if not ok]
    return {"rc": 0, "version": version.split("\n")[1].strip(), "error": f"m365.exe: {', '.join(bad)} failed" if bad else None}


def job_unit_tests(job: dict, out: Path) -> dict:
    env = dict(os.environ, PYTHONUTF8="1", M365_HOME=str(out / "home"))
    with open(out / "unit_tests.log", "w", encoding="utf-8") as log:
        rc = run([sys.executable, "-m", "unittest", "discover", "-s", "tests", "-v"], job["id"],
                 job.get("timeout_min", 20), log, BRIDGE, env)
    return {"rc": rc, "error": None if rc == 0 else f"unit tests rc = {rc}"}


def job_opencode(job: dict, out: Path) -> dict:
    """What a user does: `m365 run "..."` in a project folder (a copy of testdata/<workspace>). m365.exe starts its
    own bridge, then OpenCode. The run never touches the user's own ~/.m365 or OpenCode config."""
    if not EXE.is_file():
        return {"rc": None, "error": f"{EXE} is missing: run a build job first"}
    ws, home, port = out / "ws", out / "home", free_port()
    shutil.copytree(REPO / "testdata" / job["workspace"], ws)
    conf = (REPO / "config" / "opencode.jsonc").read_text(encoding="utf-8")
    conf = conf.replace("http://127.0.0.1:4143/v1", f"http://127.0.0.1:{port}/v1")
    if job.get("opencode_model"):
        conf = conf.replace('"model": "m365/copilot"', f'"model": "m365/{job["opencode_model"]}"')
    (ws / "opencode.jsonc").write_text(conf, encoding="utf-8")
    home.mkdir()
    write_json(home / "bridge.json", dict(bridge_config(job.get("bridge_config")), port=port))
    env = dict(os.environ, PYTHONUTF8="1", M365_HOME=str(home), M365_OPENCODE_SKIP_CONFIG="1",
               M365_BRIDGE_PORT=str(port), PATH=str(OPENCODE) + os.pathsep + os.environ.get("PATH", ""))
    env.pop("PYTHONPATH", None)
    prompts, secs, rc = job.get("prompts") or [job["prompt"]], [], None
    try:
        with open(out / "opencode.log", "w", encoding="utf-8") as log:
            for i, prompt in enumerate(prompts):
                if i and job.get("kill_bridge_between"):
                    kill_port(port)                      # the bridge dies between turns: the next one must recover
                    log.write("\n(bridge killed between turns)\n")
                log.write(f"\n===== turn {i + 1}/{len(prompts)} =====\n")
                log.flush()
                more = ["--continue"] if i and not job.get("no_continue") else []
                t0 = time.time()
                rc = run([str(EXE), "run", "--auto", *more, prompt.replace("{python}", sys.executable)], job["id"],
                         job.get("timeout_min", 5 * len(prompts)), log, ws, env)
                secs.append(round(time.time() - t0, 1))
                if rc != 0:
                    break
    finally:
        kill_port(port)
    return {"rc": rc, "turn_secs": secs, "error": None if rc == 0 else f"m365 rc = {rc}"}


KINDS = {"build": job_build, "unit_tests": job_unit_tests, "opencode": job_opencode}


def run_job(job: dict) -> dict:
    out = RUNS / job["id"]
    if out.exists():
        out.rename(RUNS / f"{job['id']}.prev-{time.strftime('%Y%m%d-%H%M%S')}")
    out.mkdir(parents=True)
    write_json(out / "job.json", job)
    result, t0 = {"id": job["id"], "kind": job["kind"], "started": now()}, time.time()
    try:
        result.update(KINDS[job["kind"]](job, out))
    except Exception as ex:  # noqa: BLE001
        result.update(error=f"{type(ex).__name__}: {ex}", traceback=traceback.format_exc())
    result.update(secs=round(time.time() - t0, 1), finished=now())
    write_json(out / "result.json", result)
    return result


def check_job(job) -> str:
    """Why a queued job cannot run ("" when it can)."""
    if not isinstance(job, dict):
        return "not a JSON object"
    jid = job.get("id")
    if not (isinstance(jid, str) and re.fullmatch(r"\w[\w.-]*", jid)) or jid.lower() in RESERVED:
        return f"bad id {jid!r}"
    return "" if job.get("kind") in KINDS else f"bad kind {job.get('kind')!r} ({' | '.join(KINDS)})"


# ------------------------------------------------------------------ commands
def login() -> int:
    """Sign in once, in the test profile (the user types; nothing is stored here but Edge's own profile)."""
    cfg = RUNS / "login.json"
    RUNS.mkdir(exist_ok=True)
    write_json(cfg, bridge_config())
    return subprocess.call([sys.executable, "-m", "m365_bridge", "login", "--config", str(cfg)], cwd=str(BRIDGE))


def watch() -> int:
    for d in RESERVED:
        (RUNS / d).mkdir(parents=True, exist_ok=True)
    source = Path(__file__).stat().st_mtime

    def beat(state: str, jid=None):
        write_json(RUNS / "_runner.json", {"pid": os.getpid(), "time": now(), "state": state, "job": jid,
                                           "python": sys.executable})
    print(f"Watching {RUNS / 'queue'} (create {RUNS / 'STOP'} to stop)", flush=True)
    while not (RUNS / "STOP").exists():
        if Path(__file__).stat().st_mtime != source:
            print("e2e_runner.py changed: restarting", flush=True)
            return 75                                   # start_e2e.bat starts it again
        jobs = sorted((RUNS / "queue").glob("*.json"))
        if not jobs:
            beat("idle")
            time.sleep(POLL)
            continue
        jf = jobs[0]
        try:
            job = json.loads(jf.read_text(encoding="utf-8"))
            why = check_job(job)
        except (OSError, ValueError) as ex:
            job, why = None, str(ex)
        if why:
            print(f"{jf.name}: rejected ({why})", flush=True)
            jf.replace(RUNS / "done" / (jf.name + ".invalid"))
            continue
        running = RUNS / "running" / jf.name
        jf.replace(running)
        beat("running", job["id"])
        print(time.strftime("%H:%M:%S"), job["id"], "...", flush=True)
        res = run_job(job)
        (RUNS / "cancel" / job["id"]).unlink(missing_ok=True)
        running.replace(RUNS / "done" / jf.name)
        print(time.strftime("%H:%M:%S"), job["id"], res.get("error") or "ok", f"({res['secs']}s)", flush=True)
    beat("stopped")
    return 0


if __name__ == "__main__":
    if os.name != "nt":
        sys.exit("Windows only: these tests drive the real m365.exe and Edge.")
    sys.exit(login() if sys.argv[1:] == ["login"] else watch())
