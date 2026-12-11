# Choosing complexity and reviews for each task

`complexity` decides how the lead agent works:

| Complexity | Flow |
|---|---|
| `trivial` | Implement → checks |
| `normal` | Short plan → tests first → implement → checks → review |
| `complex` | Plan with a Planner subagent → small steps with checkpoints → checks → review |

`review` says whether the task needs the review (one, of conformance and quality together):

| Task | `review` |
|---|---|
| Trivial | `false` |
| Anything else | `true` |

The config can force (`always`) or disable (`never`) the review for every task.
