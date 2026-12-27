# Pilot mode

With Pilot on, swfactory starts the tasks in your To do list by itself, one after another, and keeps
every decision that is yours with you. No AI decides anything here: Pilot follows fixed rules.

## Modes

| Mode | Who does what |
|---|---|
| Copilot (default) | You start tasks and merge them. |
| Pilot | Pilot starts To do tasks, resumes tasks after a usage limit and opens their pull requests. You merge. |
| Autopilot | Not available yet. |

## What Pilot does

At most one thing at a time, checking every 30 seconds:

1. **Resumes** a task stopped by a usage limit once the limit has reset (the same agent session).
2. **Publishes** a finished task: pushes it and opens its pull request. It never merges.
3. **Starts** the next To do task, in your order, when its dependencies are done, fewer tasks than
   "up to N at once" are running, and the agent's usage is below the quota threshold (90 % by
   default). Tasks that are blocked or wait for you still count as running, so new work does not pile
   up while old work waits for you.

## What Pilot never does

Approve or reject designs, approve sensitive files, unblock or recover a task, answer an agent,
start a designer, merge, or start anything that is not in To do. When a task needs one of these, its
card says so, as always.

If an action fails, Pilot tries again after 1, 5 and 15 minutes. Then it sets the task aside and its
card says "The pilot could not start it: …" until you act. Changing the mode or pressing Continue
clears these failures.

## Turning it on and off

Use the **Execution mode** button in the board's header or the CLI:

```
swfactory pilot mode pilot [--max N]   # on; starts the board in the background
swfactory pilot pause                  # nothing new starts; running agents keep working
swfactory pilot continue               # on again (starts the board if it is stopped)
swfactory pilot mode copilot           # off
swfactory pilot status                 # what it is doing, what comes next, its last decisions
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
