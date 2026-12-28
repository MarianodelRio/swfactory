# Session format fixtures

These are synthetic, anonymized reproductions of shapes inspected read-only in
licitaBot CHG-12.2 on 2026-11-03. No original prompts, paths, ids or outputs are copied.
The Codex child repeats parent calls and usage before its creation time; its cwd is
outside the task workspace. A script-completed text block does not supply a command
exit code. The nested execution envelope is a separately supported result shape.

`antigravity-transcript_full.jsonl` and `antigravity-transcript.jsonl` are invented, in the shape of the
files Antigravity writes under `.system_generated/logs/` (copy each as `transcript_full.jsonl` /
`transcript.jsonl` beside a run's transcript): `PLANNER_RESPONSE` rows carry the model, the token counts
and the tool calls; the `GENERIC` rows after one are the results of its calls, in order, with an
`exit_code` for commands. The short transcript has its tool arguments cut (`truncated_fields`).

`antigravity-ask.json` holds synthetic Antigravity `PreToolUse` / `PostToolUse` (`ask_question`),
`Title`, and transcript turn payloads matching `agy`'s hook and transcript schemas.
