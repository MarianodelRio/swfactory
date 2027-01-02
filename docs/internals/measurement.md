# Measurement internals

How external sessions are attributed to tasks and how `improve extract` counts calls, usage and
cost. For contributors and advanced users; the user-facing view is in
[Improving swfactory itself](../guide/status.md#improving-swfactory-itself-factory-improve).

## Measurement and session attribution

A task's sessions are the ones its run records point to and the ones found in its workspace. Older
versions could also register an external session on the task (`sessions` in its record, with a role of
lead, review, validation or subagent and optional parent); `improve extract` still reads those.
Task ownership is never inferred from proximity in time. Historical cwd discovery remains partial.

`improve extract` separates raw records, unique calls, duplicate records and known/unknown/
pending outcomes. `sources` identifies the files behind the numbers; their file paths come only
with `--full` (compact keeps id, role, attribution, `continues` and the times). Codex usage is selected
per session from SQLite (opened read-only) or its last cumulative rollout snapshot; missing
rows no longer discard other session usage. Child usage/cost is listed separately where its
scope may overlap the parent. These reported totals are not a complete billing measurement.
Lifecycle counts distinguish attempts, recovery events, unblocks and recorded review results.

### Windows, roles and continued sessions

`improve extract --since` selects tasks whose first event or first attempt is in the window
(naive timestamps are parsed as UTC unless an offset is given, and `--json` echoes the resolved UTC
`window`), and lists the main checkout's Claude, Codex, Antigravity and Grok sessions under `repo`. `--all`
selects every recorded task and its full event span for `repo`. A task session's `role` is the registered one
(`attribution: registered`), else the role of the run record that launched it (`run_record`, for every
provider); otherwise `review` when it started during a review run, `lead` when
during an attempt (`time_window`), else `unknown`; a subagent takes its parent's attribution. Claude
sessions that start with the same first message ids are one conversation resumed: the later one is
marked `continues`, its copied calls and usage are not counted again, and the highest-cost entry
in the chain (tie-break: latest end) counts so a continuation with missing or lower cost never drops
its predecessor's total (a non-zero lower cost also emits a coverage gap). `swfactory_errors` is read from Claude,
Antigravity and Grok transcripts; Codex has none yet. A tool result that covers a command line with several
different swfactory commands is counted under `swfactory_errors_ambiguous` (key: their names joined
by ` | `), not under the first one. With `--tasks` and no `--since`, `repo` covers from the first to
the last event of those tasks. `verifies` lists each task's `task verify` runs (with `seconds`,
`exit_code`, `timed_out`), the ids of the results it `reused` and its `status`, and
`durations` the attempts and review runs, in seconds. `improve audit --installed` is not
session data: it compares the installed skills with this swfactory's templates. A value a
transcript does not give is `null`, never `0`.

### Antigravity sessions

Antigravity keeps no session index swfactory can match by folder, so `evidence.antigravity` is built from
the run records in `<state>/runs/` (provider `antigravity`): each one's `transcript_path`, or the
`transcript_full.jsonl` beside it, which keeps the tool arguments the short one cuts (the gap says so when
only the short one exists). `PLANNER_RESPONSE` rows give the model, `input_tokens`, `cache_read_tokens`,
`output_tokens` (summed per response) and the tool calls; the `GENERIC` rows after one are their results in
order, and the `exit_code` of a command decides its outcome (no code: `unknown`). `subagents` counts
`invoke_subagent` calls. A run with no transcript, or one that cannot be read, is a coverage gap and no
session, never a zero.

### Grok sessions

Grok keeps one folder per workspace under `~/.grok/sessions/` (or `$GROK_HOME/sessions/`): the folder
name is the workspace path URL-encoded, and inside it the session id is the run record's `session_id`.
`evidence.grok` is built from the run records in `<state>/runs/` (provider `grok`). The transcript is
`updates.jsonl`: a `user_message_chunk` is the prompt, a `tool_call` names the tool, and a later
`tool_call_update` with a `status` is that call's result (matched by `toolCallId`). A command is
`run_terminal_command`; its `exit_code` decides the outcome (no code: `unknown`). Tokens come from the
sibling `usage.json`: `inputTokens` (cached tokens included), `cachedReadTokens`, `cacheCreationTokens`
and `outputTokens`, summed across the task's runs. A run with no session id, or a session that cannot
be read, is a coverage gap and no session, never a zero. A session with no token fields is still a
session, and the gap says the tokens are missing.

---

← [Previous: Verification internals](verification.md) · [Back to internals](index.md)
