# Measurement internals

How external sessions are attributed to tasks and how `improve extract` counts calls, usage and
cost. For contributors and advanced users; the user-facing view is in
[Improving swfactory itself](../guide/status.md#improving-swfactory-itself-factory-improve).

## Measurement and session attribution

`task session-attach <task> --provider codex --session <id> --role validation` associates an
external session with its task even outside the workspace. Roles are lead, review, validation
and subagent; `--parent <id>` records known lineage. Register provider ids when available;
never infer task ownership from proximity in time. Historical cwd discovery remains partial.

`improve extract` separates raw records, unique calls, duplicate records and known/unknown/
pending outcomes. `sources` identifies the files behind the numbers; their file paths come only
with `--full` (compact keeps id, role, attribution, `continues` and the times). Codex usage is selected
per session from SQLite (opened read-only) or its last cumulative rollout snapshot; missing
rows no longer discard other session usage. Child usage/cost is listed separately where its
scope may overlap the parent. These reported totals are not a complete billing measurement.
Lifecycle counts distinguish attempts, recovery events, unblocks and recorded review results.

### Windows, roles and continued sessions

`improve extract --since` selects tasks whose first event or first attempt is in the window, and
lists the main checkout's own sessions under `repo`. A task session's `role` is the registered one
(`attribution: registered`); otherwise `review` when it started during a review run, `lead` when
during an attempt (`time_window`), else `unknown`; a subagent takes its parent's attribution. Claude
sessions that start with the same first message ids are one conversation resumed: the later one is
marked `continues`, its copied calls and usage are not counted again, and only the last one's
cost state is added (it already holds what came before). `swfactory_errors` is read from Claude
transcripts only; Codex has none yet. `verifies` lists each task's `task verify` runs (with `seconds`, `exit_code`, `timed_out`) and
`durations` the attempts and review runs, in seconds. `improve audit --installed` is not
session data: it compares the installed skills with this swfactory's templates. A value a
transcript does not give is `null`, never `0`.

---

← [Previous: Verification internals](verification.md) · [Back to internals](index.md)
