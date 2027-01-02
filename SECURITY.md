# Security policy

## Reporting a vulnerability

Report privately through GitHub: the repository's Security tab, then "Report a vulnerability"
(<https://github.com/MarianodelRio/swfactory/security/advisories/new>). Please do not open a
public issue.

swfactory is a one-person project. I aim to acknowledge a report within about 7 days and to fix it
or share a plan within about 30. This is best effort. I credit reporters unless they decline.

## Supported versions

Only the latest release on PyPI.

## In scope

- Secrets written unmasked to `.factory/` state, evidence or output.
- Bypassing an approval gate.
- Command injection: task, branch or file content reaching git, gh, orca or a shell as more than
  an argument.
- Codex approval rules, Antigravity's approval hook, or Grok's global hook file
  (`~/.grok/hooks/swfactory.json`), written broader than documented.
- Prompt-injection paths where repository or task content makes a shipped skill take an
  unapproved privileged action.
- The local board accepting actions from another origin, or without its token.

## Out of scope

- An agent doing what the person's own permissions allow.
- Vulnerabilities in Claude Code, Codex, Antigravity, Grok Build, Orca, git or gh themselves.
- Attacks that need a malicious local user with write access.
