# m365-opencode 0.1.2

Fixes the start-up that looked frozen ("Opening Copilot..." and nothing else).

## What's new

- **Expired sign-in is handled for you.** When your Microsoft session has expired, Copilot sends the browser to Microsoft's sign-in page. 0.1.1 waited there silently for about 2 minutes (forever-looking in headless mode). Now m365-opencode notices within about 12 seconds, opens a normal Edge window so you can sign in (including MFA), then continues in the background by itself.
- Set `"auto_login": false` in `bridge.json` to get the old behaviour (stop with "Run: m365-opencode login").
- **Copilot's "Something went wrong. Please try again." card is no longer passed to OpenCode as an answer.** The bridge retries in a new chat (history replayed) up to 2 times, then reports a clear error.
- Start-up that is still slow after 90 seconds is reported on the console, with details in the log.
- Log lines are English only; the bridge no longer ships the unused modules of the old m365-cli.

## Install

1. Download **`m365-opencode-setup-0.1.2.exe`** below and run it (no admin rights; installs to `%LOCALAPPDATA%\Programs\m365-opencode` and adds it to PATH). It replaces 0.1.1.
2. Open a new terminal in your project folder and run `m365-opencode`.

## Tested

- Windows (GitHub runner): unit tests, OpenCode + bridge end-to-end with a scripted Copilot, launcher, Edge start-up probe.
- Your PC: the expired-session case was reproduced with a real profile; the fix is covered by unit tests.
