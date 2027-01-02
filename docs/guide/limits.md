# Current limits

What swfactory cannot do, and the assumptions it works under.

- **Codex approval rule.** It only loads if you trust the project in Codex.
- **The board's subagent details read internal files** of Claude Code and Codex, which may change
  between versions. Codex subagents are shown only if Codex records them the way swfactory expects.
  Agent states come from hooks swfactory gives each agent it starts (Claude `--settings`, Codex
  `-c hooks.*` with `--dangerously-bypass-hook-trust`); an agent you start yourself has none. Codex
  replaces your own hooks for the same event in those launches. It has no notification event: it shows *waiting for you* only for permission requests.
- **What an agent says it needs from you.** *Asks you* comes from the agent's question tool when its hook reports it
  (Claude Code's `AskUserQuestion`, Codex's `request_user_input`, and Antigravity's `ask_question`, through the permission
  or pre-tool hook; where the hook does not fire for them, the question is found by its words) and, for every provider,
  from the last message of a turn: its last paragraph
  (or the one before a list of options) has a question mark. That is a heuristic that errs towards warning: a rhetorical
  question can raise it and a question without a question mark can be missed. For Antigravity, `ask_question` is reported
  via `PreToolUse` / `PostToolUse` hooks, plain-text questions come from `Stop` (or the run transcript when `Title`
  reports idle first), and *waiting for you* comes from `tool_confirmation_pending`, `agent_state = "waiting"`, or the
  design-approval guard. A reviewer that ends with a question
  is not *asks you*: the review handles it. The same states mark the agent that designs an idea in Planning.
- **Models.** swfactory records the model it asked for, if any. When agents open in Orca, model names
  are resolved with Orca's model catalog, an internal file (recent Orca compresses it with zstd: swfactory decodes
  that on Python 3.14 or newer and otherwise asks `orca agent models`; `swfactory models` warns about an agent it cannot read;
  Grok's models come from `grok models`, with or without Orca); without it, Claude and GPT names are
  completed to their provider's id scheme and any other name is passed as you wrote it.
- **One task per workspace and one lead per task.** In Copilot, `/factory-build` launches several tasks at once,
  but nothing chains them: a task that depends on another starts when you launch it, once the
  other is merged (Autopilot starts dependent tasks once their dependencies are done).
- **Local Orca only.** When Orca is used, remote Orca hosts are refused.
- **MCP server filtering (`[agents] mcp`).** Only Claude Code supports per-session MCP server
  filtering (`--strict-mcp-config --mcp-config`). Codex, Antigravity and Grok have no equivalent flag
  and ignore `[agents] mcp`.

## Antigravity

- Tested for real only on Ubuntu (agy 1.5.32). Windows and macOS are covered by automatic tests only.
- Its usage-limit detection follows the message people report; it has not been seen for real.
- Without Orca, the board reads Antigravity's quota from `agy usage --json` (the Gemini group's 5-hour and weekly windows, in a background cache so a slow or missing `agy` never blocks the board) and Codex's quota from its latest session rollout (so it updates when Codex runs); Claude has no standalone quota source on the board yet and says that quota is shown only when Orca is running.
- On Windows, if you have your own title command for `agy`, the board cannot show that it waits for a
  permission.
- `/factory-improve` reads its sessions only through the run records swfactory keeps of the agents it launched
  (a session you opened by hand is not found), and the board does not read its session folders.
- Only Gemini models are offered for it, although `agy` also lists Claude ones. `models.antigravity.<role>_effort`
  is passed as `agy --effort` (it needs `agy` 1.1.10 or later, and a model for that role). A model id
  that already names an effort (`gemini-4-hydrogen-medium`, as `agy models` lists them) is passed as
  given, and refused next to a different effort. swfactory passes no
  permission mode: yours applies. Its hooks and the folder's trust are given on each launch, so the only
  thing written in `~/.gemini` is the allow rules below, if you confirm them; if you open `agy` by hand it
  asks about the folder once.
- Its terminal commands run in a sandbox that sees only the task's workspace, so `swfactory`, `git commit`
  and `gh` must run outside it (`BypassSandbox: true`); inside it `swfactory` answers `state_unreachable`.
  Both the lead and the reviewer are told so when they start; the reviewer is also told to read diffs
  one file at a time because `agy` cuts long command output. A reviewer saves its report in a folder
  the sandbox can write and swfactory delivers it itself.
- For the agents swfactory launches, a hook also does it when the agent forgets, but only for the
  commands you saved an allow rule for: a command that is only `swfactory …` or `git add`, `git commit`
  or `git switch` then runs outside the sandbox without asking (`/factory-init` offers
  `command(swfactory)`, `command(git add)`, `command(git commit)` and `command(git switch)`;
  `swfactory doctor` lists the missing ones). Without the rule the hook changes nothing: the agent's
  call goes to `agy` as it was sent. Saved rules apply to every repository on the machine, and what those commands run
  (your Git hooks, the checks `swfactory` runs) then runs outside the sandbox too. Anything else, such
  as `git push`, `gh`, chained commands, redirections or (on Windows) single quotes, is left as the agent
  sent it. `swfactory design approve|reject` always asks.
- Its approval guard is the `swfactory-approvals` hook in `.agents/hooks.json`; the file may also hold
  your own hooks, which init leaves as they are.
- Some users report that Google suspended their accounts when using Antigravity through other tools.
  swfactory runs the unmodified `agy` CLI through its supported interfaces and never uses its
  credentials. Read [Google's terms](https://antigravity.google/terms) before you use it.

## Grok

- **Interactive sessions only.** `grok -p` (headless) bills your account's API credits, not your
  subscription, so swfactory never runs it: every Grok agent opens in a terminal.
- **Quota.** `grok usage` does not answer outside Grok's own service, so the board reads the weekly
  percentage and reset time from the newest entry Grok wrote in its local log
  (`logs/unified.jsonl` under `$GROK_HOME` or `~/.grok`), with or without Orca. It updates only when Grok runs; with no entry,
  the board says "Grok quota shows after its next session".
- A usage limit is recognised from the 403 or rate-limit text of a failed turn.
- Its hooks come from one [global file](safety.md), as Grok takes no settings per launch, and MCP is
  not supported yet.
- The full cycle with Grok has not been tested for real yet; it is covered by automatic tests only.

## Codex

- The tokens of Codex's helpers (subagents) are not counted: a helper's session file may repeat the parent's
  counts, so adding it could count them twice. The board's Tokens panel shows each helper as unknown, with that reason.

## Platforms

- Tested for real on Ubuntu with Claude Code. Windows, macOS and Codex are covered by automatic
  tests only (see [Antigravity](#antigravity) and [Grok](#grok) above).
- The Codex and Antigravity `task wait` and long-verify shell waits were not checked with the real
  agents.
- Hooks run through PowerShell for Claude and `cmd.exe` for Codex on Windows. WSL works like Linux.

---

← [Previous: When something goes wrong](troubleshooting.md) · [Back to the guide](../guide.md) ·
[Internals](../internals/index.md) →
