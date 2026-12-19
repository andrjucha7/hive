# How a hive round flows

```mermaid
flowchart TD
    H([Human]) <-->|plans the round, answers questions| Q[Queen<br/>main checkout]
    Q -->|hive spawn + brief| W1[Worker S1<br/>worktree hive/S1]
    Q -->|hive spawn + brief| W2[Worker S2<br/>worktree hive/S2]
    Q -->|hive spawn + brief| W3[Worker S3<br/>worktree hive/S3]
    W1 -->|hive ask| Q
    W1 -->|tests green: hive done| G1[Guard S1<br/>same worktree]
    G1 -->|rebase, review, preview,<br/>browser screenshots| PR1[Pull request<br/>with full report]
    PR1 -->|fast lane| F{hive merge:<br/>checks pass?}
    F -->|yes: squash-merge, one line to the human| WA[Watcher]
    F -->|no| R[Short report]
    PR1 -->|full lane| R
    R -->|hive report: ~25 lines + preview URL| H
    H -->|"S1 ok"| M{Human merges<br/>on GitHub}
    H -->|"S1 bug: …"| W1
    M --> WA
    WA -->|merged| Q
    WA -->|rebase the next PR to merge; guard only on conflict or red tests| G2[Guard S2]
    Q -->|hive cleanup, start what waited| W2
```

## Gates

| Gate | Enforced by | What it stops |
|---|---|---|
| Tests must pass | `hive done` runs `[commands] test` itself and refuses while it is red (decision H-1); the Claude stop hook is an extra layer | A slice finishing red, or pushed with untracked files the tests saw (after `max_red_stops` red stops it may stop and the queen reports it) |
| Hive pushes, agents commit | `hive done` pushes the tested commit and opens or updates the PR; per-worktree git hooks: `commit-msg` (empty message, no AI signature), `pre-push` (only hive's own pushes) | Commit messages, AI signatures, pushes by an agent; `hive merge` only merges the commit hive tested and pushed |
| No merge, no stray pushes | `hive hook pretool` on every Bash call | `gh pr merge`, `hive merge` in workers and guards, pushes to any branch but the slice's own, repo/secret/ruleset changes, `git add -A`, force pushes |
| Secret files | `secret_paths` denied to the Read tool, `[[never]]` regexes | Any session reading or copying credentials |
| Human sign-off | The queen's report before every full-lane merge | UI, high-risk or product changes that nobody tried on a preview |
| Fast-lane checks | `hive merge` | A merge without a second-model review, with UI or high-risk files, red CI, open H/M findings or a conflict |
| No overlap | `hive spawn --files` | Two open slices that change the same files |
| Capacity | `cap` (workers, default 10), `guard_cap` (guards, default 10), lanes, dependencies, usage floor | Too many stacks at once, two schema changes in parallel, running out of agent usage mid-slice |
