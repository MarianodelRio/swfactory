# FAQ

Short answers to the questions people ask first. The [user guide](guide.md) has the details.

## Do I need Orca?

No. swfactory creates each task's workspace (a Git worktree with its own branch), opens agents in
your system's terminal (or prints the command for any terminal), and supervises them itself.
[Orca](https://github.com/stablyai/orca) is optional: when installed and running, it shows tasks
as cards in its sidebar, opens agent terminals and the board in its window, and adds account
switching, provider usage in the board header, and its model catalog.

## Is there a UI, or is it all terminal?

Both. The live board (`/factory-board`) opens in Orca or any browser on your machine, on
`127.0.0.1` only. From it you turn ideas into designs, approve them, start tasks with the agents
you choose, see what an agent asks and open its terminal, reject a design, see what needs you, request
changes, and unblock, recover or clean up a task. See [the board](guide/board.md).

## Can it run unattended?

Partly. Once you approve a design and start its tasks, each agent builds, verifies and gets its
work reviewed on its own, and several tasks run in parallel. With **Pilot** mode on, the board
also starts To do tasks, resumes after usage limits, opens pull requests and retries a clear CI
failure once; **Autopilot** also merges finished pull requests when CI and reviews pass. Still, it
always stops at the gates that are yours: a design starts only after your explicit approval,
sensitive files need your approval, and a blocked or asking agent waits for your answer. See
[Pilot mode](guide/pilot.md) and [safety rules](guide/safety.md).

## Does it send my code anywhere?

No. swfactory runs locally and keeps everything in your repository; your code goes only where your
agents and your Git remote already send it.

## Can it merge or deploy by itself?

It never deploys or force-pushes. It merges only when you chose it (`integrate: merge` in the
design or in `.factory/config.toml`, *Merge* in `/factory-quick`, or **Autopilot** mode with
`swfactory pilot mode autopilot --confirm`); otherwise it opens a pull request for you. See
[safety rules](guide/safety.md).

## Does it work on an existing repository?

Yes. `/factory-init` analyses the repository, respects your docs and conventions, and shows one
plan before changing anything, with backups. See [preparing a repository](guide/init.md).

## How much does it cost in tokens?

More than a bare agent session on the same task: designs, verification and independent reviews
take extra turns. That is the trade for evidence; small changes can skip it with `/factory-quick`.

## Which agents can build and review?

Claude Code, Codex and Antigravity, in any combination: for example, Codex builds a task and Claude reviews it
(`/factory-build CHG-1.1 with codex, review claude`). "gemini", "antigravity" and "agy" all name Antigravity.

## How is it different from Spec Kit, OpenSpec or Superpowers?

They focus on writing the spec or on how the agent writes code; swfactory focuses on what happens
between your approval and the merge. See [how it compares](comparison.md).
