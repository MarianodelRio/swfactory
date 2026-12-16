# Manual criteria

`swfactory task verify <task> --manual AC-NN --evidence <file> --by <person|agent> --json`.
Never record a secret file.

- If you can check it yourself (the repo's browser tests, a browser tool you have, `orca screenshot`
  and `orca snapshot` in Orca; computer use only without a programmatic way), record it `--by agent`.
- If it needs the person (their eyes, phone, production), ask exactly what to look at and wait;
  never answer for them. Save their answer verbatim with the time (and any screenshot path) in a
  note outside the repo and record it `--by person`.
- A later behavioral commit makes evidence stale. Renew it before the review with `--manual AC-NN
  --refresh --reason "<why it still holds>"` only when those commits cannot affect it; otherwise
  produce it again (ask the person again for theirs).
