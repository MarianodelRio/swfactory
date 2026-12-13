# Improvement: <descriptive name>

<!-- A close variant of templates/design/design.md, without the Tasks YAML block (no CHG-N exists
     yet for this) and with an Evidence and confidence section this kind of finding specifically
     needs. Delete this comment. Headings stay in English; the content is in the
     configured language (`[language] artifacts`). -->

## Context
What happens, in swfactory terms, with file references to the affected skill or module.

## Evidence and confidence
Task ids and counts from `swfactory improve extract` / `swfactory improve audit`, representative
transcript excerpts from the deep-read step, the date range analyzed, what's observed vs.
inferred, and known coverage gaps for this range (missing sessions, Codex fields a `codex-cli`
version didn't have).

## Goal and scope
What this improvement would change. Explicitly out of scope.

## Approach
Design at the level a later `/factory-design` pass needs to take over; alternatives considered.

## Acceptance criteria
- AC-01: Given …, when …, then … — how it would be verified.

## Risks and open questions
Only what's genuinely unresolved.
