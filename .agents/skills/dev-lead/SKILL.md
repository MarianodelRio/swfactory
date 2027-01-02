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
- Keep your running notes (status, decisions, what is next) outside the repository or under `.dev/`,
  and update them as you go: after a restart they are how you pick up where you were.
- Run workers in parallel up to what the machine takes; the local run is the touched tests (plus `-m unit` as a fast safety net for shared changes), and
  CI runs the full suite (`docs/maintaining.md` § Running many workers).

## Per piece of work

1. **Research** the code (and real data when you depend on an external behaviour) before you
   propose anything. Use read-only helpers for independent questions.
2. **Issue** (`dev-issue`); **design** (`dev-design`) only when something must be decided.
3. **Assign / Start**: `uv run scripts/dev.py assign <issue> <slug> --brief <file>` + `launch <worktree>`,
   or `uv run scripts/dev.py start <issue|-> <slug> --brief <file> --agent <A> --model <M>` in one
   step (`--no-wait` skips the `[worker] min_free_mb` / `max_load` guard). The brief is short:
   the goal in one sentence, where to look (`file:function`), the design section to follow, what to
   test, what not to touch. One topic per assignment.
4. **Monitor**: `uv run scripts/dev.py reports [--close-done]` shows one line per worker worktree
   (slug, agent, running / report ready / PR # and CI state) and `--close-done` closes Orca terminals
   of read-only workers whose `.dev/report.md` is ready. `read <worktree>` shows what an
   Orca-opened worker is doing; `wait <worktree> [--timeout S]` in the background blocks until it is
   done. Run as many workers as the machine takes (`.dev.local.toml`), one worktree each. Prefer
   workers whose cost the person asked for. Use `--read-only` for Codex research and review workers.
   Codex uses its workspace-write or read-only sandbox with unattended approvals; `[worker] model`
   and `read_only_model` set the respective models.
5. **Review** each report (`docs/maintaining.md` § Reviewing a worker's change): read the whole diff; optionally run `uv run scripts/dev.py review <worktree> --agent <provider>` for a second-provider read-only review into `.dev/review.md`; run `uv run scripts/dev.py check <worktree>` (ruff, mypy, marks, the touched tests and the unit tier in one go); check the
   critical rules of `AGENTS.md`; verify any assumption about an outside system against real data.
   Fix small things yourself or send the worker a precise follow-up.
6. **Pull request**: `uv run scripts/dev.py pr <worktree> --title ... [--body FILE] --assisted-by ...`.
   Without `--body`, it builds the body from `.dev/report.md` following the template: what and why for a user,
   each criterion with its proof, and the worker named.
7. **Land**: `uv run scripts/dev.py queue [--clean] [--detach] <pr>:<worktree>...`. Ready pull
   requests merge as their required checks go green; a branch is updated from `main` only when GitHub
   reports a conflict or both sides changed the same file. One failure stops that pull request only.
   `--detach` logs under `.dev/queue/` and returns; `status` shows the run and its last line. On a
   conflict: `uv run scripts/dev.py rebase <worktree>`, resolve what it reports, run the touched tests
   again, push, queue again. On a red check: read the log, fix, queue again.
8. **Clean**: `uv run scripts/dev.py clean <worktree>` closes the worker and removes the merged
   worktree and branch (`uv run scripts/dev.py status` lists them).

## When the batch is done

Report pull request by pull request: one short paragraph each, about what a user notices. Then
what is left, and what needs the person.
