---
name: factory-board
description: Open, close or check the Software Factory board — a live board of the repository in two tabs, Planning (ideas, features and their designs) and Development (the tasks being built, who builds them and how they go). Use for "/factory-board", "open the board" / "abre el tablero", "close the board" / "cierra el tablero", "is the board open?" / "¿está el tablero abierto?", "give me the board URL" / "dame la URL del tablero", or "save a snapshot of the board" / "haz una foto del tablero".
---
<!-- factory-template: skills/factory-board@12 -->

# /factory-board

Reply in the person's language. Use only the `swfactory` commands below, with `--json`, and
read each answer. On its own the board only records facts it sees (merges, deploys); nothing here
needs confirmation. The person's own clicks on the page go through the same commands the skills
use, so you never repeat them from here: approve a design awaiting approval, keep ideas and start
designing one, group changes, send tasks to To do, start them (which provider implements and
which reviews, like `/factory-build`), merge a finished task, and approve a sensitive category with a note (the board offers only the categories the task touches, with their files; an approval ends when one of those files changes).
Changing or rejecting a design is told to its designer (`/factory-design`); recovering, resuming,
unblocking or publishing a task is `/factory-status`.

- **Open** (the default for `/factory-board` with nothing else): `swfactory board open --json`. It
  starts the board in the background if needed and opens it in Orca's browser tab, or else in
  the system browser. Give the person the `url` from the answer (usually
  `http://127.0.0.1:8765/`; another port if that one is busy): it works in any browser on this
  machine. Mention any warning.
- **Close**: `swfactory board stop --json`. The board never stops by itself. The Autopilot runs
  inside it: if `swfactory pilot status --json` says the mode is `autopilot`, first tell the person
  that it stops with the board (no task starts or merges until the board is opened again) and close
  only if they confirm.
- **Status / URL**: `swfactory board status --json` → whether it is running, its `url` and since when.
- **Snapshot** (a single HTML file to keep or share): `swfactory board snapshot <file.html> --json`.

What the person sees, in two tabs:
- **Planning**: their ideas (cards with a title and a short text; a click opens the full text, to
  design, edit or dismiss it), then every change as a feature,
  grouped by the person's groups, with its phase (in design, awaiting approval, approved, in
  development, done), a summary, its design to read, and its tasks with who builds them. From here
  they approve designs and send tasks to To do.
- **Development**: the columns *To do*, *In progress*, *In review* (ready to merge first, then
  reviewing) and *Done* (merged this week). Each card shows its ID, title, one state word (red when
  it is stopped and needs the person), a short cause when useful and at most one button. Click a card
  for its details, history, agents and pull request.
It refreshes itself every few seconds while visible, and once a minute records the tasks whose work
was merged.

If it fails to start (`board_not_started`, `board_port_busy`), report the
message: the log is `.factory/state/board.log`. Notes and pauses are `/factory-status`, not the
board.
