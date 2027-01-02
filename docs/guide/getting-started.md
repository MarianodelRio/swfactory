# Getting started

What you need, how to install and upgrade swfactory, and the commands for your first change.

You can talk to the agents in English or Spanish; what they write to the repository is in the
language set by [`language.artifacts`](configuration.md) (English by default).

## Try it: a first small change

You need Git, [uv](https://docs.astral.sh/uv/) and one agent:
[Claude Code](https://claude.com/claude-code), [Codex](https://developers.openai.com/codex),
[Antigravity](https://antigravity.google/) or [Grok Build](https://docs.grok.com/build/overview).
Everything else can wait ([Requirements](#requirements)).

1. **Install** (once per machine):

   ```bash
   uv tool install swfactory
   swfactory install-skill
   ```

   If `swfactory` is not found, run `uv tool update-shell` and open a new terminal.
2. **Open a repository** in your agent: a clone of a small project of your own, or of a test
   repository, with some code and a test or lint command. Use one you can push to, and not a fork of
   someone else's project: the change ends in a push and a pull request.
3. **Prepare it** with `/factory-init`. This is the long step: it studies the repository and asks
   about every decision, which usually takes 10–15 minutes. The recommended answers are
   fine for a first try. Confirm its plan, then ask the agent to commit and push what it wrote to
   your base branch, or through a pull request you merge, if that branch requires one
   ([Preparing a repository](init.md)).
4. **Make a small change:**

   ```
   /factory-quick fix a typo in the README
   ```

   The agent works in a separate worktree, runs your checks, commits, pushes and opens a pull
   request for you to merge ([Quick changes](build.md#quick-changes-factory-quick)). Without
   [`gh`](https://cli.github.com/), it pushes the branch and you open the pull request.

If your agent does not show `/factory-init` or `/factory-quick`, restart its session. If something
fails, see [When something goes wrong](troubleshooting.md).

## Your first change

For anything bigger than a quick change: design it, approve it, build it. In an agent terminal at the
root of your repository:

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

   swfactory creates the task's workspace and branch and launches the lead agent there
   ([Building a task](build.md)).
5. **Follow it** with `/factory-status` or `/factory-board` ([Following the work](status.md),
   [The board](board.md)).
6. **Review and merge the PR** once the task is `to_merge` (**Merge** on the board,
   `swfactory task merge <task>`, or on GitHub; [Autopilot](pilot.md) merges it on its own when CI
   and reviews pass); swfactory notices the merge and the task becomes `done`.

The [life of a change](concepts.md#the-life-of-a-change) shows the whole flow in one diagram.

## Skills

| Skill | What it does |
|---|---|
| `/factory-init` | Prepare or update a repository |
| `/factory-design` | Design a change, with acceptance criteria and tasks, for your approval |
| `/factory-build` | Build approved tasks, each in its own workspace |
| `/factory-quick` | A small change, without a design |
| `/factory-status` | How everything is going: notes, pauses, recovery, sync, cleanup |
| `/factory-board` | The live board: Planning and Development tabs |
| `/factory-deploy` | Check readiness and queue a review-gated deploy |
| `/factory-swarm` | Fan research or a review out to parallel subagents |
| `/factory-improve` | Evidence-based improvements to swfactory itself, from past sessions |
| `/factory-help` | How it all works and what to do next |

## Requirements

- Linux, macOS or Windows, with Git 2.31+ (see [platform support](limits.md#platforms)).
- Python 3.11+ (or [uv](https://docs.astral.sh/uv/), which provides it, with `~/.local/bin` on your
  `PATH`; `uv tool update-shell` adds it).
- [Claude Code](https://claude.com/claude-code) and/or [Codex](https://developers.openai.com/codex) and/or [Antigravity](https://antigravity.google/) (`agy`) and/or
  [Grok Build](https://docs.grok.com/build/overview) (`grok`).
- Optional: [`gh`](https://cli.github.com/), authenticated, to open pull requests. Without it
  swfactory pushes the task branch and leaves the PR to you.
- Optional: [Orca](https://github.com/stablyai/orca) **1.4.244** or later, running locally (remote
  hosts are refused), with its `orca` CLI on your `PATH`, for sidebar task cards, in-window
  terminals and board tab, account switching, header usage, and model catalog lookup.

If `gh` or `orca` is not on your `PATH`, point `SWFACTORY_GH` or `SWFACTORY_ORCA` at the program
(see [Configuration](configuration.md#environment-variables-and-commands)). On Windows, Orca's
installer does not add `orca` to it: it is usually in `%LOCALAPPDATA%\Programs\orca\resources\bin`.

## Installing

Once per machine:

```bash
uv tool install swfactory   # the `swfactory` command, in ~/.local/bin
swfactory install-skill     # copies /factory-init and factory-swarm to ~/.claude/skills/ and ~/.agents/skills/
```

`install-skill` also writes Grok's [hook file](safety.md), `~/.grok/hooks/swfactory.json`. Grok reads the
skills in `~/.agents/skills`.

It is a regular Python package, so `pipx install swfactory` or `pip install swfactory` (inside a
virtual environment) work too. The skills call `swfactory`, so it has to be installed, not only run
once. To try it without installing: `uvx swfactory --version`.

If something does not work, `swfactory report` prints a redacted block to paste into a bug report
(see [When something goes wrong](troubleshooting.md#reporting-a-bug)).

Then, in each repository, run `/factory-init` (see [Preparing a repository](init.md)).

### Install with your agent

Paste this into your agent, at the root of your repository:

```text
Install swfactory (https://github.com/MarianodelRio/swfactory) for this repository:
1. Run `uv tool install swfactory && swfactory install-skill` (if uv is missing, tell me how to
   install it and stop; if `swfactory` is not found afterwards, run `uv tool update-shell`).
2. Run `swfactory doctor` and explain what it reports, including how to fix any problem.
3. If doctor reports no problems (warnings are fine), run /factory-init and show me its plan; if
   the skill is not available yet, tell me to restart this session. Do not apply the plan until
   I confirm.
Never approve a design or merge anything on my behalf.
```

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

**From 3.5 to 4.0** (Orca is now optional, and swfactory starts and follows the agents itself):

1. Upgrade the command and the machine's skills, as above, and run `/factory-init` in each repository,
   with no task in progress if you can. Tasks in flight keep working in their old workspace; until
   one is launched again, the board cannot say whether its agent is alive.
2. If you use Orca, update it to 1.4.244 or later. Agents open in Orca when it is running, else in
   your system's terminal; `[terminal] open` fixes one.
3. New workspaces are in `<repo>-worktrees/` next to the repository (`[workspace] root` changes it),
   and their branches no longer have the `user/` prefix.
4. Scripts that read `--json`: `task launch` and `task review` give `run` / `agent_run` instead of
   `operation_id`, and so does `idea design` (`run`); `terminal` can be null, and `task claim` gives the
   workspace as its path. The board's rows have `lead_run` instead of `lead_terminal`, and
   `sources.orca`, `sources.hooks` and `orca_error` are gone. See the [changelog](../../CHANGELOG.md).

**From 3.4 to 3.5** (it has breaking changes: reviews, models and the CLI's output):

1. Upgrade the command and the machine's skills (`uv tool upgrade swfactory`, then
   `swfactory install-skill`), as above.
2. Run `/factory-init` in each repository. It updates the skills and role prompts (the old ones
   do not know `--full` or `task wait`), moves `review.quality` / `review.conformance` to
   `[review] mode` and `agents.*_model` / `*_effort` to `[models.<provider>]`, adds the keys your
   file lacks, and proposes quieter agent settings. `swfactory doctor` warns about what is left.
3. `[language] artifacts` must be a non-empty language code or name: agents now write in it
   (it was always English before).
4. A `[checks]` command that starts with `cd`, or has an unquoted shell operator as a word of its own,
   is no longer run. Use `cwd = "…"` or a script, then run `swfactory check`.
5. Tasks in flight: the 3.x `quality` and `conformance` reviews stay as history and do not count, so
   each needs one new `task review`, and its checks must be proven first (`task verify`).
6. Scripts: `task review-wait` is now `task wait`; `--type`, `--model`, `--effort`,
   `--reviewer-model`, `--reviewer-effort`, `task verify --failed` and `--plan`, `task submit`,
   `task proof-plan` and `task review --record` are gone. Output is compact by default: add `--full`
   where you parse more than that, and re-check parsers of `task verify --json`.
7. Reviews and publish refuse more. Each refusal says what to do; the codes and the way out:
   - `review_empty_diff`: the branch changes nothing against the base. Commit the work, or
     `task review --allow-empty-diff`.
   - `verify_needed`: the checks are not proven for the current code. Run `task verify`, then review
     (a review on an in-progress task also moves it to `in_review` and hands over the person's notes).
   - `manual_evidence_stale`: a `manual` criterion has no evidence or the code changed after it.
     Renew it with `task verify --manual AC-NN --refresh --reason "…"`, or take it again.
   - `agent_limited`: the reviewer's provider is at its usage limit. Wait for the reset, or review
     with another `--agent`.
   - `task publish` never merges a PR whose CI failed, is running or cannot be read: the task stays
     `to_merge`; fix it, or `--wait-ci <minutes>`.
   - `task show` and `task list` no longer look for merges, CI or limits: use `swfactory sync`,
     `status` or `task show --full`.
   - `task review --full` only prints more; `--whole` reviews the whole task diff.
   - `task verify` reuses what is already proven; `--force` runs everything again.
   - Review reports: each finding has a `kind` (no `type` or `deviations`), and runs name the
     approved design in `design_snapshot` instead of storing it.
8. Nothing in `.factory/` is migrated: the schema is unchanged and old records still load.

---

[Back to the guide](../guide.md) · [Next: Concepts](concepts.md) →
