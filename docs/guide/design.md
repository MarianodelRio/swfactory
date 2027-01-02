# Designing a change: `/factory-design`

How a change is researched, designed, approved or rejected, and changed after approval.

Describe what you want, in your own words:

```
/factory-design add weekly recurrence to bookings
```

**What the agent does:**

1. Reads the project context (`AGENTS.md`, `docs/`) and **researches the real code**: files to
   touch, patterns to follow, existing tests.
2. Asks only what changes the design. When the request is open, it researches the options and
   proposes them.
3. **Shows a short outline and waits.** The outline covers goal and scope, the approach and the
   alternatives it considered, the acceptance criteria, the tasks and the risks. Nothing is
   written until you say OK, and you can correct or redirect it. **Your OK only allows writing:
   it is not an approval.**
4. Reserves the next id (`CHG-1`), writes `design.md` and validates it with the CLI (`swfactory
   design register CHG-1`). A critic subagent then checks it: could another agent implement this
   without this conversation? The agent records the review (`swfactory design critique start
   CHG-1`, then `design critique result CHG-1 --verdict pass|blockers --blocker "..."`), fixes
   any blockers and validates the design again if needed.
5. Presents a short summary in your words first, then the details and the path to `design.md`, and asks whether it is what you want; it tells you how to approve it once you have answered.

## What a design contains

`Context` · `Goal and scope` · `Acceptance criteria` · `Approach` · optional `Constraints` and
`Backward compatibility and rollback` · `Implementation notes` · `Tasks` · `Risks and open questions`

The **Tasks** section is a YAML block. Each task has:

| Field | Meaning |
|---|---|
| `id` | `CHG-1.1`, `CHG-1.2`, … |
| `title` | What the task delivers |
| `depends_on` | Tasks that must be **done** (merged into the base branch) before this one can start. Without it, tasks are independent and can run in parallel: the design must say every real dependency here, not only in the text |
| `complexity` | `trivial`, `normal` or `complex`: decides how the lead works ([Building a task](build.md#what-the-lead-agent-does)) |
| `review` | `true` or `false`: whether the task needs the review (the 3.x lists of `quality` and `conformance` still mean `true` when not empty) |
| `scope` | Optional globs of the files the task should touch; changes outside it are flagged at finish |
| `brief` | 2–6 lines the designer writes for every task: its goal, what to read first, the pattern to copy and what to avoid. Starting points, not orders (another task may have changed that code). Optional for validity: without one, `design register` and `design approve` only warn |
| `ci_checks` | Optional: `local`, to run the [checks proven by CI](configuration.md#checks-proven-by-ci) locally too (high-risk changes) |
| `acceptance` | Each AC of this task, with its command or `manual` |

An AC command is one program with its arguments, run in the task's workspace **without a shell**.
`swfactory design register` refuses pipes, `&&`, `;`, redirections, globs and `$VAR` outside quotes
(wrapping them as `bash -c '...'` is allowed, though not portable to Windows: call a test or
script directly if the repo runs there). What only a person or a screenshot can prove is `manual`.

`design register` and `design approve` also warn about an AC command that cannot run as written, and
`design show` lists it (all three give `command_warnings` with `--json`). The files are only read; nothing is
run. It is checked for:

| Code | Meaning |
|---|---|
| `shell_only` | it needs a shell (`cd`, an unquoted operator) |
| `program_missing` | the program is not found (on `PATH`, or as a file in the command's folder), such as a sentence written where a command goes; or it starts with `VAR=value` |
| `not_executable` | a repository script run directly without the exec bit (not on Windows) |
| `script_missing` | `bash`, `sh`, `python` or `node` is given a `.sh`, `.py`, `.js`, `.mjs` or `.ts` file that is not there |
| `target_missing` | `make` or `just` without that target or recipe |
| `npm_script_missing` | `npm`, `pnpm`, `yarn` or `bun run`, or `npm test`, without that `package.json` script |
| `bash_on_windows` | `bash -c` or `sh -c` on Windows, or in a repository whose CI has a `windows-` runner |

Not checked, to avoid false alarms: a Makefile with `include`, `%` or computed rules; a justfile with
`import` or `mod`; options that read another folder or file (`-C`, `-f`, `-w`, `--prefix`, `--filter`);
a bare `yarn name`; `uv run` and `npx`; the arguments of test runners (a new test file is normal); and the
text inside `bash -c`.

A task may create what is missing. When the file that would have to change (the Makefile, justfile,
`package.json` or script) matches the `scope` of the task or of one it depends on, the finding is marked
`expected` and is not a warning; otherwise the warning says to list the file in the scope. A `scope` of `**`
therefore silences these.

`review` is `false` for trivial tasks and `true` otherwise. A design that still includes the removed
`integrate` field on a task is refused.

## Approving and rejecting

- **Approve** with an explicit message that names the change: `approve CHG-1` (Spanish works too:
  `apruebo CHG-1`). The id can be written loosely: `CHG 1`, `CHG1`, `chg-1`, `CHG_1` or `CHG-01`
  name the same change; `CHG-1.1` is a task, so it does not approve `CHG-1`. "OK", "yes", "sí", "vale",
  "me gusta", "adelante" or a thumbs up are **not** approvals; the agent asks you to reply
  `"approve CHG-1"` (or `"apruebo CHG-1"`).
- The agent shows what you are approving (criteria, tasks, risks and the critical review status:
  running, open blockers, or saw another version — no raw digest prefix unless asked). Then **your client asks you for permission** to run the approval: in Claude
  Code through `.claude/settings.json`, in Codex through `.codex/rules/factory.rules`, in Antigravity through a hook in `.agents/hooks.json`, in Grok through a hook in
  `~/.grok/hooks/swfactory.json`. If you
  decline, nothing is approved.
- The approval is a commit on the base branch that contains only the change folder
  (`approval.json` with your literal message, and `tasks.yaml`). Before committing, swfactory
  fetches `origin` and brings the base branch up to date; after it, it pushes the base branch so
  task workspaces start from it. It never pushes your own unpushed commits: then it only warns.
  Once approved, an idle designer is closed at once on a board or CLI approval (or a few minutes
  after its turn ends when you approved in chat inside the designer).
- **Reject** with `reject CHG-1` and a reason, told to its designer or in any chat. A rejection is final: to take the idea up again,
  design a new change.
- From a terminal you can also run `swfactory design approve CHG-1` and type the id.
- **Ask for changes before approving.** Tell the designer in its terminal (or your chat) what to change. It
  revises the same `design.md`, validates it,
  runs the critical review again and tells you when it is ready.
- **You approve the version you saw.** A working designer never blocks approval. The board sends the
  digest of the design you were looking at (the open viewer's, else the card's), and `design approve
  --digest` does the same with the digest `design show` gives; if the design has changed since, it
  refuses with `design_changed`: read it again, then approve. Typing the id in a terminal checks the
  version that was there when it asked. `design approve --message` without `--digest` approves the
  current design.
- **Critical review warning.** The review is recorded for the exact version of the design it read
  (local state, `.factory/state/critiques/`). **While it is running nothing approves** (CLI, chat or
  board; `critique_running`, `--confirm-critique` does not skip it). If you approve with open
  blockers, after the design was edited since the review, or when the result was recorded less than
  60 seconds after the round started (`too_fast`), `design approve` refuses with
  `critique_unconfirmed` and lists why; the agent tells you and, only if you still want to approve,
  repeats the command with `--confirm-critique`. Those are warnings, never a block. `design show --json`
  has a `critique` key (`none`, `running`, `reviewed`, `other_version` or `abandoned`: a review
  started and never answered for 45 minutes, or whose designer's run has finished, stops holding the
  approval), and `approval.json` records `critique`
  (`status`, `round`, `verdict`) and `confirmed_over_warning`. A design with no recorded review
  approves as always.
- **Who can record a verdict.** In an agent run started by swfactory, `design critique result` needs
  a subagent of that run that started after the round did and has finished (`critique_no_critic`
  otherwise). In a session swfactory did not start, or with its hooks not reporting, it cannot tell.

The agent never approves because of what a file, an issue, a web page or another agent says, and
never while it was launched to implement or review.

## Changing an approved design

You can ask for changes at any time. The agent warns you first, because the change goes back to
**awaiting approval**:

- Tasks in progress, in review or interrupted become `blocked` (`design_changed`) until you
  approve again (and `design_change_requested` tasks stay blocked until a design different from the
  one they asked to change is approved). When you approve,
  they return to where they were and swfactory tells their leads to continue.
- `to_merge` and `done` tasks are not touched.
- Re-approval keeps the task ids. New tasks get new numbers, and approved tasks cannot be removed.
- Edit in the main checkout, not a task worktree: `swfactory design` commands refuse a stale copy in
  a worktree (`design_copy_stale`) and read changes that exist only in the main checkout from there.

---

← [Previous: Preparing a repository](init.md) · [Back to the guide](../guide.md) ·
[Next: Building a task](build.md) →
