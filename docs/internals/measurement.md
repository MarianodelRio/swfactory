# Measurement internals

How external sessions are attributed to tasks and how `improve extract` counts calls, usage and
cost. For contributors and advanced users; the user-facing view is in
[Improving swfactory itself](../guide/status.md#improving-swfactory-itself-factory-improve).

## Measurement and session attribution

`task session-attach <task> --provider codex --session <id> --role validation` associates an
external session with its task even outside the workspace. Roles are lead, review, validation
and subagent; `--parent <id>` records known lineage. Register provider ids when available;
never infer task ownership from proximity in time. Historical cwd discovery remains partial.

`improve extract` now separates raw records, unique calls, duplicate records and known/unknown/
pending outcomes. `sources` identifies the files behind the numbers. Codex usage is selected
per session from SQLite (opened read-only) or its last cumulative rollout snapshot; missing
rows no longer discard other session usage. Child usage/cost is listed separately where its
scope may overlap the parent. These reported totals are not a complete billing measurement.
Lifecycle counts distinguish attempts, recovery events, unblocks and recorded review results.

---

← [Previous: Verification internals](verification.md) · [Back to internals](index.md)
