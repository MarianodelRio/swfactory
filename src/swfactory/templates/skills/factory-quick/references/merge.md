# Merging a quick change

1. The PR is already open (step 7 of the skill).
2. If `git -C <path> fetch origin` shows commits the branch lacks
   (`git -C <path> rev-list --count HEAD..origin/<base>`), `git -C <path> merge origin/<base>`,
   run step 4 of the skill again and push: its green checks were for the old base. If the record is
   already finished (no worktree), use `gh pr update-branch <number>` instead, when behind.
3. Wait for the PR's checks (`gh pr checks <number> --watch`, at most about 30 minutes) and stop,
   leaving the PR open, if any fails or they are still running.
4. Finish the record, if not done yet, from the main checkout (step 8 of the skill, which removes the
   worktree and local branch), then merge with `gh pr merge <number>` using the repository's merge method (add the flag
   only if `gh` asks for one), then `swfactory sync --json` and delete the remote branch
   (`git push origin --delete <branch>`, if it still exists).
