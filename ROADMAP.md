# Roadmap

Themes, not promises: no dates, and the order is intent. Last reviewed: 2026-12-30.
Each theme links to its issue; 👍 it or comment there. "help wanted" marks themes where a contribution is welcome.

## Now
- **[Early testers for 4.4](https://github.com/MarianodelRio/swfactory/discussions/683)** — try it on your repo; I help you set it up and fix what you hit first.
- **[More coding agents](https://github.com/MarianodelRio/swfactory/issues/3)** — OpenCode, GitHub Copilot CLI, Grok Build, then Pi; [vote for the next one](https://github.com/MarianodelRio/swfactory/discussions/687). (help wanted)
- **[Faster, cheaper, more reliable](https://github.com/MarianodelRio/swfactory/issues/9)** — less verify time and lead context, measured on real tasks.

## Next
- **[The Factory director](https://github.com/MarianodelRio/swfactory/discussions/684)** — one agent that runs the factory and answers why, and one place to talk to every agent. An open idea: tell us what you think.
- **[Windows, macOS and other terminals](https://github.com/MarianodelRio/swfactory/issues/17)** — try them for real and fix what comes up; [WezTerm](https://github.com/MarianodelRio/swfactory/issues/706) and [kitty](https://github.com/MarianodelRio/swfactory/issues/707) as terminal hosts. (help wanted)
- **[The factory on a remote machine](https://github.com/MarianodelRio/swfactory/discussions/685)** — a [guide with tmux and an SSH tunnel](https://github.com/MarianodelRio/swfactory/issues/705) first, then phone notifications and remote board access if people need them.
- **[Easier install](https://github.com/MarianodelRio/swfactory/issues/4)** — as a Claude Code plugin and through skills directories.

## Later
- **[GitHub Issues in the loop](https://github.com/MarianodelRio/swfactory/issues/216)** — seed designs from issues and file issues for out-of-scope findings (saving them as board ideas has shipped).
- **[Run in CI](https://github.com/MarianodelRio/swfactory/issues/8)** — check evidence and reviews on pull requests.
- **[Detect weakened tests](https://github.com/MarianodelRio/swfactory/issues/217)** — notice when an agent softens an assertion to make a test pass.
- **[Work in teams](https://github.com/MarianodelRio/swfactory/discussions/686)** — more than one person on a repository; an open discussion.

New here? The [good first issues](https://github.com/MarianodelRio/swfactory/issues/696) are a good place to start.

## Not planned
- Running or sandboxing agents (the agents and the environment do that).
- Editor or IDE extensions (more terminal hosts instead: WezTerm, kitty).
- Deploying to production (swfactory only checks readiness and hands over).
- A hosted service or telemetry.

## How to influence it
- 👍 the issue of a theme you want sooner; missing something? open a discussion in Ideas.
- Want to build one? Comment on its issue first.
- Reviewed at each minor release; shipped themes move to the CHANGELOG.
