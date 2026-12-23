# Editing an approved design

Edit in the main checkout, not a task worktree (`swfactory design` commands refuse a stale copy in a
worktree). Warn the person first: the change goes back to awaiting approval; its tasks in progress or
interrupted become `blocked` (`design_changed`) until it is approved again; `to_merge` and `done`
tasks are not touched. Re-approval keeps task ids: new tasks get new numbers and approved tasks
cannot be removed. Then edit and validate again.
