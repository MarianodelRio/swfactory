# The board: `/factory-board`

The live board of the repository: its Planning and Development tabs, what it does on its own, and
where its information comes from.

**`/factory-board`**, or "open the board" (or "abre el tablero"; `swfactory board open`), opens a
live board of the repository in your browser, or in an Orca browser tab. The same address works in any
browser on your machine: it is `http://127.0.0.1:8765/` by default (another port if that one is busy;
`swfactory board status` prints it). It has two tabs: **Planning**, about what to build, and
**Development**, about the tasks being built. Press `1`/`2` to switch, `/` or `Cmd`/`Ctrl`+`K` to search.

## Planning

**Planning** lists every change as a *feature*:
- **Ideas** come first: things you want but have not designed yet, with an optional short title
  (`swfactory idea add "<text>" --title "<title>"`, or type them on the board) and editable later
  (`swfactory idea edit I-N [--title ...] [--text ...]`, or **Edit** on the board). When an idea has
  a title, the board shows it instead of the full description and uses it for the reserved change
  until the design has its own title. **Design** opens an agent with `/factory-design` and the idea's
  title and text in the main checkout; designing is a conversation, so it continues in that agent's
  terminal (**Open terminal**). When the agent reserves the change (or starts a quick change with
  `swfactory quick start --idea I-N`), the idea leaves the list; a reserved change becomes that
  feature (*in design*, with its agent). **Dismiss** removes the idea (`swfactory idea drop <idea>`).
- **Groups** ("Phase 2", "Frontend"…) only organize the list: they are yours, stored locally
  (`swfactory design group CHG-12 "Phase 2"`, or the menu in a feature), and never touch a design.
  Completed features in each group fold behind a `N completed` toggle; a search shows the ones it finds.
- **Each feature** shows its phase (*in design*, *awaiting approval*, *approved*, *in development*,
  *done*), its tasks merged, and, opened, the goal of its design, its tasks (proposed ones until it
  is approved) and who builds each. **Read design** shows `design.md`; **Approve** approves it (a
  second click confirms). **Reject** (a quiet red button next to it) asks for a reason, then rejects
  the design for good: it leaves the list, its files stay in `.factory/changes/`, no code is deleted
  and a designer still working on it is stopped (`rejection.json` records the method `board`; the
  same as `swfactory design reject`). If its
  critical review is still running, left open blockers or saw another version of the design, the
  viewer says so next to **Approve**, a feature with blockers shows a "N blockers" tag, and approving
  opens "Approve CHG-N anyway?": a warning you can accept, not a block.
- **Answering and discussing the design.** When a designer asks you something, the idea or feature row has a
  box ("Reply to the designer…") and **Ctrl+Enter** sends it (Enter adds a line); the agent resumes the same
  conversation with your text, and the row says "Sent · Claude is reading" with a short excerpt until it asks or
  finishes again. The design viewer has a **Designer** section with the same box, also when the designer asked
  nothing, to talk about the design ("why SQLite and not Postgres?") without asking for a revision, and
  a folded **Conversation** with what you and the designer said. If the designer's terminal was closed but its
  session is known, your message resumes it in a new agent run. A box is only offered while the designer asks
  or has ended its turn: while it works you see "is working — wait until it finishes its turn". If the question
  was answered already, the board says "This question is no longer open — the agent already moved on" and sends nothing.
  The same limits as `swfactory agent reply` apply (4000 characters; see [status](status.md)).
- **Asking the designer for changes.** While a design waits for approval, the **Designer** box has **Ask for
  changes** next to **Send**: your text goes to the designer as a request to revise the design before you
  approve (never as an approval), and the viewer shows "Designer is revising…" with **Approve** disabled. The
  designer edits the same `design.md`, validates it, runs the critical review again and tells you; when its turn
  ends (or it asks you something, or its terminal closes) the box and **Approve** come back. `swfactory design
  approve` refuses too (`design_revising`) while it revises. If the designer left no session to resume, the
  request is refused (`session_unknown`) and the API can start a fresh designer with `fresh: true`; a design
  that was not started from a board idea has no designer to ask (`no_designer`): tell its agent in its own terminal.
- **The design's summary, and requests item by item.** The design viewer opens with a summary built from
  the design itself (no agent): the **Goal** (the first lines of "Goal and scope"), **What will be done**
  (each task: id, title, first line of its brief, complexity, review yes/no, what it depends on), **How it
  will be checked** (the acceptance criteria) and the status (awaiting approval, critical review running,
  open blockers, revising). **Read the full design** is folded below it, and open by default only when the
  summary cannot be built; a design that lacks a section shows the rest. When **Ask for changes** is offered,
  each task has **Drop** and **Change…**, each criterion **Change…**, and there are **Add a task…** and **Add a
  criterion…**: your requests pile up in a small list ("Drop CHG-0012-03", "CHG-0012-02: retry once"), where
  you can edit or remove each one. Nothing is sent until you press **Ask for changes**, which sends them
  numbered, in plain words, followed by any text in the box, and then clears the list. The designer applies
  them; nothing changes the design directly. The API's `GET /api/design` carries the summary as `summary`.
- **Rejected · N**, folded at the bottom of Planning, lists the rejected designs with when and why;
  opening one shows its design, read-only.
- **Send to To do** (one task, or every ready task of a feature) plans the work: it moves the task to
  Development's *To do* and starts nothing (`swfactory task todo <task>`, and `--remove` to take it off the list).

## Usage

The header shows a **Usage** button (with an amber dot from 80 % or a red dot at 100 % when a window
nears its limit, and a tooltip naming the highest window). Opening it shows a panel with one block
per provider: its plan (when Orca reports one), both the 5-hour and weekly windows with their bars
and reset times, read in the background at most once a minute (backing off to 5 minutes on failure
so a slow or missing CLI never stalls the board). When Orca is running, Orca's active account data
is shown for every provider it reports. Without Orca, Antigravity's quota comes from
`agy usage --json` (always its **Gemini** group's 5-hour and weekly windows), while installed Claude
and Codex agents show a muted line with the reason, never `0 %`. Starting a task whose lead's
provider is at 90 % or more warns you; it does not block.

A task stopped by a [usage limit](status.md#usage-limits) says `⏸ Claude limit until 13:50`.
**Resume** continues it in the same session (enabled after the reset), and **Relaunch on the active
account** appears when a fresh lead can take over. With several such tasks, a bar above the columns offers
**Resume all** and **Relaunch all**.

## Development

**Development** is a kanban of the tasks you sent:
- **Alerts are on the card**, in its column, not in a list on top. A card is **amber** (soft fill, clear border) when it needs you:
  an agent that **asks you** something (its question is on the card, with **Open terminal**), a permission request (the agent
  waits in its terminal: answer it there, the board has no Allow or Deny), a usage limit, an account error (with
  **Continue with another agent** to open Recover on another installed agent), or a changed design. It is **red**
  for a problem (blocked, interrupted, its lead's terminal closed, workspace deleted, PR closed without merging, CI failed;
  with **Resume** when its session can continue, **Unblock** for a blocked or paused task and **Recover** for a stopped one) and teal when ready to merge. The lead's state shows on the card too:
  *Asks you*, *Finished* (its turn ended without asking anything), *Waiting for the review* (it waits in the background
  for its reviewer) or working. Tasks whose CI is still running show `CI running` without raising an alert. A ready-to-merge task whose PR adds new code scanning alerts (`[git] code_scanning`) keeps its teal card with an amber line and a tag with `warn`, and turns red with `Auto-merge stopped` with `block`; its panel lists up to five alerts (severity, rule, `path:line`, link) and `View all N on GitHub` (and shows `Code scanning: pending` until CodeQL has analysed the head commit).
  Only warnings that belong to no card go above the columns.
- **To do**: **Start** (or drag the card to *In progress*) asks which provider implements and which reviews, and does
  what `/factory-build` does: claims the task, creates its workspace and launches its lead agent.
  The card moves to *In progress* as **Starting…** at once, in every tab, while the workspace is created; a second
  Start of the same task is refused. If the start fails, the card goes back to its column with the reason in red
  until you press **Start** again or **Dismiss** it.
  A task whose dependencies are not merged yet waits here; nothing starts by itself.
- **In progress**: the lead working, blocked or interrupted (marked).
- **In review**: first **Ready to merge** (teal: finished, checks and reviews passed, PR open), then
  **Reviewing** (blue). On a finished task, **Request changes** takes your feedback in words: the task goes
  back to *In progress*, a new lead agent continues it in the same workspace and branch, and the new
  commits land in the same PR (`swfactory task rework <task> --feedback "…"`).
- **Done**: merged this week, the most recent first, with a button for older ones.
- **Quick changes** (under the columns, when there are any): read-only list of open (from the last 7 days),
  waiting-to-merge and the last 5 merged quick changes (`/factory-quick`), with their state, checks/proof/review
  marks and PR links (merged ones folded).
- **Answering an agent.** A card whose lead **asks you** something, or ended its turn (*Finished*), has a box on
  the card and in the task panel's **Agents** section: write your reply and press **Send** or **Ctrl+Enter**. The
  lead resumes its session in the same terminal with your text, marked as your own answer and not an approval; the
  card shows "Sent · Claude is reading" with a short excerpt. The text goes to the agent's program as an argument,
  like every prompt, and the run keeps only a masked excerpt (`replies`), never the text. **Permissions
  cannot be answered here**: an agent that waits for one shows "Waiting for a permission in its terminal. Answer it
  there — the board cannot approve permissions." with **Open terminal**; the same for a usage limit or an error
  (an account error also offers **Continue with another agent**).
  In the task panel's **Agents** section the lead has **one box, "Message the lead"**: if it asks or ended its
  turn the text goes as a reply (above); if it is **working** the same box says "It is working: it will read this at
  its next checkpoint" and **Save note** leaves a note (`POST /api/tasks/note`, the same as
  `swfactory task note`, never a pause), then "Note saved · it will read it at its next checkpoint"; the lead
  reads notes when it records a checkpoint, nothing interrupts it, and the notes it has not read yet are listed
  under the box. A lead that is not running has no box (use Resume or Unblock).
- **Local checks on the card.** While a task's verify runs or waits its turn, and after it failed, the card's
  line says so before anything about the review, CI or the last checkpoint: *Local checks: waiting, 2nd after
  7.1, starts in ~12 min*, *Local checks: running test, 8 of ~20 min* or *Local checks failed: test*
  (until a newer run passes). The usual time is that of the task's earlier run of the same check, else of other
  tasks'; without history no estimate is shown. A card never says *Finished* while its verify runs or waits.
  A card that needs you (a question, a block) still says that first.
- **Each card** shows the feature, the agent building it (and reviewing it, with why when it was not taken from `[agents] reviewer`) with its logo, its last
  step, the criteria verified and the PR. **Click a card** for its details: next step, agents and
  models, the **Agents** section (each agent's state, **Open terminal**, **Stop**,
  **Open again** for an unstarted run, **Resume** when it can continue, and its folded
  **Conversation**), the folded **Tokens** (what the task used, by lead, helpers and reviewers and by new,
  cached, written and output tokens, read from the agents' sessions only when you open it; a session that
  cannot be read shows as unknown, never as zero), the task's brief (or, without one, its change's goal) with
  the paths it touches and the tasks it depends on, every criterion and how it is verified, review findings, the **History**
  timeline (grouped by round — relaunch or changes requested — with launches, folded checkpoints, verify durations,
  reviews, PR and merge, read from the task's events only when you open it) and technical details. The address with `#CHG-1.1`
  opens that task. For a waiting or blocked task, **Open terminal** brings its agent's terminal to
  the front (in Orca, or in the terminal that opened it when that can do it; for a manual run it
  shows the command to run again), to answer it there.

## On a phone

On a screen up to 600 px wide (a phone, for example through Orca mobile) the board keeps its names,
tabs, colours and actions, and only moves and trims: the columns stack into one list, a task or
design opens as a sheet from the bottom with its main action pinned, and the buttons and fields are
large enough to tap. It keeps what you need to follow and drive the work (what needs you, what is
running, what is next, and their actions, plus approving designs and ideas in Planning). Search,
groups, alerts, the Done column, drag and drop, Start all, moving tasks to and from To do, opening a terminal,
copying a command, technical details and keyboard shortcuts are on the desktop only.

## Running, closing and snapshots

The board refreshes itself while it is visible (showing **Live** in the header with the last-updated time in its tooltip): every 3 seconds while an agent works or a review
runs, every 15 seconds otherwise, and at once after your actions or when you come back to it. Open sections, folded groups, and filters are remembered per repository. The
tab's title always shows how many tasks need you; turning on **Alerts** in the header (the browser asks for permission) notifies you
once when a task starts to need you (clicking opens it) and keeps polling every 15 seconds while the
tab is hidden, so the board also stays open. It is light or dark like your
system until you choose with the **Light** / **Dark** button at the top right.
It is a small local server (`127.0.0.1` only) that runs in the background. It answers with what it
last read and reads again behind that answer, so a change made outside the board shows one refresh
later. It does nothing while nobody is looking, and it stops by itself after `board.idle_minutes` (default 30) without visits. Close it with **"close
the board"** (or "cierra el tablero"; `/factory-board`) or `swfactory board stop`, and check it
with `swfactory board status`. `swfactory board start` (or `open`) takes `--port` instead of
`board.port`, and `swfactory board serve` runs it in the foreground. `swfactory board snapshot board.html` writes a single file with the
current board, to keep or share (without actions).
The page and what it reads are protected only by the loopback bind and the `Host` check, so any
process or user on the same machine can read the board and act on it: it is meant for a
single-user machine.

**What it does on its own, and what your clicks do.** On its own it only records facts: once a
minute it fetches `origin` and records the tasks whose work was merged (`to_merge` → `done`), and it
marks the tasks whose agents stopped at a usage limit. A task **Ready to merge** with an open pull request shows *Waiting for the merge on GitHub…* with the PR's link: with the board open it asks GitHub about every 15 seconds (only those tasks; the rest as above) and moves the task to Done only when GitHub confirms the merge. **Check now** asks at once and tells you if the PR is not merged yet; if `gh` is missing or fails, the card says it cannot check. There is no button to mark a task merged by hand. Each
click goes through the exact same code the CLI and skills use, never a separate implementation.
**Unblock** and **Recover** open a dialog that says what will happen before the button (it asks the board for a preview, which
changes nothing). Unblock returns a blocked task to the state it was in (the dialog says so, and that nothing is launched);
it is refused while the design's approval is not valid. Recover shows the branch, how many uncommitted files stay, an **Agent** picker (defaulting to the task's current agent, so you can continue with another provider when one fails), and numbered steps:
close the attempt and open the next one in the same workspace, then start a new lead agent that continues from the last
checkpoint. If the old agent is still running, the button waits for you to tick *Stop it and replace it*; a workspace that is gone
or a design change refuse it with the reason. `swfactory task unblock` and `task recover` (with `--confirm`) do the same from the CLI;
`task recover` has no option for extra instructions to the new agent, so the dialog has none either.
A **Done** card whose workspace is still there has **Clean up**: its dialog (also a preview that changes nothing) shows the workspace path,
the local branch to delete, whether the archive hook runs, any uncommitted files and, in amber, the **ignored** files that will be deleted with the folder
(`.env`, `node_modules/`, which `git status` does not show). It is refused, with the button disabled, while the workspace has uncommitted files
(they are listed) or an agent (lead, reviewer, subagent) is still running in it (it says which). It runs the same code as `swfactory task cleanup`
and never `--ignore-hook-failure`: if the archive hook fails the board says so and the workspace is kept.
Merging stays on GitHub and deploying with `/factory-deploy`; notes and pauses are for `/factory-status`. Ideas, groups and the To do list live in
`.factory/state/planning.json` (local, like the rest of the state).

## Where the information comes from

- swfactory's own state;
- the run record of each agent swfactory started, which swfactory's own hooks keep up to date: its
  state (*starting*, *working*, *asks you*, *waiting for you* in its terminal, *finished*, *waiting for the review*,
  *usage limit*, *error*, *ended*), last message and subagents. A turn that ends with a question (its last
  paragraph has a question mark, or the agent used its question tool) is *asks you*; one that ends with
  anything else is *finished*. A task with an agent that asks you, waits for a permission, hit a usage limit or
  failed is marked **Needs you**;
- the agents' own session folders, for Claude's subagent descriptions and Codex sessions (Antigravity's are not read yet).

The board never reads Orca's files or asks Orca which agents run. The session folders are internal
formats of Claude Code and Codex: if one can't be read, the header marks it *unavailable* and the
rest of the board keeps working.

---

← [Previous: Following the work](status.md) · [Back to the guide](../guide.md) ·
[Next: What lives in your repository](repository.md) →
