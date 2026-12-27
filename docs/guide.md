# swfactory — user guide

This guide explains what swfactory does and how to use it, from the point of view of the person
working with it, in short pages you can read on their own. The [README](../README.md) has the short
version; read the pages in order the first time, or jump to the question you have.

1. [Getting started](guide/getting-started.md) — what do I need, how do I install and upgrade,
   what are the commands for my first change, and which skills exist?
2. [Concepts](guide/concepts.md) — what is swfactory, what are changes, tasks, evidence and
   reviews, who does what, and what does each task state mean?
3. [Preparing a repository](guide/init.md) — what does `/factory-init` analyze, propose and write?
4. [Designing a change](guide/design.md) — how is a change designed, approved, rejected or changed
   with `/factory-design`?
5. [Building a task](guide/build.md) — what happens with `/factory-build`, from launch to verify,
   reviews, memory, finish and publish, and when to use `/factory-quick` instead?
6. [Following the work](guide/status.md) — how do I follow tasks, sync, leave notes, pause, recover,
   and use `/factory-help`, `/factory-improve`, `/factory-swarm` and `/factory-deploy`?
7. [The board](guide/board.md) — what does the live board show and what do its buttons do?
8. [Pilot mode](guide/pilot.md) — how does `swfactory pilot` start, resume, and publish tasks on its own?
9. [What lives in your repository](guide/repository.md) — which files does swfactory add, and
   which are committed?
10. [Configuration](guide/configuration.md) — what can I set in `.factory/config.toml`?
11. [Safety rules](guide/safety.md) — what does swfactory never do without me?
12. [When something goes wrong](guide/troubleshooting.md) — what does this error mean and what do
    I do?
13. [Current limits](guide/limits.md) — what is not supported yet?

For contributors and advanced users, [internals](internals/index.md) describes the contracts behind
reviews, verification and measurement.
