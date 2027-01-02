# Other items of an init plan

- **`migrate`** (instruction files, skills, agents and commands of other setups, trackers, a
  `docs/README.md` index): read each and propose, item by item: keep it, move what is worth keeping
  into `AGENTS.md` or `docs/` and delete it, or delete it. For a tracker, summarize its pending work
  and offer each item as a later `/factory-design`. `docs/README.md` becomes `docs/index.md`.
- **`detected_adr_location`** (id `docs.adr`): a guess. Read a couple of records, show the folder and
  proposed `[docs.adr]` keys; they confirm, or `--exclude docs.adr`.
- **`agent_settings`** (id `agent-settings`): the files that get decision 14's values; if they said
  no, exclude the id.
- **Antigravity's approval guard**: `.agents/hooks.json` gets one `swfactory-approvals` entry (a
  `PreToolUse` hook that makes it ask before approve/reject), merged into the team's own hooks; an
  invalid file is left as it is and reported. It has no `trust-antigravity` item: swfactory trusts
  the folder per launch.
- **`trust`** (ids `trust-claude`, `trust-codex`, `trust-grok`): the agent's own settings file(s) that will mark
  the main checkout as trusted, so its first launch does not stop at "do you trust this folder?".
  Show the files and the `note` (close that agent's open sessions first: Claude rewrites its file
  while it runs). It is applied only on the confirmation, with a backup next to each file; they may
  `--exclude trust-claude`. Nothing is listed for an agent that is not installed or already trusts.
- **`permissions`** (id `rules-antigravity`): allow rules added to the person's own
  `~/.gemini/antigravity-cli/settings.json` so Antigravity agents commit and run `swfactory` outside
  its sandbox without stopping to ask. Show the file, the `rules` and the `note`: they apply to every repository on the
  machine. Applied only on the confirmation, with a backup; they may `--exclude rules-antigravity`.
- **`workspaces`** (ids `workspace:<task>`): live tasks with older Factory skills; apply updates and
  commits only those files, and leaves alone one with uncommitted changes to them.
- **Re-run**: `config` (keys added or moved) and `obsolete` (workarounds no longer needed: propose
  removing each; the CLI rewrites none).
- **More deletions**: the CLI proposes only safe ones. For each other one the person accepts, plan
  again with `--delete <path> --reason "<why>"` (a whole skills, agents or tracker folder is fine).
  Never code, tests, CI, secrets, decisions, working agreements or anything of unclear purpose.
