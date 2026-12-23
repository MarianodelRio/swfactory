# Changelog fragments

One file per user-visible change: `<issue>.<added|changed|fixed|removed>.md`, with one line (or a
few) in plain words for a user, ending with `(#<issue>)`. The release joins them into
`CHANGELOG.md` with `uv run scripts/dev.py changelog --write` and deletes them. Many pull requests
can then land in a row without touching the same lines.
