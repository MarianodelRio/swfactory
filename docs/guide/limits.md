# Current limits

What swfactory cannot do, and the assumptions it works under.

- **Codex approval rule.** It only loads if you trust the project in Codex.
- **Orca can't tell whether an agent inside an open terminal is still running.** Only a closed
  terminal counts as interrupted. A long silence only gives the 10-minute warning.
- **The board's agent and subagent details read internal files** of Orca, Claude Code and Codex,
  which may change between versions. Codex subagents are shown only if Codex records them the way
  swfactory expects.
- **Orca doesn't report the model an agent used.** swfactory records the model it asked for, if
  any. Model names are resolved with Orca's model catalog, an internal file; when it can't be read,
  Claude and GPT names are completed to their provider's id scheme and any other
  name is passed as you wrote it.
- **Platforms.** On Windows swfactory looks for Orca's hook files under `%APPDATA%\orca`. WSL works
  like Linux.
- **One task per workspace and one lead per task.** `/factory-build` launches several tasks at once,
  but nothing chains them: a task that depends on another starts when you launch it, once the
  other is merged.
- **Local Orca only**, and Orca is the only supported environment.

---

← [Previous: When something goes wrong](troubleshooting.md) · [Back to the guide](../guide.md) ·
[Internals](../internals/index.md) →
