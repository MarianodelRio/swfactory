# Current limits

What swfactory has not been verified on yet, and what it cannot do.

- **Verified with Claude Code only.** Codex support (its skills, the approval rule, reviews) is
  implemented but has not been checked on a real machine yet. The Codex approval rule only loads if
  you trust the project in Codex. It has not been tested when Orca launches Codex with its
  permission-bypass flags.
- **Orca can't tell whether an agent inside an open terminal is still running.** Only a closed
  terminal counts as interrupted. A long silence only gives the 10-minute warning.
- **The board's agent and subagent details read internal files** of Orca, Claude Code and Codex,
  which may change between versions. Codex subagents are shown only if Codex records them the way
  swfactory expects; this has not been checked.
- **Orca doesn't report the model an agent used.** swfactory records the model it asked for, if
  any. Model names are resolved with Orca's model catalog, an internal file; when it can't be read,
  Claude and GPT names are completed to their provider's id scheme (not checked further) and any
  other name is passed as you wrote it.
- **macOS and Windows** pass every test in the CI but have not been used with a real Orca yet. On
  Windows swfactory looks for Orca's hook files under `%APPDATA%\orca`, which is an assumption.
  WSL works like Linux.
- **One task per workspace and one lead per task.** `/factory-build` launches several tasks at once,
  but nothing chains them: a task that depends on another starts when you launch it, once the
  other is merged.
- **Local Orca only**, and Orca is the only supported environment.
- **Merging and cleanup against real services**: merging a task's PR right away
  (`integrate: merge`, through `gh pr merge`) and removing a workspace (`orca worktree rm`) are
  covered by tests with stand-ins for `gh` and Orca, but have not been run against GitHub and Orca
  yet.

---

← [Previous: When something goes wrong](troubleshooting.md) · [Back to the guide](../guide.md) ·
[Internals](../internals/index.md) →
