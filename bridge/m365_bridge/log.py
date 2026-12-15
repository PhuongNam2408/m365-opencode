"""Diagnostic log: one file per process, <user dir>/logs/m365-YYYYMMDD-HHMMSS-<pid>.log (UTF-8), so
concurrent windows never share or rotate a file another process holds. Lines: `HH:MM:SS.mmm LEVEL area
message` (the date is in the file name). INFO never holds prompt/reply text or file contents (sizes, names, paths,
commands, timings, notices and errors only); DEBUG adds the first CONTENT_CHARS characters of each request, sent
message and reply. A log that cannot be written never stops the program: one console warning, then no file log."""
from __future__ import annotations

import logging
import os
import re
import sys
import time
from pathlib import Path

# releases up to 0.1.2 named their logs m365-cli-...: still matched, so that old files are pruned too
LOG_NAME_RE = re.compile(r"^m365-(?:cli-)?\d{8}-\d{6}-(\d+)\.log$")
KEEP_FILES, KEEP_BYTES = 30, 50 * 1024 * 1024       # retention of <user dir>/logs at start-up
CONTENT_CHARS = 300                                 # DEBUG: characters kept of a request / message / reply
LEVELS = {"DEBUG": logging.DEBUG, "INFO": logging.INFO, "WARNING": logging.WARNING}
LOG_OFF = "the program keeps running without a log"
_OFF = logging.CRITICAL + 10                        # no file log: nothing is even formatted

_root = logging.getLogger("m365")
_root.addHandler(logging.NullHandler())             # never Python's last-resort handler on stderr
_root.propagate = False
_root.setLevel(_OFF)
_handler = None


def _say(text: str) -> None:
    """One console warning, never an exception."""
    try:
        print("Warning: " + text, flush=True)
    except Exception:  # noqa: BLE001 - a console that cannot print either
        pass


class _FileHandler(logging.FileHandler):
    """A file handler whose first write failure (disk full, file gone read-only) prints one warning and turns the
    file log off; a record that cannot be formatted (a bug in a log call) or encoded (a lone surrogate in a Windows
    path) is dropped alone, the log goes on."""

    def handleError(self, record) -> None:
        err = sys.exc_info()[1]
        if isinstance(err, UnicodeError) or not isinstance(err, (OSError, ValueError)) or self is not _handler:
            return
        _disable(f"cannot write the log file {self.baseFilename} ({err})")


def _disable(why: str) -> None:
    global _handler
    h, _handler = _handler, None
    if h is not None:
        _root.removeHandler(h)
        try:
            h.close()
        except Exception:  # noqa: BLE001
            pass
    _root.setLevel(_OFF)
    _say(f"{why}; {LOG_OFF}.")


class _Formatter(logging.Formatter):
    def format(self, record) -> str:
        t = time.localtime(record.created)
        area = record.name.split(".", 1)[1] if "." in record.name else record.name
        # one physical line per record: every character str.splitlines() breaks on (\r, \x0b, \x0c, \x1c-\x1e, \x85,
        # U+2028/2029, ...) becomes \\n, so no piece of a message can pass for a line of its own
        msg = "\\n".join(record.getMessage().splitlines())
        text = f"{time.strftime('%H:%M:%S', t)}.{int(record.msecs):03d} {record.levelname:<7} {area:<7} {msg}"
        if record.exc_info:
            text += "\n" + self.formatException(record.exc_info)
        return text


# ------------------------------------------------------------------------------------------------ set up / close
def setup(user_dir: Path, level: str = "INFO", path: Path | None = None) -> Path | None:
    """Log this process to `path`, or to a new file in <user_dir>/logs (then the folder is pruned: the newest
    KEEP_FILES files, at most KEEP_BYTES). Returns the file, or None when it cannot be created (one console warning)."""
    close()
    folder = None
    try:
        if path is None:
            folder = Path(user_dir) / "logs"
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / time.strftime(f"m365-%Y%m%d-%H%M%S-{os.getpid()}.log")
        else:
            path = Path(path)
            path.parent.mkdir(parents=True, exist_ok=True)
        handler = _FileHandler(str(path), mode="a", encoding="utf-8", errors="backslashreplace")
    except OSError as ex:
        _say(f"cannot create a log file in {folder or Path(path).parent} ({ex}); {LOG_OFF}.")
        return None
    global _handler
    handler.setFormatter(_Formatter())
    _handler = handler
    _root.addHandler(handler)
    set_level(level)
    if folder is not None:
        prune(folder, own=path)
    return path


def set_level(level: str) -> None:
    if _handler is not None:
        _root.setLevel(LEVELS.get(str(level or "").strip().upper(), logging.INFO))


def close() -> None:
    """Stop logging to the file (it is closed: a temp folder holding it can be removed, also on Windows)."""
    global _handler
    h, _handler = _handler, None
    _root.setLevel(_OFF)
    if h is not None:
        _root.removeHandler(h)
        try:
            h.close()
        except Exception:  # noqa: BLE001
            pass


def current_path() -> Path | None:
    return Path(_handler.baseFilename) if _handler is not None else None


def get(area: str) -> logging.Logger:
    return logging.getLogger("m365." + area)


def prune(folder: Path, own: Path | None = None) -> None:
    """Keep the newest KEEP_FILES logs (by modification time) within KEEP_BYTES; older ones are deleted. Only files
    named like our logs inside `folder`; never `own`, never the file of a process still running (its pid is in
    the name), and a file that cannot be deleted (open elsewhere on Windows) is left."""
    from .procinfo import pid_alive
    try:
        files = []
        for p in Path(folder).iterdir():
            m = LOG_NAME_RE.match(p.name)
            if m and p.is_file():
                st = p.stat()
                files.append((st.st_mtime, p.name, p, st.st_size, int(m.group(1))))
    except OSError:
        return
    files.sort(key=lambda f: (f[0], f[1]), reverse=True)
    total, cut = 0, False
    for i, (_, _, p, size, pid) in enumerate(files):
        if own is not None and p == Path(own):
            total += size
            continue
        if not cut and i < KEEP_FILES and total + size <= KEEP_BYTES:
            total += size
            continue
        cut = True
        if pid != os.getpid() and pid_alive(pid):
            continue                     # another window may still write it
        try:
            p.unlink()
        except OSError:
            pass


def clip(text) -> str:
    """The first CONTENT_CHARS characters (for DEBUG lines only)."""
    return str(text)[:CONTENT_CHARS]
