# Merging a quick change

1. Open the PR as for **PR** (`git push -u origin <branch>`, then `gh pr create --base <base> --fill`).
2. If `git fetch origin` shows commits the branch lacks (`git rev-list --count HEAD..origin/<base>`),
    `git merge origin/<base>`, run step 4 again and push: its green checks were for the old base.
3. Wait for the PR's checks (`gh pr checks <number> --watch`, at most about 30 minutes) and stop,
    leaving the PR open, if any fails or they are still running.
4. Finish the record (step 8 of the skill), then merge with `gh pr merge <number>` using the repository's merge method (add the flag only if
    `gh` asks for one), then `git switch <base>`, `swfactory sync --json` and delete the local
    branch (`git branch -D <branch>`, since a squash merge makes `-d` refuse) and the remote one
    (`git push origin --delete <branch>`, if it still exists).
