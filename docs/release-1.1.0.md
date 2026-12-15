# m365-opencode 1.1.0

[OpenCode](https://github.com/anomalyco/opencode) 2.5.1 with **Microsoft 365 Copilot** (through a hidden Microsoft Edge) as its model.

## What's new
- Everything you see is in English: the installer, Start Menu shortcuts, console messages, errors and the OpenCode model names.
- Fixed: the installer pages showed garbled text.
- Fixed: sign-in messages still named the old tool (m365-cli).
- Fixed: output crashed when redirected to a file or pipe on Windows.

## Install
1. Download **`m365-opencode-setup-1.1.0.exe`** below and run it (no admin rights; installs to `%LOCALAPPDATA%\Programs\m365-opencode` and adds it to PATH).
   Windows SmartScreen may warn because the file is not signed: *More info -> Run anyway*.
2. Open a **new** terminal:
   ```
   m365-opencode login     # first time: sign in to your work account in the Edge window (you type password/MFA)
   cd D:\your-project
   m365-opencode           # starts OpenCode; m365-bridge starts by itself in a minimized window
   ```
3. Pick a model in OpenCode (`/models`): `m365/copilot` (from the config), `m365/opus`, `m365/sonnet`, `m365/gpt`, `m365/auto`.

Requires: Windows 10/11, Microsoft Edge, a Microsoft 365 account with Copilot.

## Limits
- Copilot has no real tool calling: the bridge teaches it a text format; sometimes a reply has to be resent.
- No image or file attachments; web search, Code Mode and subagents are turned off for speed.
- Each turn takes about 5-10 seconds (Copilot's web page) and counts against the account's usage limits.
