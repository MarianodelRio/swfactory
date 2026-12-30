# Copilot and Autopilot

The mode decides who starts tasks and who merges them. Every finished task ends in a pull request
(without an `origin` remote you merge the branch yourself; without `gh` you open it). No AI decides
anything here: the engine follows fixed rules.

## Modes

| Mode | Who does what |
|---|---|
| Copilot (default) | You start tasks. A finished task gets its pull request and you ask to merge it: tell its agent, run `swfactory task merge <task>`, or merge it on GitHub. |
| Autopilot | The factory starts To do tasks (up to N at once), resumes them after a usage limit, fixes a red CI once, and merges finished tasks, one at a time, when CI and the reviews pass. |

## What the engine does

At most one thing at a time, checking every 30 seconds:

1. **Resumes** (Autopilot) a task stopped by a usage limit once the limit has reset (the same agent session).
2. **Merges** the finished task published first, when no other merge is running: in Autopilot every finished
   task, in Copilot only those you asked to merge. The base branch is merged in and re-tested, CI must be
   green on that exact commit, code that came in unreviewed is reviewed first, and `[git] code_scanning`
   applies.
3. **Fixes CI** (Autopilot) when a task's CI failed and its lead is not working on it: it wakes an idle
   lead in its session with the failing log, or relaunches a new lead if the earlier session closed,
   once per task (`[git] ci_fix = "once"`, the default; `"off"` turns it off), when there is a free slot
   and quota. While the lead fixes CI, Autopilot leaves it alone; if CI fails again, the task waits for you.
4. **Starts** (Autopilot) the next To do task, in your order, when its dependencies are done, fewer tasks
   than **Tasks at once** (up to N at once) are running, and the agent's usage is below **Don't start above**
   (90 % by default, both in ⚙ Config). Tasks that are blocked or wait for you still count as running, so new
   work does not pile up while old work waits for you.

## Asking to merge

`swfactory task merge <task>` records your request and returns at once; the engine merges when CI and the
review gates pass, starting the board if it is stopped. The request is for the work the task has now: it
is dropped if you request changes, or if only you can go on (CI failed, the pull request was closed, new
code scanning alerts, the review of what came in found problems). `swfactory status` and the board data
list the pending requests. Pause does not hold a merge you asked for.

## What the engine never does

Approve or reject designs, approve sensitive files, unblock or recover a task, answer an agent,
start a designer, or start anything that is not in To do. It never forces a push and never bypasses CI
or review gates. When a task needs a human decision, its card says so, as always.

If an action fails, it is tried again after 1, 5 and 15 minutes. Then the task is set aside and its
card shows **Stopped** with the reason (e.g. "The pilot could not start it: …") until you act.
`swfactory pilot retry <task>` clears that task's hold; a merge you asked for is
dropped, so ask again. Pressing **Resume** clears all of them; changing the mode keeps set-aside tasks
visible. For a merge, the tries and the hold stay while the task only moves between the steps of
merging (CI running, review of what came in, ready to merge…); they end when something else happens to
it, such as a failed CI or requested changes.

## Turning it on and off

Use the mode pill (and the **Pause / Resume** button beside it) in the board's header, or the CLI:

```
swfactory pilot mode autopilot --confirm [--max N]  # starts the board (Autopilot starts paused until you resume)
swfactory pilot pause                            # nothing new starts or merges; running agents keep working
swfactory pilot continue                         # on again (starts the board if stopped; if it starts it, Autopilot starts paused)
swfactory pilot mode copilot                     # back to you
swfactory pilot status                           # what it is doing, what comes next, its last decisions
```

The engine lives in the board's process: **if the board is stopped, nothing happens**, and
`pilot status` says so. The board never stops by itself;
`swfactory board stop` stops both.

Autopilot needs to know which agent starts the tasks: choose it in the board's ⚙ Config (this computer), or set
`[agents] lead` in `.factory/config.toml`. **Tasks at once** comes from `[pilot] max_running`, which
`/factory-init` proposes from your machine; `--max` or ⚙ Config changes it for this machine only, as
does **Don't start above** (the quota threshold).

## Where to see what it did

- `swfactory pilot status`, and the line `Pilot: …` in `swfactory status`.
- Each task's History says "by the pilot" for what the engine did.
- `.factory/state/pilot-log.jsonl` keeps its decisions (the last 500 to 1,000), with secrets masked.

---

← [Previous: The board](board.md) · [Back to the guide](../guide.md) ·
[Next: What lives in your repository](repository.md) →
