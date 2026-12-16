# Current limits

What swfactory cannot do, and the assumptions it works under.

- **Codex approval rule.** It only loads if you trust the project in Codex.
- **The board's subagent details read internal files** of Claude Code and Codex, which may change
  between versions. Codex subagents are shown only if Codex records them the way swfactory expects.
  Agent states come from hooks swfactory gives each agent it starts (Claude `--settings`, Codex
  `-c hooks.*` with `--dangerously-bypass-hook-trust`); an agent you start yourself has none. Codex
  replaces your own hooks for the same event in those launches. It has no notification event: it shows *waiting for you* only for permission requests.
- **Models.** swfactory records the model it asked for, if any. When agents open in Orca, model names
  are resolved with Orca's model catalog, an internal file; without it, Claude and GPT names are
  completed to their provider's id scheme and any other name is passed as you wrote it.
- **One task per workspace and one lead per task.** `/factory-build` launches several tasks at once,
  but nothing chains them: a task that depends on another starts when you launch it, once the
  other is merged.
- **Local Orca only.** When Orca is used, remote Orca hosts are refused.

## Platforms

- Tested for real on Ubuntu with Claude Code. Windows, macOS and Codex are covered by automatic
  tests only.
- Hooks run through PowerShell for Claude and `cmd.exe` for Codex on Windows. WSL works like Linux.

---

← [Previous: When something goes wrong](troubleshooting.md) · [Back to the guide](../guide.md) ·
[Internals](../internals/index.md) →
