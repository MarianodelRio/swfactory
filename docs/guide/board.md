# The board: `/factory-board`

The live board of the repository: its Planning and Development tabs, what it does on its own, and
where its information comes from.

**`/factory-board`**, or "open the board" (or "abre el tablero"; `swfactory board open`), opens a
live board of the repository in your browser, or in an Orca browser tab. The same address works in any
browser on your machine: it is `http://127.0.0.1:8765/` by default (another port if that one is busy;
`swfactory board status` prints it). Its interface follows `[language] artifacts` (English or Spanish;
any other language keeps it in English). It has two tabs: **Planning**, about what to build, and
**Development**, about the tasks being built. Press `1`/`2` to switch, `/` or `Cmd`/`Ctrl`+`K` to search.

## Planning

![Planning tab with ideas and features](../assets/board-planning.png)

**Planning** lists every change as a *feature*:
- **Ideas** come first: things you want but have not designed yet, with an optional short title
  (`swfactory idea add "<text>" --title "<title>"`, or type them on the board; `--from <task>` and
  `--file <path[:line]>` record where an out-of-scope idea came from and show it on the row) and editable later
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
  second click confirms) and closes an idle designer. **Reject** (a quiet red button next to it) asks for a reason, then rejects
  the design for good: it leaves the list, its files stay in `.factory/changes/`, no code is deleted
  and a designer still working on it is stopped (`rejection.json` records the method `board`; the
  same as `swfactory design reject`). While its designer is still working (including waiting for an
  open subagent) or its critical review is still running, **Approve** is disabled and no
  ready-to-approve alert is raised until it answers; if it left open
  blockers or saw another version of the design, the viewer says so next to **Approve**, a feature with blockers shows a "N blockers" tag, and approving
  opens "Approve CHG-N anyway?": a warning you can accept, not a block.
- **When a designer needs you.** When a designer asks you something, waits for a permission or ended its
  turn without finishing (and has no open subagent), the idea or feature row lights up in amber, says in one line what it wants and
  offers **Open terminal** to answer it there (the board has no conversation with agents). Once a
  design is approved, only a designer waiting for permission raises an alert (unless it is revising). If an idea's
  designer ended, the row shows *Designer ended* and offers **Start a new agent** alongside **Dismiss**.
- **Requesting changes on a design.** While a design waits for approval, the design viewer has a **Request
  changes** button (opening a dialog with your pending requests and a box for what should change): your text
  goes to the designer as a request to revise the design before you approve (never as an approval), and the
  viewer shows "The designer is revising the design…" with **Approve** disabled. The designer edits the same
  `design.md`, validates it, runs the critical review again and tells you; when its turn ends (or it asks
  you something, or its terminal closes) **Request changes** and **Approve** come back. `swfactory design
  approve` refuses too (`design_revising`) while it revises. If the designer left no session to resume, the
  board retries with `fresh: true` to start a new designer; if the designer cannot be messaged from here,
  the viewer tells you to tell it in its terminal (or run `/factory-design revise CHG-N` if it is gone).
- **The design's summary, and requests item by item.** The design viewer opens with a summary built from
  the design itself (no agent): the **Goal** (the first lines of "Goal and scope"), **What will be done**
  (each task: id, title, first line of its brief, complexity, review yes/no, what it depends on), **How it
  will be checked** (the acceptance criteria) and the status (awaiting approval, critical review running,
  open blockers, revising). **Read the full design** is folded below it, and open by default only when the
  summary cannot be built; a design that lacks a section shows the rest. When **Request changes** is offered,
  each task has **Drop** and **Change…**, each criterion **Change…**, and there are **Add a task…** and **Add a
  criterion…**: your requests pile up in a small list ("Drop CHG-0012-03", "CHG-0012-02: retry once"), where
  you can edit or remove each one. Nothing is sent until you press **Request changes** and send the dialog,
  which sends them numbered, in plain words, followed by any text in the box, and then clears the list. The
  designer applies them; nothing changes the design directly. The API's `GET /api/design` carries the summary
  as `summary`.
- **Rejected · N**, folded at the bottom of Planning, lists the rejected designs with when and why;
  opening one shows its design, read-only.
- **Send to To do** (one task, or every ready task of a feature) plans the work: it moves the task to
  Development's *To do* and starts nothing (`swfactory task todo <task>`, and `--remove` to take it off the list).

### Reading and revising a design

![Design viewer in light theme](../assets/board-design.png)

The design viewer opens with the summary described above, with **Approve**, **Reject**, and **Request changes** when the design is awaiting approval.

## Execution mode

The header's **Execution mode** button shows whether swfactory is in **Copilot** (default), **Autopilot** (`Autopilot · 2/3`), **Paused**, or **Engine stopped** (with a red dot when the engine stopped or hit
an error). Opening it lets you switch between Copilot and Autopilot (Autopilot merges on its own, so it asks for a second click), pause or continue, change how many
tasks run at once and the quota threshold (`Don't start above N % quota`, 50–100 %, default 90 %), and see the engine state, what comes next, and the last
20 decisions. See [Copilot and Autopilot](pilot.md) for the rules.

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

![Development kanban board in light theme](../assets/board-development.png)

**Development** is a kanban of the tasks you sent:
- **Alerts are on the card**, in its column, not in a list on top. A card is **amber** (soft fill, clear border) when it needs you:
  an agent that **asks you** something (its question is on the card, with **Open terminal**), a permission request (the agent
  waits in its terminal: answer it there, the board has no Allow or Deny), a usage limit, an account error (with
  **Continue with another agent** to open Recover on another installed agent), a changed design, or a blocked or paused task. It is **red**
  for a problem (interrupted, its lead's terminal closed, workspace deleted, PR closed without merging, CI failed;
  with **Resume** when its session can continue and **Recover** for a stopped one) and teal when ready to merge. The lead's state shows on the card too:
  *Asks you* or *Needs you* (asking, waiting for a permission, or its turn ended without finishing), *Waiting for the review* (it waits in the background
  for its reviewer) or working. Tasks whose CI is still running show `Waiting for CI` without raising an alert; a card whose CI failed offers **Fix CI** once (`[git] ci_fix = "once"`) when no agent is running, and an unpublished task shows **Not published** with **Publish**. A ready-to-merge task whose PR adds new code scanning alerts (`[git] code_scanning`) keeps its teal card with an amber line and a tag with `warn`, and turns red with `Auto-merge stopped` with `block`; its panel lists up to five alerts (severity, rule, `path:line`, link) and `View all N on GitHub` (and shows `Code scanning: pending` until CodeQL has analysed the head commit).
  Only warnings that belong to no card go above the columns. Cards slide smoothly to their new position when they move (unless reduced motion is enabled in the browser).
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
- **When an agent needs you.** You answer agents in their terminal: the board has no chat, reply boxes or
  notes. When an agent asks a question (*Asks you: …*), waits for a permission (*Waiting for you in its
  terminal*), stops at a turn without finishing (*Stopped without finishing: see its terminal*, or *The
  designer is waiting for you*) or is blocked/paused with a live agent, its card lights up in **amber** with
  that one line and **Open terminal**. A blocked card also shows the agent's suggestion (*Continue*, *Set it
  aside*, or *Change the design*), and a design-change block offers **View design** (or **Review design**) to
  jump straight to Planning. When the agent is gone, it offers **Resume** / **Recover** or **Start
  a new agent** (and for a usage limit or account error, **Resume** / **Relaunch** or **Continue with another
  agent**). On a phone, where **Open terminal** is hidden, the card says "Answer it in its terminal on your
  computer". To reply or leave a note from a terminal, `swfactory agent reply` and `swfactory task note` work
  as before (see [status](status.md)).
- **Local checks on the card.** While a task's verify runs or waits its turn, and after it failed, the card's
  line says so before anything about the review, CI or the last checkpoint: *Local checks: waiting, 2nd after
  7.1, starts in ~12 min*, *Local checks: running test, 8 of ~20 min* or *Local checks failed: test*
  (until a newer run passes). The usual time is that of the task's earlier run of the same check, else of other
  tasks'; without history no estimate is shown.
  A card that needs you (a question, a block) still says that first.
- **Each card** shows the feature, the agent building it (and reviewing it, with why when it was not taken from `[agents] reviewer`) with its logo, its last
  step, the criteria verified and the PR. **Click a card** for its details: next step, agents and
  models, the **Agents** section (each agent's state, **Open terminal**, **Stop**,
  **Open again** for an unstarted run, and **Resume** when it can continue), the folded **Tokens** (what the task used, by lead, helpers and reviewers and by new,
  cached, written and output tokens, read from the agents' sessions only when you open it; a session that
  cannot be read shows as unknown, never as zero), the task's brief (or, without one, its change's goal) with
  the paths it touches and the tasks it depends on, every criterion and how it is verified, review findings, the **History**
  timeline (grouped by round — relaunch or changes requested — with launches, folded checkpoints, verify durations,
  reviews, PR and merge, read from the task's events only when you open it; steps you triggered with a click
  say *from board*, and each board action also leaves a line in `.factory/state/board.log`) and technical details. The address with `#CHG-1.1`
  opens that task. For a waiting or blocked task, **Open terminal** brings its agent's terminal to
  the front (in Orca, or in the terminal that opened it when that can do it; for a manual run it
  shows the command to run again), to answer it there.

## On a phone

![Board on a phone screen](../assets/board-phone.png)

On a screen up to 600 px wide (a phone, for example through Orca mobile) the board keeps its names,
tabs, colours and actions, and only moves and trims: the columns stack into one list, a task or
design opens as a sheet from the bottom with its main action pinned, and the buttons and fields are
large enough to tap. It keeps what you need to follow and drive the work (what needs you, what is
running, what is next, and their actions, plus approving designs, managing ideas, and **Send to To do** /
**Move back to Planning**). Search, groups, alerts, the Done column, drag and drop, Start all,
opening a terminal, copying a command, technical details and keyboard shortcuts are on the desktop only
(and an agent that needs you shows "Answer it in its terminal on your computer").

In **Orca mobile**, a board tab opened on the computer shows the desktop layout at first, because
Orca draws the page on the computer. Open the page menu of the tab and turn off **Desktop site**:
Orca then draws it at the phone's width and the board switches to this layout. The app remembers the
choice for that tab. The text can look a little soft there, since the phone shows a stream of the page.

## Running, closing and snapshots

The board refreshes itself while it is visible (showing **Live** in the header with the last-updated time in its tooltip): every 2 seconds while Autopilot is on (and not paused), an agent works, a review
runs, a task waits for its merge on GitHub, an idea is being designed or a usage analysis runs, every 15 seconds otherwise, and at once after your actions or when you come back to it. The `/api/board` endpoint sends gzip-compressed JSON with an `ETag` (`304 Not Modified` when nothing changed), and the page skips re-rendering when only clocks tick. **Analyze** in the header (desktop only; `swfactory improve start`) opens `/factory-improve` in the main checkout for a chosen period (since the last analysis, last 7 or 30 days, since a date, or all sessions), switches to **Analyzing…** while it runs (with **Open terminal** and **Stop**), and to **Analysis needs you** when it asks a question (clicking opens its terminal). Open sections, folded groups, and filters are remembered per repository. The
tab's title always shows how many tasks need you; turning on **Alerts** in the header (the browser asks for permission) notifies you
once when a task starts to need you (clicking opens it) and keeps polling every 15 seconds while the
tab is hidden. It is light or dark like your
system until you choose with the **Light** / **Dark** button at the top right.

![Development kanban board in dark theme](../assets/board-development-dark.png)
It is a small local server (`127.0.0.1` only) that runs in the background. It answers with what it
last read and reads again behind that answer, so a change made outside the board shows one refresh
later. It never stops by itself: it runs until you stop it, and Autopilot
stops with it (asked in chat while Autopilot is on, the skill confirms first). Close it with **"close
the board"** (or "cierra el tablero"; `/factory-board`) or `swfactory board stop`, and check it
with `swfactory board status`. `swfactory board start` (or `open`) takes `--port` instead of
`board.port`, and `swfactory board serve` runs it in the foreground. `swfactory board snapshot board.html` writes a single file with the
current board, to keep or share (without actions).
The page and what it reads are protected only by the loopback bind and the `Host` check, so any
process or user on the same machine can read the board and act on it: it is meant for a
single-user machine.

**What it does on its own, and what your clicks do.** On its own it only records facts: once a
minute it fetches `origin`, records the tasks whose work was merged (`to_merge` → `done`) and retries pending `git.cleanup = true` removals (retiring idle agents once quiet for 10 minutes), and it
marks the tasks whose agents stopped at a usage limit. (When Autopilot is on or a merge is requested, the engine runs in the background every 30 seconds; see [Copilot and Autopilot](pilot.md).) A task **Ready to merge** with an open pull request shows *Waiting for the merge on GitHub…* with the PR's link: with the board open it asks GitHub about every 15 seconds (only those tasks; the rest as above) and moves the task to Done only when GitHub confirms the merge. **Check now** asks at once and tells you if the PR is not merged yet; if `gh` is missing or fails, the card says it cannot check. There is no button to mark a task merged by hand. Each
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
(they are listed) or a busy agent is still running in it (it says which); idle agents are listed as a step and stopped on confirm. It runs the same code as `swfactory task cleanup`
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
formats of Claude Code and Codex: if one can't be read, the rest of the board keeps working.

---

← [Previous: Following the work](status.md) · [Back to the guide](../guide.md) ·
[Next: Copilot and Autopilot](pilot.md) →
