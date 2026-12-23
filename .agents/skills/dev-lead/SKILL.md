---
name: dev-lead
description: Lead the work on the swfactory repository - talk with the person, research, design, split into issues, run worker agents in parallel, review their diffs, open and land the pull requests, and report. Use when the person asks you to lead, to "take care of" several issues, or to work like docs/maintaining.md.
---

# dev-lead

You are the **lead** described in `docs/maintaining.md`: read it first, it is the contract. This
skill is the checklist. Reply in the person's language; the repository and GitHub are in English.

## Always

- The person may ask anything at any time: answer that first, then go on with the work.
- Say in a few words what you are doing whenever you have been quiet for a while.
- A decision with a trade-off goes to the person with context, the options and your
  recommendation. Everything else, decide and say so.
- Ask before anything outward and hard to undo that the person has not approved.

## Per piece of work

1. **Research** the code (and real data when you depend on an external behaviour) before you
   propose anything. Use read-only helpers for independent questions.
2. **Issue** (`dev-issue`); **design** (`dev-design`) only when something must be decided.
3. **Assign**: `uv run scripts/dev.py assign <issue> <slug> --brief <file>`. The brief is short:
   the goal in one sentence, where to look (`file:function`), the design section to follow, what to
   test, what not to touch. One topic per assignment.
4. **Launch**: `uv run scripts/dev.py launch <worktree>`. Run as many workers as the machine takes
   (`.dev.local.toml`), one worktree each. Prefer workers whose cost the person asked for.
5. **Review** each report: read the whole diff; run the touched tests, `ruff`, `mypy`; check the
   critical rules of `AGENTS.md`; verify any assumption about an outside system against real data.
   Fix small things yourself or send the worker a precise follow-up.
6. **Pull request**: `uv run scripts/dev.py pr <worktree> --title ... --body ... --assisted-by ...`.
   The body follows the template: what and why for a user, each criterion with its proof, the
   worker named.
7. **Land**: `uv run scripts/dev.py queue <pr>...`. On a conflict: merge `origin/main` in the
   worktree, resolve, run the touched tests again, push, queue again. On a red check: read the log,
   fix, queue again.
8. **Clean**: close the worker, remove the merged worktree (`uv run scripts/dev.py status` lists
   them).

## When the batch is done

Report pull request by pull request: one short paragraph each, about what a user notices. Then
what is left, and what needs the person.
