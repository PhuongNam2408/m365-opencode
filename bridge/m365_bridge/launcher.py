"""`m365 [args]`: make sure the bridge runs, make sure OpenCode knows about it, then run OpenCode.

The bridge is started as a separate process in its own minimized console window, so it keeps serving every OpenCode
window until that console is closed; its first start takes a few seconds (Edge, sign-in check, model choice).
"""
from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from . import log, paths

from . import state

PORT = 4143
READY_WAIT = 180
SIGN_IN_WAIT = 720         # while the bridge waits for the user to sign in (MFA can take a while)


def _health(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=2) as r:
            return bool(json.loads(r.read() or b"{}").get("ready"))
    except (OSError, ValueError):
        return False


def _self_cmd() -> list:
    if getattr(sys, "frozen", False):
        return [sys.executable]
    return [sys.executable, "-m", "m365_bridge"]


def find_opencode() -> str | None:
    """opencode.exe next to the program (installer layout), in the repo's tools folder, or on PATH."""
    base = paths.app_dir()
    for cand in (base / "opencode" / "opencode.exe", base / "opencode.exe",
                 base.parent / "tools" / "opencode" / "opencode.exe", base / "opencode" / "opencode"):
        if cand.is_file():
            return str(cand)
    return shutil.which("opencode")


def ensure_config(port: int) -> Path:
    """%USERPROFILE%\\.config\\opencode\\opencode.jsonc gets the m365 provider once; an existing file without it is
    left alone (with a hint), never overwritten."""
    target = Path.home() / ".config" / "opencode" / "opencode.jsonc"
    plain = target.with_suffix(".json")
    src = paths.resource_dir() / "config" / "opencode.jsonc"
    if not src.is_file():
        src = paths.app_dir().parent / "config" / "opencode.jsonc"
    existing = target if target.exists() else (plain if plain.exists() else None)
    if existing is None:
        target.parent.mkdir(parents=True, exist_ok=True)
        text = src.read_text(encoding="utf-8").replace("http://127.0.0.1:4143/v1", f"http://127.0.0.1:{port}/v1")
        target.write_text(text, encoding="utf-8")
        print(f"Created the OpenCode config for Copilot: {target}")
    elif '"m365"' not in existing.read_text(encoding="utf-8", errors="replace"):
        print(f"Note: {existing} has no \"m365\" provider. Copy the \"providers\" section from {src} into it "
              "(or delete the file and m365 creates it again).")
    return target


def start_bridge(port: int) -> bool:
    """Start `m365 bridge` in a new minimized console (Windows) or in the background; wait until it answers."""
    cmd = _self_cmd() + ["bridge", "--port", str(port)]
    kw = {}
    if os.name == "nt":
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = 7                                  # SW_SHOWMINNOACTIVE
        kw = {"creationflags": subprocess.CREATE_NEW_CONSOLE, "startupinfo": si}
    else:
        kw = {"start_new_session": True, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    print("Starting m365-bridge (Copilot through a hidden Edge; minimized window \"m365-bridge\")...", flush=True)
    state.write(port, "starting")                           # no stale "error"/"ready" from an older run
    proc = subprocess.Popen(cmd, **kw)
    end, told = time.time() + READY_WAIT, False
    while time.time() < end:
        if _health(port):
            return True
        st = state.read(port)
        if st.get("state") == "signing_in" and not told:
            print(st.get("message") or "Sign in to Microsoft in the Edge window that just opened.", flush=True)
            end, told = time.time() + SIGN_IN_WAIT, True
        if proc.poll() is not None:
            st = state.read(port)
            why = st.get("message") if st.get("state") == "error" else ""
            print(f"m365-bridge stopped while starting: {why}" if why else
                  "m365-bridge stopped while starting. If you have not signed in yet, run: m365 login")
            return False
        time.sleep(1)
    print(f"m365-bridge is not ready after {READY_WAIT // 60 if not told else SIGN_IN_WAIT // 60} minutes: "
          "check the \"m365-bridge\" window.")
    return False


def opencode_help() -> int:
    """`m365 --help` ends with OpenCode's own help (no bridge, no Edge)."""
    oc = find_opencode()
    return subprocess.call([oc, "--help"]) if oc else 0


def launch(argv: list) -> int:
    log.setup(paths.user_dir(), "INFO")
    port = int(os.environ.get("M365_BRIDGE_PORT", PORT))
    oc = find_opencode()
    if not oc:
        print("opencode.exe not found (reinstall m365-opencode, or install OpenCode and put it on PATH).")
        return 1
    if not os.environ.get("M365_OPENCODE_SKIP_CONFIG"):        # tests: the project folder brings its own config
        ensure_config(port)
    if not _health(port) and not start_bridge(port):
        return 1
    log.get("bridge").info("launcher: opencode %s", " ".join(argv[:1]))
    old = signal.signal(signal.SIGINT, signal.SIG_IGN)      # Ctrl+C belongs to OpenCode
    try:
        return subprocess.call([oc] + argv)
    finally:
        signal.signal(signal.SIGINT, old)
