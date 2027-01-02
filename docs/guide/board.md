# The board: `/factory-board`

The live board of the repository: its Planning and Development tabs, what it does on its own, and
where its information comes from.

**`/factory-board`**, or "open the board" (or "abre el tablero"; `swfactory board open`), opens a
live board of the repository in your browser, or in an Orca browser tab. The same address works in any
browser on your machine: it is `http://127.0.0.1:8765/` by default (another port if that one is busy;
`swfactory board status` prints it). Its interface follows `[language] artifacts` (English or Spanish;
any other language keeps it in English). It has two tabs: **Planning**, about what to build,
**Development**, about the tasks being built. Press `1`/`2` to switch, `/` or `Cmd`/`Ctrl`+`K` to search.

## Planning

![Planning tab with ideas and features](../assets/board-planning.png)

**Planning** lists every change as a *feature*:
- **Ideas** come first: things you want but have not designed yet, one card each, with a short title (at most
  80 characters), a few lines of the text (at most 1000, line breaks kept) and who saved it: you, or an agent
  and the task it was on. Write one on the board (**+ Write down an idea…**; with only one field filled it is a
  note without title) or with `swfactory idea add "<text>" --title "<title>"`. Agents add `--from <task>` and
  `--file <path[:line]>`, and must then give a title and a separate text. A card has one button, **Design**;
  clicking it opens the panel with the full text, **Design**, **Edit** (in place) and **Dismiss** (a second
  click confirms).
  **Design** opens an agent with `/factory-design` and the idea's title and text in the main checkout;
  designing is a conversation, so it continues in that agent's terminal. When the agent reserves the change (or
  starts a quick change with `swfactory quick start --idea I-N`), the idea leaves the list; a reserved change
  becomes that feature (*in design*, with its agent) and keeps the title until the design has its own.
- **Groups** ("Phase 2", "Frontend"…) only organize the list: they are yours, stored locally
  (set from the menu in a feature), and never touch a design.
  Completed features in each group fold behind a `N completed` toggle; a search shows the ones it finds.
- **Each feature** shows its state word, its tasks merged, and, opened, the goal of its design, its tasks
  (proposed ones until it is approved) and who builds each. **Read the design** opens it; **Approve** approves it
  (a second click confirms) and closes an idle designer. While its designer is still working (including waiting
  for an open subagent) or its critical review is still running, there is no **Approve** and no ready-to-approve
  alert; if the review left open blockers or saw another version of the design, the viewer says so next to
  **Approve**, a feature with blockers shows a "N blockers" tag, and approving opens "Approve CHG-N anyway?": a
  warning you can accept, not a block.
- **When a designer needs you.** When a designer asks you something, waits for a permission or ended its
  turn without finishing (and has no open subagent), the idea or feature lights up and says in one line what it
  wants: answer it in its terminal (the board has no conversation with agents). Once a design is approved, only
  a designer waiting for permission raises an alert.
- **Changing or rejecting a design** is told to its designer, in its terminal (or run `/factory-design revise
  CHG-N` if it is gone); `swfactory design reject` rejects it from a terminal. While the designer works, the
  feature says **Designing** and the viewer still offers **Approve**: it approves the version on screen, and
  refuses with `design_changed` if the design has changed since (read it again, then approve).
- **The design's summary.** The design viewer opens with a summary built from the design itself (no agent): the
  **Goal** (the first lines of "Goal and scope"), **What will be done** (each task: id, title, first line of its
  brief, complexity, review yes/no, what it depends on), **How it will be checked** (the acceptance criteria)
  and the status (awaiting approval, critical review running, open blockers, designing). **Read the full design**
  is folded below it, and open by default only when the summary cannot be built; a design that lacks a section
  shows the rest. The API's `GET /api/design` carries the summary as `summary`.
- **Rejected · N**, folded at the bottom of Planning, lists the rejected designs with when and why;
  opening one shows its design, read-only.
- **Send to To do** (one task, or every ready task of a feature) plans the work: it moves the task to
  Development's *To do* and starts nothing (`swfactory task todo <task>`, and `--remove` to take it off the list).

### Reading and revising a design

![Design viewer in light theme](../assets/board-design.png)

The design viewer opens with the summary described above, with **Approve** when the design is awaiting approval.

## Execution mode and Activity

The header's coloured **mode pill** shows whether swfactory is in **Copilot** (blue, default), **Autopilot** (green), **Autopilot · Paused** (amber), or **Engine stopped** (red). Opening it lets you switch between Copilot and Autopilot in two clicks (pill → choice). In Autopilot, a **Pause / Resume** button sits next to the mode pill, and a small mode badge in the In review header shows the mode at a glance. When the board starts in Autopilot, it starts paused until you press **Resume**. See [Copilot and Autopilot](pilot.md) for the rules.

The **Activity** button (a clock beside the mode pill) opens the latest 20 things the factory did (decisions, starts, merges, holds, failures, board job failures and warnings, and mode changes from the pilot log), grouped by day. A dot on it means there is something newer than the last time you opened it.

## Config and usage

The header's **Config** (`⚙`) button opens a drawer with:
- **Usage & quota** (an amber dot on `⚙` from 80 %, or when usage analysis needs you, or red at 100 %, with a tooltip naming the highest window): one block per provider with its plan (when Orca reports one), the 5-hour and weekly windows it has (Grok: weekly only) with their bars and reset times, read in the background at most once a minute (backing off to 5 minutes on failure so a slow or missing CLI never stalls the board). When Orca is running, Orca's active account data is shown for every provider it reports. Without Orca, Antigravity's quota comes from `agy usage --json` (always its **Gemini** group's 5-hour and weekly windows) and Codex's quota comes from its latest session (so it updates when Codex runs), while Claude (or Codex before any session with rate-limit data) shows a muted line with the reason, never `0 %`. Grok's weekly quota always comes from its local log, with or without Orca, since Orca has no Grok account (with no entry: "Grok quota shows after its next session"). Starting a task whose lead's provider is at or above your configured threshold warns you; it does not block. You can set that threshold (**Don't start above**, 50–100 %, default 90 %).
- **Agents on this computer**: which agent **Implements** and which **Reviews** here, among the installed ones. It
  is saved in `.factory/state/pilot.json`, not in the repository. Autopilot and `swfactory task launch` without
  `--agent` use it, and Copilot's **Start** dialog opens with it selected; a task with a previous attempt keeps its
  agents. Left at **From the repository**, `[agents]` decides (**Same as implements**: no reviewer set anywhere).
  Models are not chosen here: they come from `[models]`. Designs and the usage analysis still use `[agents]`.
- **Execution**: **Tasks at once** (1–10) and **Cleanup after merge** (`git.cleanup` in `.factory/config.toml`).
- **Appearance & alerts**: **Light** / **Dark** theme (following your system until you choose) and **Browser alerts**.
- **Usage analysis**: **Analyze** opens `/factory-improve` in the main checkout for a chosen period (since the last analysis, last 7 or 30 days, since a date, or all sessions), switches to **Analyzing…** while it runs (with **Open terminal** and **Stop**), and to **Analysis needs you** when it asks a question (clicking opens its terminal).

A task stopped by a [usage limit](status.md#usage-limits) says until when on its card; resume it with
`swfactory task resume <task>` once the limit resets (Autopilot does it by itself).

## Development

![Development kanban board in light theme](../assets/board-development.png)

**Development** is a kanban of the tasks you sent:
- **Each card says one state**: *Working*, *Verifying*, *Reviewing*, *Waiting for CI*, *Merging*,
  *Waits for X* (a task, a change or a usage limit), *Category approval*, *Ready to merge*, *Stopped* or
  *Done* (a task in To do says *To do*; a design *Designing* or *Design ready*; an idea *Idea*), with one
  line of cause when it helps. It has **at most one button**, only when the board can do it: **Design**,
  **Approve**, **Start**, **Approve category** and **Merge** (the last three in Copilot, except category
  approval, which both modes ask). A **Stopped** card is red and has none: answer the agent in its terminal,
  or recover, resume, unblock or publish the task from chat or the CLI ([status](status.md)). A merge
  that was tried and failed (a conflict, GitHub refused it) leaves the card *Stopped* with the reason;
  ask to merge again (**Merge** in its panel, or `swfactory task merge <task>`) when it is fixed.
- **Notices** (the tab title's counter and, with **Alerts** on, browser notifications) come when a button
  for you appears (a design ready, a category approval, a task ready to merge in Copilot) and when a card
  is *Stopped* for something its terminal does not show (a start that failed, CI failed, a closed PR, an
  account error, a usage limit that is over, a failed merge…). In Autopilot, which goes on by itself,
  every *Stopped* card (except paused ones) gives one. Each change of state gives one notice, never repeated.
  Only warnings that belong to no card go above the columns. Cards slide smoothly to their new position
  when they move (unless reduced motion is enabled in the browser).
- **To do**: in Copilot, **Start** (or dragging the card to *In progress*) asks which provider implements and which reviews, and does
  what `/factory-build` does: claims the task, creates its workspace and launches its lead agent.
  The card moves to *In progress* as **Starting…** at once, in every tab, while the workspace is created; a second
  Start of the same task is refused. If the start fails, the card goes back to its column, red, with the reason,
  until the task is started again (drag it to *In progress*, or `/factory-build`).
  A task whose dependencies are not merged yet waits here; in Copilot, nothing starts by itself.
- **In progress**: the lead working, blocked or interrupted (marked).
- **In review**: first **Ready to merge** (finished, checks and reviews passed), then everything else
  **In review**. To ask for changes on a finished task, tell its agent in chat, or run
  `swfactory task rework <task> --feedback "…"`: the task goes back to *In progress*, a new lead agent continues
  it in the same workspace and branch, and the new commits land in the same PR.
- **Done**: merged this week, the most recent first, with a button for older ones.
- **Quick changes** (header button and dropdown, when there are any): read-only list of open (from the last 7 days),
  waiting-to-merge and the last 5 merged quick changes (`/factory-quick`), with their state and PR links (merged ones folded).
- **When an agent needs you.** You answer agents in their terminal: the board has no chat, reply boxes or
  notes. When an agent asks a question, waits for a permission, ends its turn without finishing, or is
  blocked or paused, its card says *Stopped* with that one line. To reply or leave a note from a terminal,
  `swfactory agent reply` and `swfactory task note` work as before (see [status](status.md)).
- **Each card** shows its ID, its feature, its title, one state word, a short cause when useful and at most one
  button. **Click a card** for its details: its state and cause, who builds and reviews it (with why, when it
  was not taken from `[agents] reviewer`), the next step (with the command to run when it is yours), the
  **Agents** section (each agent's state and models), the folded **Tokens** (what the task used, by lead,
  helpers and reviewers and by new, cached, written and output tokens, read from the agents' sessions only when
  you open it; a session that cannot be read shows as unknown, never as zero), the task's brief (or, without
  one, its change's goal) with the paths it touches and the tasks it depends on, every criterion and how it is
  verified, review findings, sensitive approvals, merge warnings, the pull request, the **History** timeline
  (grouped by round — relaunch or changes requested — with launches, folded checkpoints, verify durations,
  reviews, PR and merge, read from the task's events only when you open it; steps you triggered with a click
  say *from board*, and each board action also leaves a line in `.factory/state/board.log`) and technical
  details. The panel has no recovery or terminal buttons: only the card's button, **Merge** after a failed
  merge, and **Send to To do** / **Move back to Planning**. The address with `#CHG-1.1` opens that task.

## On a phone

![Board on a phone screen](../assets/board-phone.png)

On a screen up to 600 px wide (a phone, for example through Orca mobile) the board keeps its names,
tabs, colours and actions, and only moves and trims: the columns stack into one list, a task or
design opens as a sheet from the bottom with its main action pinned, and the buttons and fields are
large enough to tap. The header shows the execution mode as its coloured dot only. It keeps what you need to follow and drive the work (what needs you, what is
running, what is next, and their actions, plus approving designs, managing ideas, and **Send to To do** /
**Move back to Planning**). Search, groups, the Done column, drag and drop, Start all,
technical details and keyboard shortcuts are on the desktop only.

In **Orca mobile**, a board tab opened on the computer shows the desktop layout at first, because
Orca draws the page on the computer. Open the page menu of the tab and turn off **Desktop site**:
Orca then draws it at the phone's width and the board switches to this layout. The app remembers the
choice for that tab. The text can look a little soft there, since the phone shows a stream of the page.

## Running, closing and snapshots

The board refreshes itself while it is visible: every 2 seconds while Autopilot is on (and not paused), an agent works, a review
runs, a task waits for its merge on GitHub, an idea is being designed or a usage analysis runs, every 15 seconds otherwise, and at once after your actions or when you come back to it. GitHub is asked in the background only when a check is due or a task's files changed, never while you wait: a task's CI and code scanning can appear a moment after the board first opens, and the last answer shows until a newer one arrives. The `/api/board` endpoint sends gzip-compressed JSON with an `ETag` (`304 Not Modified` when nothing changed), and the page skips re-rendering when only clocks tick. If the board server becomes unreachable, a banner appears at the top. Open sections, folded groups, and filters are remembered per repository. The
tab's title always shows how many cards give a notice; turning on **Browser alerts** in **Config** (the browser asks for permission) notifies you
once when a card starts to need you (clicking opens it) and keeps polling every 15 seconds while the
tab is hidden. It is light or dark like your
system until you choose in **Config**.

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
marks the tasks whose agents stopped at a usage limit. (When Autopilot is on or a merge is requested, the engine runs in the background every 30 seconds; see [Copilot and Autopilot](pilot.md).) A task **Ready to merge** with an open pull request shows *Waiting for the merge on GitHub…* with the PR's link: with the board open it asks GitHub about every 15 seconds (only those tasks; the rest as above) and moves the task to Done only when GitHub confirms the merge. If `gh` is missing or fails, the task's panel says it cannot check. There is no button to mark a task merged by hand. Each
click goes through the exact same code the CLI and skills use, never a separate implementation.
Merging stays on GitHub and deploying with `/factory-deploy`; recovering, unblocking, publishing and cleaning up a task,
notes and pauses are for `/factory-status` (or `swfactory task`). Ideas, groups and the To do list live in
`.factory/state/planning.json` (local, like the rest of the state).

## Where the information comes from

- swfactory's own state;
- the run record of each agent swfactory started, which swfactory's own hooks keep up to date: its
  state (*starting*, *working*, *asks you*, *waiting for you* in its terminal, *finished*, *waiting for the review*,
  *usage limit*, *error*, *ended*), last message and subagents. A turn that ends with a question (its last
  paragraph has a question mark, or the agent used its question tool) is *asks you*; one that ends with
  anything else is *finished*. A task with an agent that asks you, waits for a permission, hit a usage limit or
  failed is marked **Stopped**;
- the agents' own session folders, for Claude's subagent descriptions and Codex sessions (Antigravity's and Grok's are not read yet).

The board never reads Orca's files or asks Orca which agents run. The session folders are internal
formats of Claude Code and Codex: if one can't be read, the rest of the board keeps working.

---

← [Previous: Following the work](status.md) · [Back to the guide](../guide.md) ·
[Next: Copilot and Autopilot](pilot.md) →
