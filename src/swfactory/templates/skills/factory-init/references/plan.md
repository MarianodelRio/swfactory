# Other items of an init plan

- **`migrate`** (instruction files, skills, agents and commands of other setups, trackers, a
  `docs/README.md` index): read each and propose, item by item: keep it, move what is worth keeping
  into `AGENTS.md` or `docs/` and delete it, or delete it. For a tracker, summarize its pending work
  and offer each item as a later `/factory-design`. `docs/README.md` becomes `docs/index.md`.
- **`detected_adr_location`** (id `docs.adr`): a guess. Read a couple of records, show the folder and
  proposed `[docs.adr]` keys; they confirm, or `--exclude docs.adr`.
- **`agent_settings`** (id `agent-settings`): the files that get decision 13's values; if they said
  no, exclude the id.
- **`workspaces`** (ids `workspace:<task>`): live tasks with older Factory skills; apply updates and
  commits only those files, and leaves alone one with uncommitted changes to them.
- **Re-run**: `config` (keys added or moved) and `obsolete` (workarounds no longer needed: propose
  removing each; the CLI rewrites none).
- **More deletions**: the CLI proposes only safe ones. For each other one the person accepts, plan
  again with `--delete <path> --reason "<why>"` (a whole skills, agents or tracker folder is fine).
  Never code, tests, CI, secrets, decisions, working agreements or anything of unclear purpose.
