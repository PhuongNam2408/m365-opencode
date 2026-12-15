"""m365: OpenCode with Microsoft 365 Copilot (through Edge) as its model.

    m365 [opencode args]    start OpenCode (starts the bridge in a minimized window when needed)
    m365 login              open Edge (visible) so you sign in once; password/MFA are yours to type
    m365 bridge [--port N]  only the bridge: http://127.0.0.1:N/v1 (Edge hidden; --show to watch it)

Everything else goes to OpenCode as it is (for example: m365 run "...", m365 serve, m365 auth login).
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import sys
from pathlib import Path

from . import log, paths
from .backends.base import BackendError, NotSignedIn

from .core import Bridge
from . import state
from .server import Worker, serve

DEFAULT_PORT = 4143
# OpenCode model id -> Copilot model picker name ("" = "model"/"model_fallbacks" from the config)
DEFAULT_MODELS = {"copilot": "", "opus": "Opus 5.5", "sonnet": "Sonnet 5.5", "gpt": "GPT-6.2 Sol", "auto": "Auto"}
VERSION = "0.1.3"


def load_config(path: str | None) -> dict:
    """--config, else bridge.json next to the program, else <user dir>/bridge.json, else defaults."""
    for p in ([Path(path)] if path else [paths.app_dir() / "bridge.json", paths.user_dir() / "bridge.json"]):
        if p.is_file():
            return json.loads(p.read_text(encoding="utf-8-sig"))
        if path:
            raise SystemExit(f"Cannot read the config file {p}")
    return {}


def make_backend(cfg: dict, headless: bool, model: str | None, window: str = "normal"):
    fake = os.environ.get("M365_BRIDGE_FAKE_BACKEND")      # tests: scripted Copilot, no browser
    if fake:
        from .backends.fake import FakeBackend
        return FakeBackend(fake)
    from .backends.edge import EdgeBackend
    be = EdgeBackend(
        url=cfg.get("copilot_url", "https://m365.cloud.microsoft/chat"),
        profile_dir=str(paths.profile_dir(cfg)),
        headless=headless,
        selectors_path=str(paths.resource_dir() / "selectors.json"),
        reply_timeout=cfg.get("reply_timeout_sec", 300),
        reply_hard_cap=cfg.get("reply_hard_cap_sec", 2400),
        max_message_chars=cfg.get("max_message_chars", 15000),
        model=model if model is not None else cfg.get("model", ""),
        channel=cfg.get("browser_channel", "msedge"),
        window=window,
        account=cfg.get("account", ""),
        fallback_models=cfg.get("model_fallbacks", []),
    )
    be.start_timeout = float(cfg.get("reply_start_timeout_sec", 90))
    be.stall_timeout = float(cfg.get("reply_stall_timeout_sec", 90))
    return be


def cmd_login(cfg: dict) -> int:
    be = make_backend(cfg, headless=False, model=None)
    try:
        be.login()
    finally:
        be.close()
    print("Done. From now on just run: m365 (in your project folder).")
    return 0


def _startup_watchdog(secs: int):
    """If opening Copilot takes longer than `secs`, say so on the console and write every thread's stack into the
    log (where it is stuck), then keep waiting. Returns the function that cancels it."""
    import faulthandler
    import threading
    path = log.current_path()
    fh = open(path, "a", encoding="utf-8") if path else None
    done = threading.Event()

    def report():
        if done.wait(secs):
            return
        print(f"Still opening Copilot after {secs} s. Details for a bug report are in the log: {path}", flush=True)
        log.get("bridge").warning("start-up slower than %ss: thread stacks follow", secs)
        if fh:
            faulthandler.dump_traceback(file=fh, all_threads=True)
            fh.flush()
    threading.Thread(target=report, daemon=True, name="startup-watchdog").start()

    def cancel():
        done.set()
    return cancel


def cmd_bridge(cfg: dict, args) -> int:
    # Edge runs as a real window placed off the screen: headless Edge hung on a freshly signed-in profile
    # (15/12) and company sign-in (SSO, conditional access) is made for a normal browser. "headless": true opts in.
    headless = bool(cfg.get("headless", False)) and not args.show
    window = "normal" if args.show else cfg.get("window", "offscreen")
    models = cfg.get("models") or DEFAULT_MODELS
    port = args.port or int(cfg.get("port", DEFAULT_PORT))
    state.write(port, "starting")

    def factory():
        be = make_backend(cfg, headless=headless, model=args.model, window=window)
        watchdog = _startup_watchdog(int(cfg.get("startup_report_sec", 90)))
        try:
            try:
                be.new_chat()                           # sign-in check + model choice before taking requests
            except NotSignedIn as ex:
                if not cfg.get("auto_login", True):
                    raise
                watchdog()
                be.close()
                print(f"{ex}\nOpening an Edge window so you can sign in (including MFA)...", flush=True)
                state.write(port, "signing_in", "Sign in to Microsoft in the Edge window that just opened "
                                                "(including MFA). Waiting up to 10 minutes...")
                login_be = make_backend(cfg, headless=False, model=None)       # a normal, visible window
                try:
                    login_be.login()
                finally:
                    login_be.close()
                be = make_backend(cfg, headless=headless, model=args.model, window=window)
                be.new_chat()
        finally:
            watchdog()
        if getattr(be, "model_warning", None):
            print("Warning:", be.model_warning)
        print(f"Copilot ready · model: {getattr(be, 'current_model', '') or 'default'}")
        bridge = Bridge(be, models)
        bridge.fresh = True
        return bridge

    worker = Worker(factory)
    worker.start()
    print("Opening Copilot (Edge " + ("headless" if headless else "visible" if window == "normal" else
                                     "in an off-screen window") + ")...")
    try:
        worker.ready.result()
    except BackendError as ex:
        state.write(port, "error", str(ex))
        print("Error:", ex)
        if "login" in str(ex).lower() or "sign" in str(ex).lower():
            print("Run: m365 login   (sign in once in the Edge window)")
        return 1
    try:
        httpd = serve(worker, "127.0.0.1", port, list(models))
    except OSError as ex:
        print(f"Cannot open port {port} ({ex}). Another m365-bridge may be running; "
              f"or set another \"port\" in bridge.json (and M365_BRIDGE_PORT for m365).")
        worker.submit(lambda b: b.backend.close()).result(timeout=15)
        worker.stop()
        state.write(port, "error", f"Cannot open port {port}: {ex}")
        return 1
    state.write(port, "ready")
    print(f"m365-bridge {VERSION} running: http://127.0.0.1:{port}/v1   (Ctrl+C to stop)")
    print(f"Log: {log.current_path()}")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("Stopped.")
    finally:
        httpd.server_close()
        done = worker.submit(lambda b: b.backend.close())
        worker.stop()
        try:
            done.result(timeout=15)
        except Exception:  # noqa: BLE001
            pass
    return 0


def _utf8_output() -> None:
    """Vietnamese text must never crash a print: output to a pipe or file on Windows gets the ANSI code page (cp1252
    on the GitHub runner, 10/12: --help died with UnicodeEncodeError). Pipes and files get UTF-8; a console keeps its
    own encoding, with unknown characters replaced."""
    for stream in (sys.stdout, sys.stderr):
        try:
            if stream.isatty():
                stream.reconfigure(errors="replace")
            elif (stream.encoding or "").replace("-", "").lower() != "utf8":
                stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError, OSError):
            pass


def main(argv=None) -> int:
    _utf8_output()
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] not in ("bridge", "login", "-h", "--help", "--bridge-version"):
        from .launcher import launch
        return launch(argv)
    if argv[0] in ("-h", "--help"):
        from .launcher import opencode_help
        print(__doc__, flush=True)
        return opencode_help()
    if argv[0] == "--bridge-version":
        print(VERSION)
        return 0
    ap = argparse.ArgumentParser(prog="m365", description=__doc__.splitlines()[0])
    ap.add_argument("command", choices=["bridge", "login"])
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--show", action="store_true", help="show the Edge window (hidden by default)")
    ap.add_argument("-m", "--model", default=None, help="Copilot model (e.g. Opus 5.5, GPT-6.2 Sol, Auto)")
    ap.add_argument("--config", default=None)
    args = ap.parse_args(argv)
    cfg = load_config(args.config)
    log.setup(paths.user_dir(), cfg.get("log_level", "INFO"))
    log.get("bridge").info("m365-bridge %s: %s (python %s)", VERSION, args.command, sys.version.split()[0])
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, signal.default_int_handler)
    return cmd_login(cfg) if args.command == "login" else cmd_bridge(cfg, args)


if __name__ == "__main__":
    sys.exit(main())
