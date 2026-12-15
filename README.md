# m365-opencode

[OpenCode](https://github.com/anomalyco/opencode) (submodule `opencode/`) as the front end, **Microsoft 365 Copilot**
as the model: `bridge/` is a local OpenAI-compatible endpoint (`http://127.0.0.1:4143/v1`) that drives Copilot in
Microsoft Edge (Playwright). You sign in once in a visible Edge window; after that Edge runs in a window placed off the screen.

```
OpenCode --OpenAI chat/completions--> m365-bridge --Playwright--> Edge (hidden) --> m365.cloud.microsoft/chat
```

## Install and run (Windows)
**Users:** download `m365-opencode-setup-<version>.exe` from Releases and install it (no admin rights needed). Then, in
a new terminal: `m365 login` (once, sign in in Edge) and `m365` in your project folder.
`m365` passes its arguments on to OpenCode (for example `m365 run "..."`), except `m365 login` and `m365 bridge`, which
are its own (OpenCode's sign-in to other providers is `m365 auth login`). It starts m365-bridge in a minimized window
when it is not running, and creates the OpenCode config
`%USERPROFILE%\.config\opencode\opencode.jsonc` the first time.

**From source:** `python -m venv .venv`, `.venv\Scripts\pip install -r bridge\requirements.txt`, then
`scripts\m365.bat login`, and `scripts\m365.bat` (needs `tools\opencode\opencode.exe` or `opencode`
on PATH).

**Build:** GitHub Actions (`.github/workflows/windows.yml`, run by hand or by a commit message containing `[build]`)
runs the unit tests, builds `m365.exe` (PyInstaller), adds OpenCode's `opencode.exe`, makes the NSIS
installer, installs and uninstalls it silently, and publishes a Release when `VERSION` is new.

The command was `m365-opencode` up to 0.1.2; that name still works for now. PnP's *CLI for Microsoft 365* also installs a
command named `m365`: on a PC that has it, use `m365-opencode`.

## How it works
- Copilot has no tool calling: the bridge teaches Copilot to write `[[TOOL name]] ... [[END]]` blocks (each in a code
  block) and turns them into `tool_calls` for OpenCode; tool results go back as `[[RESULT ...]]` blocks.
- OpenCode sends the whole history every time; the bridge remembers what each Copilot chat has seen and sends only
  the new messages. When nothing matches (a new session, after compaction, a bridge restart) it opens a new chat and
  replays the history (older tool results shortened).
- Session titles are made locally (no Copilot round trip); long messages are split into parts.
- Stopping a request in OpenCode stops Copilot's answer; a Copilot page failure restarts the browser once; a chat moves
  to a fresh one after 150 turns.
- `bridge/m365_bridge/backends/edge.py` is the only part that touches the Copilot page (sign-in, model choice, model
  quota handling); selectors are in `bridge/selectors.json`.

## Tests
- `cd bridge && python -m unittest discover -s tests` - unit tests (protocol, conversation mapping, HTTP/SSE,
  launcher, English-only user text, installer script).
- Real end-to-end runs on Windows against real Copilot: `devtools\start_e2e.bat login` once (signs in a test Edge
  profile), then leave `devtools\start_e2e.bat` running. `python devtools/make_e2e_jobs.py --tag r1 --build` queues the
  build, the unit tests and every case of `testplans/opencode_e2e.json` (all through the built `m365.exe`);
  `python devtools/verify_e2e.py testruns r1` checks the results.
