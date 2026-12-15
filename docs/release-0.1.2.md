# m365-opencode 0.1.2

Fixes the start-up that looked frozen ("Opening Copilot..." and nothing else).

## What's new

- **Expired sign-in is handled for you.** When your Microsoft session has expired, Copilot sends the browser to Microsoft's sign-in page. 0.1.1 waited there silently for about 2 minutes (forever-looking in headless mode). Now m365-opencode notices within about 12 seconds, opens a normal Edge window so you can sign in (including MFA), then continues in the background by itself.
- The terminal where you ran `m365-opencode` now tells you when to sign in and waits for you (up to 12 minutes, enough for MFA); if the bridge stops while starting, the terminal shows why.
- Set `"auto_login": false` in `bridge.json` to get the old behaviour (stop with "Run: m365-opencode login").
- **Copilot's "Something went wrong. Please try again." card is no longer passed to OpenCode as an answer.** The bridge retries in a new chat (history replayed) up to 2 times, then reports a clear error.
- **Accounts without some models (or without a model picker) no longer slow every new chat.** What your Copilot lacks (Auto, GPT, Sonnet, Opus, or the picker itself) is learnt once per run; the next available model in the chain is still found, else Copilot's default model is used.
- Start-up that is still slow after 90 seconds is reported on the console, with details in the log.
- Log lines are English only; the bridge no longer ships the unused modules of the old m365-cli.

## Install

1. Download **`m365-opencode-setup-0.1.2.exe`** below and run it (no admin rights; installs to `%LOCALAPPDATA%\Programs\m365-opencode` and adds it to PATH). It replaces 0.1.1.
2. Open a new terminal in your project folder and run `m365-opencode`.

## Tested

- Windows (GitHub runner): unit tests, OpenCode + bridge end-to-end with a scripted Copilot, launcher, Edge start-up probe.
- Your PC, real Copilot: 11 end-to-end cases pass (fix + tests, 3-turn chat, 4000-line file, Vietnamese file names with CRLF, failing command, new file, GPT model, launcher, class refactor with unittest, English-only output); the expired-session case now stops in 16 s with a clear message.
