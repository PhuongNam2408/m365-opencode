"""A tiny file through which `serve` tells the launcher what it is doing while it starts (the bridge runs in its own
minimized console, so its messages are not in the user's terminal): <user dir>/bridge-<port>.state, JSON
{"state": "starting" | "signing_in" | "ready" | "error", "message": "...", "pid": n, "time": t}."""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

from m365_cli import paths


def path(port: int) -> Path:
    return paths.user_dir() / f"bridge-{port}.state"


def write(port: int, state: str, message: str = "") -> None:
    try:
        tmp = path(port).with_suffix(".tmp")
        tmp.write_text(json.dumps({"state": state, "message": message, "pid": os.getpid(), "time": time.time()}),
                       encoding="utf-8")
        os.replace(tmp, path(port))
    except OSError:
        pass                     # only a hint for the launcher: never fails the bridge


def read(port: int) -> dict:
    try:
        return json.loads(path(port).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
