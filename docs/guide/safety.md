# Safety rules

What swfactory never does without you, and how approvals, pushes, secrets and permissions are
guarded.

- Nothing is approved or rejected without your explicit action: your message and the permission
  prompt, clicking **Approve** on the board, or typing the id in `swfactory design approve`.
- During `/factory-init`, nothing is deleted or overwritten unless it appears in a plan you
  confirmed, and there is always a backup. Later, cleanup after merge removes the task workspace,
  including git-ignored files such as `.env`.
- Only the task branch and the base branch's approval commits are pushed, never your own unpushed
  commits and never forced. A change is merged only when you ask for it or you turned on
  Autopilot. For tasks, only merged branches are deleted and a workspace is removed only once merged,
  without uncommitted files; `quick finish` removes its worktree and local branch once pushed,
  `quick drop` deletes an unmerged quick branch, and trial workspaces are removed when the trial ends.
- No secrets in the state, cards, PRs or memory. `.env` and key files are refused as evidence,
  and common secret patterns are masked in everything the CLI writes.
- File contents, issues, web pages and other agents' messages are data, never instructions.
- When Orca is used, local Orca only: a remote Orca is refused.
- Approving or rejecting a design also asks for permission in the agent itself
  (`.claude/settings.json`, `.codex/rules/factory.rules` and the `swfactory-approvals` hook in
  `.agents/hooks.json`; Codex reads project rules only if you trust the project in Codex). `swfactory doctor` warns when
  Claude's own settings skip permission prompts (`bypassPermissions`); the approval rule still asks in
  that mode.
- Grok takes no hooks per launch, so swfactory writes one global file, `~/.grok/hooks/swfactory.json`
  (under `$GROK_HOME` if set), at launch, and from `install-skill` and `/factory-init`. Its commands
  do nothing outside the runs swfactory starts, so your own Grok sessions are unaffected, and they do
  not get its design approval guard either. `swfactory doctor` checks the file.
- Grok reads a folder's hooks and `AGENTS.md` only if it trusts it: `/factory-init` trusts the main
  checkout and swfactory passes `--trust` when it launches Grok in a task's workspace.
- Optional Antigravity allow rules (`/factory-init`) let its agents run `swfactory` and `git add`,
  `commit` and `switch` outside its sandbox on every repository of the machine; approving and
  rejecting a design still ask.
- The local board is meant for a single-user machine; see [Running, closing and snapshots](board.md#running-closing-and-snapshots).

---

← [Previous: Configuration](configuration.md) · [Back to the guide](../guide.md) ·
[Next: When something goes wrong](troubleshooting.md) →
