---
name: git-commit-stager
description: Audit dirty working trees after critic approval, stage permitted files by explicit pathspec, and draft a Conventional Commit manifest in out/.
---

# Git Commit Stager

Stage 4 operational skill in the `bh-grocery-scout` pipeline:

`git-branch-lifecycle` -> `Multi-Agent Gate 2` -> `git-commit-stager` -> `git-safety-guard`

## Execution Protocol
1. **Explicit Pathspec Staging Invariant**: Never use `git add .`, `git add -A`, or `git add --all`. Stage each approved file explicitly: `git add -- "$FILE_PATH"`.
2. **Automatic Exclusions**: Never stage `.env*`, `*.db*`, `out/**`, `.venv/**`, `__pycache__/**`, or any path matched by `.gitignore`.
3. **Conventional Commit Synthesis**: Draft a `type(scope): subject` message (<= 72 chars, detecting `BREAKING CHANGE` if applicable) and write `out/commit-staging-manifest.json` with `staged_files`, `excluded_files`, and `full_commit_message`.
4. **Handoff**: Hand off to `git-safety-guard` to execute the pre-flight scan and `git commit`.
