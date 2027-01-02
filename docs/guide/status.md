# Following and steering the work: `/factory-status`

How to see how the work is going, stay in sync, leave notes and pauses, handle blocked and
interrupted tasks, check the memory, and use the help, improve, swarm and deploy skills. The live
board has [its own page](board.md).

Ask in your own words: `/factory-status`, "how is everything going?", "how is CHG-1.1 going?",
"what is blocked?" (Spanish works too: "¿cómo va todo?").

You get:

- **A summary**: changes awaiting approval and tasks by state.
- **Each task**: state and reason, agents, workspace and branch, last checkpoint and its age,
  criteria verified, reviews, PR and **next step**.
- **Each card**: its state word (*Working*, *Reviewing*, *Ready to merge*, *Stopped*…), the cause when
  there is one, the button the board would offer and whether it gives a notice, the same as on the
  [board](board.md). Agents still open for finished tasks are listed at the end.

## Command output: compact by default, `--full` for everything

The agents read what the CLI prints, so every command prints what is needed to decide the next
step. `--full` (next to `--json`, on every command) returns everything.

| Command | Compact output |
|---|---|
| `task show` | id, title, state, reason, branch, workspace path, next step, `why`, criteria verified and pending, `review_status`, checks (`pass`, `fail`, `not_run`, `stale`), PR, last checkpoint, `unpublished`, `ci_fix`, and for a claimed, unfinished task its models, `sensitive`, `behind` (base commits the branch lacks), `freshness`, `verify_lock`, an open rework, the usage limit that blocks it |
| `status` | summary counts; each task's id, state, next step, `why` (for unfinished tasks), `verify_lock`, `unpublished`, `merge_requested`, `code_scanning` (when there are new alerts) and, for unfinished tasks, `card` (`state`, `cause`, `button`, `notify`); `changes` (`why` and `card` per change); `lingering_agents`; `pilot` (with `merge_requests`) in Autopilot, while a merge is requested, or with an error |
| `pilot status` | mode, pause state, pending `merge_requests`, `max_running`, `quota_threshold`, engine liveness, `next`, `held`, and last 20 `recent` decisions (`--full` returns all `recent` entries) |
| `task list` | id, title and state |
| `doctor` | problems, warnings, whether the Factory is installed and the check commands |
| `init --plan` | the plan without diffs (same plan id) |
| `design show`, `design register` | change, digest, state, tasks (id, title, state), problems and `command_warnings` (`task`, `ac`, `code`, `command`, `message`, `file`, `expected`); as text, `design show` lists only their messages |
| `check` | each check's status and seconds; for a failure, its last 20 lines and its log |

In any command, a list of several records is shown as `{count, latest}` (unless the list is the
answer) and a text over 2,000 characters as its first line and its length. An error has its code,
message, `next` (the command or action that fixes it) and at most five details.

`task show` and `task list` only read swfactory's files: they look for nothing new (merges,
deploys, usage limits, CI), and `task show --full` does. The one exception is a claimed,
unfinished task, for which `task show` asks git, read-only, whether
its reviews and checks still cover the code. `status` looks for merges, deploys and usage limits at
most once a minute (`status --full`: every time); `swfactory sync` fetches and records merges and
deploys now. `task review --full` prints everything (the reviewer's prompt and the reserved run; `task review-complete --full`, the submitted report and the diagnosis); `task review --whole` reviews the whole task
diff instead of only the change since the last review.

## Staying in sync with the remote

You merge on GitHub; swfactory notices. `/factory-status` fetches `origin` (at most once a
minute), and claiming a task or approving a design always fetches first. When your main checkout
is on the base branch, it is fast-forwarded to `origin/<base>`, so a `git status` there reflects
the merges. Approval commits that are still local are rebased onto the remote base and pushed.

Ask for it any time with "sync" (or "sincroniza"; `swfactory sync`). It never merges, never forces
and never touches uncommitted work. If your base branch has your own unpushed commits and the
remote moved too, it only warns: pull it yourself.

## Notes and pauses

- **"leave a note on CHG-1.1: …"** ("deja una nota en CHG-1.1: …"): the agent reads it at its next
  checkpoint, or before its first review or finishing.
- **"pause CHG-1.1"** ("pausa CHG-1.1"): when the agent reads it, the task becomes `blocked`
  (`paused`) and the agent stops. To continue, ask to unblock it.
- The most direct way is still to open the workspace and talk to the agent.
- If a note changes requirements or architecture, the design has to be adjusted and approved again.
- **Changes to a finished task** ("CHG-1.1: change X") go through `/factory-build`, which runs
  `swfactory task rework <task> --feedback "…"` and launches the agent for the new attempt; for a
  failed GitHub Actions CI run, `swfactory task rework <task> --ci` starts one automatic fix attempt
  when `[git] ci_fix = "once"`.
- **Copilot and Autopilot** (`swfactory pilot mode`, `pilot pause`, `pilot continue`, `pilot status`,
  `task merge`): see [Copilot and Autopilot](pilot.md).

## Answering an agent that asks

A lead or a designer whose card says **Stopped** with a question (or that is idle) can be answered without going to its terminal:

```bash
printf '%s' "use the second option" | swfactory agent reply <run> --stdin
```

The text is read from stdin, never from an argument. The agent stops and resumes the same conversation, in the
same terminal, with your text as its next message (told as *your* answer, not an approval); the run's
`restarts` goes up by one. The run id comes from `swfactory agent status`. Add `--kind changes` to
ask for changes instead of answering, and `--expect-event-at <last_event_at>` (from the run's record) to
refuse if the agent moved on since you read its question.

It is refused, and nothing is stopped, when: the agent is working or starting (`agent_busy`; leave a note
instead), it waits for a permission, a usage limit or an error (`needs_terminal`: use its terminal, or
`swfactory task resume`), the run is a reviewer (`role_not_replyable`), the agent moved on (`reply_stale`), its session is
unknown (`session_unknown`), the text is empty, over 4000 characters or has control characters
(`usage_error`), the agent's program is a Windows `.cmd` that cannot take the text (`reply_unsafe`), or the
agent started before this existed (`reply_unsupported`). If its terminal was closed but its session is known,
a new run resumes it in the same kind of terminal (a `manual` one gives the command to run).

If you are typing in the agent's terminal at that moment, what you typed is lost: finish there instead. The
text reaches the agent as an argument of its program, like every prompt, so it is visible to `ps` while the
agent starts; the run keeps only a masked excerpt of 120 characters (`replies`), never the text.

## Blocked tasks

A task is blocked for a reason: `paused`, `design_changed`, `design_change_requested`,
`review_not_converging`, [`usage_limit`](#usage-limits), or a reason the lead gave with an optional
suggestion (`--suggest continue|set_aside|change_design`). When a lead stops, it proposes the three
choices in its terminal and waits for your decision: continue, set it aside as an idea, or request a
design change (`swfactory task redesign`). A `design_changed` or `design_change_requested` task
returns by itself when you approve the design again, and swfactory tells its lead to continue.

**Changing the agent of a blocked task.** If the lead can't go on (it ran out of quota, it got
stuck) and you want another agent or provider to take over, say "relaunch CHG-1.1 with claude"
(Spanish: "relanza CHG-1.1 con claude"). swfactory shows what the task left, and if the previous
terminal is still open it asks you to confirm that session is abandoned
(`swfactory task recover <task> --confirm --replace`). The task goes back to `in_progress` with a
new attempt and the new agent continues from the last checkpoint. Don't just open a new agent in
the workspace by hand: while the task is blocked its commands are refused (the message says how to
unblock it).

## Usage limits

On a subscription plan, agents stop when the usage limit is reached, with their terminals still
open. swfactory reads the end of their Claude Code or Codex transcripts (for Antigravity and Grok, the limit text kept in
the run record), and whoever looks first
(the board, `/factory-status`, `swfactory task show --full`, a lead waiting for a review) marks the task
**blocked** (`usage_limit`) with the provider and when it resets. If you type in the agent's
terminal and it works again, the task unblocks by itself. Nothing ever resumes on its own, except in Autopilot.

There are two ways to resume, from chat or the CLI:

- **In the same session**, after the reset (or once usage is below 100 %):
  `swfactory task resume <task>`. The task unblocks and the stopped lead and reviewers are told to
  continue. If the lead's terminal is gone, the task stays blocked: use the second way.
- **With a fresh lead on another account**: switch to that account (for example in Orca; swfactory
  can't switch accounts, and a running session keeps its old account), then
  `swfactory task resume <task> --relaunch`. It closes the task's agent terminals, cancels its
  unfinished reviews, opens a new attempt and launches the lead with the same providers (models from
  the config); it continues from the task's state. If a terminal can't be closed, nothing is launched.

While a provider's active account is at 100 %, `task review` does not launch a reviewer of that
provider (`agent_limited`); a reviewer of another provider is launched as usual.

## Interrupted tasks and recovery

If the lead agent exits or its terminal is closed before the task is done (while in progress or in
review), `/factory-status` marks the task **interrupted**. An agent whose terminal never started it is
shown as **unknown**, never as dead.

`swfactory task resume <task>` continues the lead's own conversation, in the same attempt and workspace.
A task that was under review stays under review, so its reviewer's work counts. If the lead left no session, or you
want a fresh agent instead, use `swfactory task recover <task>`:

**"recover CHG-1.1"** ("recupera CHG-1.1") shows what the previous attempt left: `git status`,
commits, the last checkpoint, the criteria still missing and the reviews already recorded. Then:

- if the previous session is still alive, it only suggests continuing there;
- otherwise it **asks you** before launching a new agent in the same workspace, which continues
  from the last checkpoint. Uncommitted files are kept, and so are the reviews already recorded.

## Memory maintenance

"how is the memory?" ("¿cómo está la memoria?") runs a mechanical check of the memory. It looks
for broken links, documents that cite superseded decisions, duplicated ADR numbers and an
`AGENTS.md` that is too long. The agent adds its own reading (contradictions, outdated docs) and
proposes changes as a diff for you to commit.

## Help: `/factory-help`

"how does the factory work?", "what does to_merge mean?", "/factory-help reviews" (Spanish works too:
"¿cómo funciona la factory?", "¿qué significa to_merge?"): it explains the skills, the flow, the
states, what to say and the configuration, and tells you the next step in this repository with the
exact phrase to use.

## Improving swfactory itself: `/factory-improve`

For a period or a set of tasks you name ("/factory-improve", "how to improve the factory", or in
Spanish "cómo mejorar la factory"), it investigates the whole adoption: a swarm of subagents on the
`worker` model (see `/factory-swarm`), one per area (main-checkout sessions, task sessions by role,
errors and verifies, installed skills against the repository's rules, git history and CI, `.factory`
state), with no cap on transcripts, ending in one merged list of swfactory issues and repository
fixes, each with its evidence. It never edits this project's code, skills, docs or task state; a
proposal becomes a `design_<slug>.md` only after you confirm it.

It scopes with `swfactory improve extract --since DATE|COMMIT [--until …]` (every task that started in
the window; naive timestamps are UTC unless an offset is given, and `--json` echoes the resolved UTC
`window`), `--tasks CHG-N.M,…` (then the `repo` block covers from the tasks' first to their last
event), or `--all` (every recorded task and its full event span). You can also launch `/factory-improve`
directly from the board's **Analyze** button inside ⚙ Config. Besides each task's lifecycle,
extract gives the `repo` block (the Claude, Codex, Antigravity and Grok sessions of the main checkout: first
prompt, skills used, Factory files edited), the Claude, Codex, Antigravity and
Grok sessions of each task with their `role` and `attribution` (`registered`, `run_record`,
`time_window` or `unknown`), `continues` for a resumed session, `swfactory_errors` (error codes
seen, per command; a command line that calls several swfactory commands does not say which failed,
so its codes are under `swfactory_errors_ambiguous`), `verifies` (what each ran, the ids it reused
from an earlier one, and its result) and durations. The answer is compact (no file paths); `--full` adds them.
`swfactory improve audit --installed` checks the skills installed in the repository: `drifted`,
`customized`, `missing` and `unknown` files, size and duplicate checks, and the `rules` lines
(must/never/always) of the skills, `AGENTS.md` and `docs/conventions.md`.

`swfactory improve extract`'s evidence is deliberately conservative about what it claims to know:
a Claude session/subagent file without a `cost-state` entry never gets silently folded into another
file's dollar total — its token usage is reported separately under `tokens.usage_only_tokens`
(with `tokens.files_with_cost_state` / `tokens.files_usage_only` counts), and a coverage gap names
it. A Codex tool call whose arguments don't match a recognized shape (a `command` field, or the
`tools.exec_command({cmd: ...})` script-call form some `codex-cli` versions emit) is never assumed
to have succeeded: it's counted under `unsupported_calls` by tool name, with a coverage gap, and
left out of `repeated_failing_commands` rather than counted as zero failures.

For session attribution and how the numbers are measured, see
[Measurement internals](../internals/measurement.md).

## Fanning out research or review: `/factory-swarm`

For a question that splits into two or more genuinely independent sub-questions ("research these
in parallel", "compare these options in parallel", "review this from several angles"; Spanish works
too: "investiga esto en paralelo", "compara estas opciones en paralelo"), decides whether launching
several parallel subagents is actually worth their multiplied cost, gives each one a self-contained
brief, and synthesizes their reports into one answer that keeps disagreements visible — never for
splitting implementation work across workspaces, which stays `/factory-build`'s job.
`/factory-init`, `/factory-design`, `/factory-improve` and a build's review step call on it when their
own research or review has independent angles. Its subagents use the `worker` model of
[`[models.<provider>]`](configuration.md#models-per-provider), or a lighter one than the one that
directs them, when the client lets it choose, and are read-only; a calling skill (today
`/factory-init`) may let one run commands, only in a throwaway workspace.

## Getting ready to deploy: `/factory-deploy`

"is CHG-14 ready to deploy?", "deploy to staging", "prepare the deploy" (Spanish works too:
"¿está listo para desplegar CHG-14?", "prepara el deploy"): for one of the environments your
repository declares in `.factory/config.toml` (see [Configuration](configuration.md)), it checks,
read-only, that the target commit is merged into the base branch, that CI is green for that exact
commit, that the change's tasks are `done`, and what ships since the last recorded deploy. It never
deploys anything itself: triggering is not approving. If the environment declares a
`deploy_command`, it gives you that command to run yourself (or asks you to tag a release first
when `{tag}` has no version tag yet) and starts nothing. Otherwise it starts your deploy workflow only when
GitHub itself guarantees a human must approve the run (the environment has required reviewers and
self-review is prevented), and then the run just waits on GitHub for that reviewer. Otherwise it
gives you the exact `gh workflow run` command or the Actions page to use yourself. It never
approves a pending review, never bypasses a protection rule, never uses the environment's secrets
and never runs anything against production. Without declared environments it says so instead of
guessing.

## Deterministic `why` explanations

`swfactory status --json` and `swfactory task show --json` include a `why` object for each task
(`status` also includes `changes[]` for open changes) answering why it is moving or not, what
happens next, and who acts next (`who`: `person`, `agent`, `factory`, `ci`, or `nobody`).
Compact `--json` omits `msg`, `next_msg`, null fields, and `why` for `done` tasks; plain
`why` sets `partial: true` when CI was not checked (`status` asks GitHub at most once a minute).

The `why.code` list is part of the public interface under semver: adding a code is a minor change,
and renaming or removing one is a major change. Consumers must accept unknown `code` values.

| Code | Who | Meaning |
|---|---|---|
| `start_failed` | `person` | Starting the task failed before the agent ran |
| `pilot_held` | `person` | The pilot tried an action 3 times and held the task |
| `starting` | `factory` | Workspace and lead agent are starting |
| `merged_cleanup` | `person` | Merged; its workspace still exists |
| `done` | `nobody` | Merged and nothing left to do |
| `design_not_approved` | `person` | The change's design is not approved yet |
| `waiting_dependency` | *(dep's who)* | Waiting for an upstream task to finish or merge |
| `not_queued` | `person` | Ready, not in To do |
| `ready_to_start` | `person` | Approved, in To do, ready to start |
| `workspace_missing` | `person` | The task's workspace folder no longer exists |
| `usage_limit` | `nobody` / `person` | Stopped at a provider usage limit (`nobody` before reset, `person` after) |
| `design_changed` | `person` | The approved design changed; re-approval needed |
| `design_change_requested` | `agent` / `person` | Waiting for a requested design change |
| `paused` | `person` | Paused by the person |
| `review_stuck` | `person` | Reviews did not converge within the configured limit |
| `blocked` | `person` | Blocked for another reason |
| `setup_failed` | `person` | The workspace setup hook failed |
| `account_error` | `person` | The provider account cannot be used |
| `agent_asks` | `person` | An agent is asking a question |
| `agent_permission` | `person` | An agent is waiting for permission |
| `agent_unstarted` | `person` | A manual agent run has not been started yet |
| `agent_error` | `person` | An agent failed with an error |
| `pr_closed` | `person` | Pull request was closed without merging |
| `agent_closed` | `person` | Lead agent stopped before finishing |
| `category_approval` | `person` | Waiting for approval of a sensitive category |
| `approval_expired` | `person` | A sensitive-category approval expired |
| `checks_queued` | `factory` | Local checks are waiting in the verify queue |
| `checks_running` | `factory` | Local checks are running |
| `pause_requested` | `agent` | A pause note was sent; the agent stops at its next checkpoint |
| `review_running` | `agent` | A review round is running |
| `reviewer_ended` | `agent` / `person` | The reviewer ended without a result |
| `fixing_findings` | `agent` | Lead agent is fixing review findings |
| `findings_unattended` | `person` | Review found problems and no agent is working |
| `agent_idle` | `person` | Lead agent stopped its turn without finishing |
| `checks_failed` | `agent` / `person` | Local checks failed |
| `changes_requested` | `agent` | Lead agent is working on requested rework |
| `agent_starting` | `factory` | Lead agent is starting |
| `working_quiet` | `agent` | Lead agent is working with no checkpoint for over 10 minutes |
| `working` | `agent` | Lead agent is working |
| `agent_unknown` | `person` | Cannot tell whether the lead agent is running |
| `incoming_review_running` | `agent` | Reviewing code that came in from the base branch |
| `incoming_findings` | `person` | Review of incoming code found problems |
| `incoming_review_needed` | `person` | New code came in that has not been reviewed (a failed or running CI is shown first) |
| `merging` | `factory` | Pull request is being merged now |
| `ci_failed` | `person` | Pull request CI checks failed |
| `ci_running` | `ci` | Pull request CI checks are still running |
| `ci_unreadable` | `person` | `gh` could not read the pull request's CI; the card gives the reason |
| `scanning_blocked` | `person` | New code scanning alerts block the merge |
| `scanning_pending` | `ci` | Code scanning has not finished yet |
| `merge_failed` | `person` | Merging the pull request failed; the card gives the reason |
| `not_published` | `person` | Finished locally, not published yet |
| `pushed_no_pr` | `person` | Branch pushed without a pull request |
| `merge_unchecked` | `person` | Cannot check GitHub for the merge |
| `ready_to_merge` | `person` | Pull request is ready to review and merge |
| `finished` | `person` | Finished and ready to publish or merge |
| `unknown` | `nobody` | Fallback when no rule matched |

Change codes in `status --json` (`changes[]`): `change_rejected`, `change_done`, `designer_asks`,
`designer_permission`, `designer_unstarted`, `designer_error`, `designer_limit`,
`design_changed`, `critique_running`, `awaiting_approval`, `designer_idle`, `designing`,
`designer_closed`, `tasks_need_you`, `tasks_moving`, `tasks_waiting`, and `unknown`.

---

← [Previous: Building a task](build.md) · [Back to the guide](../guide.md) ·
[Next: The board](board.md) →
