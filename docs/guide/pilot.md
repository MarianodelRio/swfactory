# Pilot mode

With Pilot on, swfactory starts the tasks in your To do list by itself, one after another, and keeps
every decision that is yours with you. No AI decides anything here: Pilot follows fixed rules.

## Modes

| Mode | Who does what |
|---|---|
| Copilot (default) | You start tasks and merge them. |
| Pilot | Pilot starts To do tasks, resumes tasks after a usage limit, opens pull requests, and relaunches one automatic CI fix when enabled. You merge. |
| Autopilot | Everything in Pilot, and it merges finished tasks too, one at a time, when CI and the reviews pass. |

## What Pilot does

At most one thing at a time, checking every 30 seconds:

1. **Resumes** a task stopped by a usage limit once the limit has reset (the same agent session).
2. **Merges** (Autopilot only) the finished task published first, when no other merge is running,
   through the same merge as yours: the base branch is merged in and re-tested, CI must be green on
   that exact commit, code that came in unreviewed is reviewed first, and `[git] code_scanning` applies.
3. **Publishes** (Pilot only) a finished `pr` task: pushes it and opens its pull request. It never merges.
4. **Fixes CI** when a task's CI failed and nobody is working on it: it relaunches the same agent with
   the failing log, once per task (`[git] ci_fix = "once"`, the default; `"off"` turns it off), when
   there is a free slot and quota. If CI fails again, the task waits for you.
5. **Starts** the next To do task, in your order, when its dependencies are done, fewer tasks than
   "up to N at once" are running, and the agent's usage is below the quota threshold (90 % by
   default). Tasks that are blocked or wait for you still count as running, so new work does not pile
   up while old work waits for you.

## What Pilot never does

Approve or reject designs, approve sensitive files, unblock or recover a task, answer an agent,
start a designer, merge in Pilot mode, or start anything that is not in To do. Even in Autopilot,
it never approves designs or categories, never forces a push, and never bypasses CI or review
gates. When a task needs a human decision, its card says so, as always.

If an action fails, Pilot tries again after 1, 5 and 15 minutes. Then it sets the task aside and its
card says "The pilot could not start it: …" until you act, with the buttons it had before and
**Retry** (`swfactory pilot retry <task>`), which clears that task's hold. Pressing Continue clears
all of them; changing the mode keeps set-aside tasks visible. For a merge, the tries and the hold stay
while the task only moves between the steps of merging (CI running, review of what came in, ready to
merge…); they end when something else happens to it, such as a failed CI or requested changes.

## Turning it on and off

Use the **Execution mode** button in the board's header or the CLI:

```
swfactory pilot mode pilot [--max N]             # on; starts the board in the background
swfactory pilot mode autopilot --confirm [--max N]  # also merges when CI and reviews pass
swfactory pilot pause                            # nothing new starts or merges; running agents keep working
swfactory pilot continue                         # on again (starts the board if it is stopped)
swfactory pilot mode copilot                     # off
swfactory pilot status                           # what it is doing, what comes next, its last decisions
```

Pilot lives in the board's process: **if the board is stopped, Pilot does nothing**, and
`pilot status` says so. While Pilot is on, the board does not stop by itself when nobody looks at
it. `swfactory board stop` stops both.

Pilot needs to know which agent starts the tasks: `[agents] lead` in `.factory/config.toml`. "Up to N
at once" comes from `[pilot] max_running`, which `/factory-init` proposes from your machine; `--max`
changes it for this machine only.

## Where to see what it did

- `swfactory pilot status`, and the line `Pilot: …` in `swfactory status`.
- Each task's History says "by the pilot" for what Pilot did.
- `.factory/state/pilot-log.jsonl` keeps its decisions (the last 500 to 1,000), with secrets masked.

---

← [Previous: The board](board.md) · [Back to the guide](../guide.md) ·
[Next: What lives in your repository](repository.md) →
