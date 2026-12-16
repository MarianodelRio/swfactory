# What lives in your repository

The files swfactory adds to a repository, what each one is for, and which are committed.

```text
your-repo/
├── AGENTS.md                      # short index for agents: commands, critical rules, where things are
├── CLAUDE.md                      # just "@AGENTS.md"
├── .claude/
│   ├── skills/factory-*/          # the skills for Claude Code
│   └── settings.json              # asks before approve/reject
├── .agents/skills/factory-*/      # the same skills for Codex and Antigravity
├── .codex/rules/factory.rules     # asks before approve/reject in Codex
├── .agents/hooks.json             # asks before approve/reject in Antigravity (your own hooks stay)
├── docs/
│   ├── index.md                   # the index of docs/
│   ├── product.md                 # what the product is and does
│   ├── architecture.md            # structure, flows, integrations
│   ├── conventions.md             # how code is written here, plus "Known pitfalls"
│   ├── working-agreements.md      # rules you accepted, one line each with date and origin
│   └── decisions/                 # ADRs (index.md + NNNN-title.md)
└── .factory/
    ├── config.toml                # checks, reviews, PR policy (committed)
    ├── changes/CHG-1-<slug>/      # design.md, approval.json, tasks.yaml (committed)
    └── state/                     # task state, evidence, backups (local, git-ignored)
```

Everything is Markdown, YAML, JSON or TOML: you can open and read any of it. The task state is
shared by every workspace of the clone, because it lives in the main checkout.

---

← [Previous: The board](board.md) · [Back to the guide](../guide.md) ·
[Next: Configuration](configuration.md) →
