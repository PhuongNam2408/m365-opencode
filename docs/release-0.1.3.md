# m365-opencode 0.1.3

The command is now simply **`m365`**.

## What's new

- **`m365` replaces `m365-opencode`**: `m365 login` once, then `m365` in your project folder. The old name still works in this version.
- **`m365 bridge`** replaces `m365-opencode serve`. `m365 serve` is now OpenCode's own command; before, it was hidden by ours. `m365 --help` shows both helps.
- m365-opencode is self-contained: nothing refers to the older m365-cli tool any more, and the "About" link in Windows' installed apps opens this project.
- Large files are read in consecutive pieces, so Copilot no longer believes it has seen a whole file when the middle was cut.
- A reply that only describes a change, or claims one that never ran, is sent back to Copilot to be done.
- When Copilot shows no sign of an answer for 90 seconds, the browser is restarted and the conversation replayed, instead of waiting 5 minutes.
- When Copilot stops in the middle of a file and asks you to paste the rest, it is told to read on by itself.
- A model whose quota is used up is skipped until midnight.
- When Copilot says it gets too many requests, the bridge waits and sends the message again (after 30, 60 and 120 seconds) instead of showing that notice as the answer.
- `m365 login`, or a second bridge, never closes an Edge that is still answering; only one left behind by a bridge that was killed.

## Install

1. Close every m365-opencode and m365-bridge window.
2. Download **`m365-opencode-setup-0.1.3.exe`** below and run it (no admin rights). It replaces 0.1.2; your sign-in and settings are kept.
3. Open a new terminal in your project folder and run `m365`.

If PnP's *CLI for Microsoft 365* is installed on the PC, it has a command named `m365` too: use `m365-opencode` there.
