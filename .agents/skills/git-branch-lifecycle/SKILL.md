---
name: git-branch-lifecycle
description: Audit working tree cleanliness and create a collision-free feature/fix branch before starting a new iteration.
---

# Git Branch Lifecycle

Stage 1 initialization skill for `bh-grocery-scout` iterations:

## Pre-Flight Invariants
1. **Repository Root**: Confirm execution inside a valid Git working tree (`git rev-parse --is-inside-work-tree`).
2. **Clean Working Tree**: Check `git status --porcelain=v1`. If uncommitted changes exist from a prior task, halt and ask the user whether to commit or stash them before branching.
3. **Zero Pending Operations**: Confirm no rebase, merge, or cherry-pick markers exist in `.git/`.
4. **Graceful Local-First Sync**: If `origin` remote exists, fast-forward local `main` (`git fetch origin --prune && git merge --ff-only origin/main`); if no remote is configured, branch directly from local `main`.

## Branch Naming
- Derive `<prefix>/<slug>` from the task (`feat/...`, `fix/...`, `refactor/...`, `test/...`, `chore/...`), e.g. `feat/phase-1a-vtex-prototype`.
- Never commit feature iterations directly onto `main` once Phase 1B begins.
