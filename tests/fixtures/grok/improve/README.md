# Grok session fixtures

Synthetic `updates.jsonl` and `usage.json` in the shape of a Grok Build session folder
(`~/.grok/sessions/<url-encoded cwd>/<session id>/`, or `$GROK_HOME/sessions/...`). No original
prompts, paths, ids or outputs are copied.

`updates.jsonl` is JSON-RPC `session/update` lines. `user_message_chunk` is the prompt.
`tool_call` names the tool (`_meta["x.ai/tool"].name`, or `title`) and a `run_terminal_command`
carries `rawInput.command`. A later `tool_call_update` with `status` is that call's result, matched
by `toolCallId`; `rawOutput.exit_code` decides the command outcome and `content` (or
`output_for_prompt`, or `output` as a list of bytes) is the text. A `tool_call_update` without
`status` is progress, not a result. `hook_execution` is ignored. The envelope `timestamp` is unix
seconds.

`usage.json` `session` holds the session totals: `inputTokens` (cached tokens included),
`cachedReadTokens`, `cacheCreationTokens` and `outputTokens`. `modelUsage` names the model and how
many calls it made.
