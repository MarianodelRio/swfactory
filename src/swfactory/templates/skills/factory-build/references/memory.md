# Updating memory when closing a task

| Question | Destination |
|---|---|
| A lasting decision? | New ADR in the decisions folder (`adr.dir`), or one superseding another |
| A correction by the person or a reviewer that will recur? | Working agreement |
| A repo pitfall? | "Known pitfalls" in `docs/conventions.md` |
| Structure, a flow or an integration changed? | `docs/architecture.md` |
| Visible product or scope changed? | `docs/product.md` |
| Commands or critical rules changed? | `AGENTS.md` |

`task show --full` has `adr`, `language` and `memory_policy` (it may add package docs as
destinations; a lesson outside the product scope is not reverted for that alone).

1. Edit or extend what exists; do not duplicate. A new entry that clashes with an old one proposes
   replacing it.
2. Minimal, with its reason and origin; one destination per entry, none if none fits.
3. ADRs are for technologies, architecture patterns, public contracts, data models and security or
   performance trade-offs. Follow the existing records (`adr.filename_regex`: format, numbering,
   index, `adr.superseded_marker`) and any repository rule in its decisions index or
   conventions; only with none, use `adr-template.md`, take the next number, add it to the
   folder's index.md, and keep an accepted ADR immutable except its `Status` line (a changed
   decision is a new ADR that supersedes it, with the old one only saying `superseded by NNNN`).
4. Working agreements are one line with date and origin. Propose them and
   save them only if the person accepts.
5. Prefer summarizing a document that grows too much (`AGENTS.md` stays within 120 lines).
6. Write in the configured language (the template's `Status:` line stays as it is), on the task
   branch, listed in the PR.
