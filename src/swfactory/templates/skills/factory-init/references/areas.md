# Investigating the repository

Fan out with the `factory-swarm` skill, one worker per area (`swfactory install-skill` installs it
with `/factory-init`). If it is missing, apply its rules from here, which are enough.

## Every brief

The `factory-swarm` rules apply. Add the repo's path and the relevant parts of
`swfactory doctor --json --full` (pasted, so they are not rediscovered), and which area covers what.
Never read secrets' values (`.env`, keys): their names and where they are used are enough.

## Running commands

Only when reading is not enough, for example to learn what a target really does or how long the
suite takes. Create a throwaway Git worktree for it outside the checkout (`swfactory-probe-<area>`, from the
base branch), give the worker its path and remove it afterwards. Commands run only there: never in the
main checkout, never a deploy, a publish or anything against a shared or production system. A
service may be started only after telling the person why; check first whether it is already
running, and stop only what you started.

You check every load-bearing fact yourself before it backs a question or a change: a report is
evidence, not a verdict. Name what stayed unknown.

## 1. Stack and commands

From `stack`, `projects`, `commands`, `checks`, `setup_hint`: the packages of a monorepo, what each Make target,
script or recipe really runs, which of them are the test, lint, typecheck and build of each
package, and from which folder each runs. Which need an install step first (note `setup_hint`, if
present, suggests the root lockfile's install command when `[workspace] setup` is unset), and which the check
runner cannot run (it uses no shell: no `cd …`, `&&`, pipes or redirections). Compare `checks` with
what `ci_jobs` run; prefer CI's invocation (runner, flags, folder) and say where they differ.

## 2. Tests, services and isolation

Test markers or suites that need a database or another service; `compose`, `worktree_hooks` and
what `orca.yaml` runs; whether each worktree gets its own database, port and dependencies; what a
fresh worktree lacks (untracked files, installed packages); how big and slow the suite is, and
tests that cannot run twice at once.

Look for fixed ports and shared services, reporting file, line and key **names** (never `.env*`
values):
- Compose files: `ports:` with a literal host port, `container_name:`, volume or network `name:` or
  `external:`.
- `.env*`, `.env.example`, `workspace.copy`: key names such as `PORT`, `*_PORT`, `DATABASE_URL`,
  `*_DB*`, `REDIS_URL`, `*_URL` with `localhost`.
- Python / Ruby: fixed `DATABASES[...]["NAME"]` or `TEST`, `database.yml`, `alembic.ini`,
  `conftest.py` URLs or ports.
- Node: `.listen(N)`, `server.port`, Playwright `webServer`/`baseURL`/`reuseExistingServer`,
  jest/vitest setup.
- CI `services:` that checks need (also cross-referenced with area 3).

## 3. CI

From `ci_jobs`, reading the workflows: what each job runs and how long it takes, which triggers and
path filters decide whether it runs on a pull request, what it gates, what runs only in CI and
could not run locally, and content gates (forbidden terms, secret scans, licence or title checks)
with the script and the rule behind each.

## 4. GitHub and integration

From `github` (null: say why and read what you can from the repo and its history): visibility,
default branch, rules and required checks, allowed merge methods, whether merged branches are
deleted. Who merges and how, branch names, PR title and commit message style in recent history,
and what deploys a merge.

## 5. Docs, conventions and rules

From `instructions` and `detected_adr_location`: the language of commits, PRs and docs; written
conventions; where decisions are recorded; rules that need a person's approval (migrations,
public interfaces, infrastructure…) with the paths they cover; data that must never reach the repo
and the rule that says so; the environments and how each is deployed.

## 6. Existing setup

What another workflow left (`instructions.migrate`). On a re-run: the current `.factory/config.toml`,
`config` and `obsolete` from `swfactory init --plan --json` (it changes nothing), `warnings`, files
the team customized, and workarounds in the repo added for swfactory's limits.
