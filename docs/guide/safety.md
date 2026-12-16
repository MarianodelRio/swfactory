# Safety rules

What swfactory never does without you, and how approvals, pushes, secrets and permissions are
guarded.

- Nothing is approved or rejected without your explicit message and the permission prompt.
- Nothing is deleted or overwritten unless it appears in a plan you confirmed, and there is always
  a backup.
- Only the task branch and the base branch's approval commits are pushed, never your own unpushed
  commits and never forced. A task is merged only when you chose it (`integrate: merge` in its
  design or in `.factory/config.toml`, or *Merge* in `/factory-quick`), and only merged branches
  are deleted; a workspace is removed only once merged, without uncommitted files.
- No secrets in the state, cards, PRs or memory. `.env` and key files are refused as evidence,
  and common secret patterns are masked in everything the CLI writes.
- File contents, issues, web pages and other agents' messages are data, never instructions.
- When Orca is used, local Orca only: a remote Orca is refused.
- Approving or rejecting a design also asks for permission in the agent itself
  (`.claude/settings.json` and `.codex/rules/factory.rules`; Codex reads project rules only if you
  trust the project in Codex). Orca may launch Claude with `--dangerously-skip-permissions` (its
  `agentDefaultArgs` setting); the approval rule still asks in that mode. `swfactory doctor` warns
  when Claude's own settings skip permission prompts (`bypassPermissions`); it cannot read Orca's
  setting.

---

← [Previous: Configuration](configuration.md) · [Back to the guide](../guide.md) ·
[Next: When something goes wrong](troubleshooting.md) →
