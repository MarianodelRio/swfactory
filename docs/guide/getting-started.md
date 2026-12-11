# Getting started

What you need, how to install and upgrade swfactory, and the commands for your first change.

You can talk to the agents in English or Spanish; what they write to the repository is in the
language set by [`language.artifacts`](configuration.md) (English by default).

## Requirements

- Linux, macOS or Windows, with Git.
- Orca **1.4.229** or later, running locally (remote hosts are refused), with its `orca` CLI on
  your `PATH`.
- [Claude Code](https://claude.com/claude-code) and/or Codex, available as agents in Orca.
- [uv](https://docs.astral.sh/uv/) (it provides Python 3.11+), with `~/.local/bin` on your `PATH`
  (`uv tool update-shell` adds it).
- Optional: [`gh`](https://cli.github.com/), authenticated, to open pull requests. Without it
  swfactory pushes the task branch and leaves the PR to you.

If `orca` or `gh` is not on your `PATH`, point `SWFACTORY_ORCA` or `SWFACTORY_GH` at the program
(see [Configuration](configuration.md#environment-variables-and-commands)).

## Installing

Once per machine:

```bash
uv tool install swfactory   # the `swfactory` command, in ~/.local/bin
swfactory install-skill     # copies /factory-init and factory-swarm to ~/.claude/skills/ and ~/.agents/skills/
```

It is a regular Python package, so `pipx install swfactory` or `pip install swfactory` (inside a
virtual environment) work too. The skills call `swfactory`, so it has to be installed, not only run
once. To try it without installing: `uvx swfactory --version`.

If something does not work, `swfactory report` prints a redacted block to paste into a bug report
(see [When something goes wrong](troubleshooting.md#reporting-a-bug)).

Then, in each repository, run `/factory-init` (see [Preparing a repository](init.md)).

## Upgrading

Once per machine:

```bash
uv tool upgrade swfactory      # or: pipx upgrade swfactory
swfactory install-skill        # updates /factory-init and factory-swarm in ~/.claude/skills and ~/.agents/skills
swfactory --version
```

Then, in each repository, run `/factory-init` and commit what it writes. It updates the skills, the
roles, the permission rules and the `## Software Factory` section of `AGENTS.md`; files (and that
section) you customized are shown as a diff and never overwritten without asking. `swfactory doctor`
warns about docs that still name an old skill or command (`/factory-implement`), and
`/factory-init` fixes them. If the agent session does not show the new skills, restart it.

**From 1.x to 2.0:**

- `/factory-implement` is now `/factory-build`. `/factory-init` removes the old skill; until you
  run it, leads keep being launched with the old name, so tasks keep working.
- `done` now means merged. Tasks finished with 1.x are checked once: merged ones stay `done`, the
  others go to `to_merge` until their PR is merged (or you say "12.1 is already merged"; Spanish
  works too: "12.1 ya está mergeada").
- New ids are `CHG-12` and `CHG-12.1`; existing `CHG-0012` and `CHG-0012-01` keep working and
  numbering goes on after them.
- `/factory-init` renames `docs/decisions/README.md` to `index.md`, offers to migrate leftovers of
  other workflows and creates a root `README.md` if there is none.

## Your first change

In an agent terminal at the root of your repository:

1. **Prepare the repository** with `/factory-init`: answer its questions, review the plan, confirm
   it once and commit
   what it writes on the base branch ([Preparing a repository](init.md)).
2. **Design a change** in your own words:

   ```
   /factory-design add weekly recurrence to bookings
   ```

   The agent researches the code, shows a short outline and waits for your OK, then writes
   `design.md` ([Designing a change](design.md)).
3. **Approve it** with an explicit message that names the change: `approve CHG-1` (Spanish works
   too: `apruebo CHG-1`), plus the permission prompt.
4. **Build a task** from your main session:

   ```
   /factory-build CHG-1.1 with claude, review claude
   ```

   Orca creates the task's workspace and branch and launches the lead agent there
   ([Building a task](build.md)).
5. **Follow it** with `/factory-status` or `/factory-board` ([Following the work](status.md),
   [The board](board.md)).
6. **Review and merge the PR** once the task is `to_merge`; swfactory notices the merge and the
   task becomes `done`.

The [life of a change](concepts.md#the-life-of-a-change) shows the whole flow in one diagram.

---

[Back to the guide](../guide.md) · [Next: Concepts](concepts.md) →
