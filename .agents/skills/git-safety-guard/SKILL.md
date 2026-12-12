---
name: git-safety-guard
description: Audit staged git diffs for secrets and DB/binary artifacts, run isolated checkout-index verification, and execute git commit.
---

# Git Safety Guard

Stage 5 verification and commit gatekeeper in the `bh-grocery-scout` pipeline:

`git-branch-lifecycle` -> `Multi-Agent Gate 2` -> `git-commit-stager` -> `git-safety-guard`

## Authority & Entry Contract
- **Entry Prerequisites**: Non-empty staged Git index and `out/commit-staging-manifest.json` emitted by `git-commit-stager`.
- **Exclusive Commit Authority**: Holds sole authority to run `git commit`. Never use `--no-verify`, `git reset --hard`, or `git clean -fd`.

## Pre-Flight Gates Before `git commit`
1. **Staged Secret & Sensitive Path Scan**: Inspect `git diff --staged -U0` for private keys (`-----BEGIN ... PRIVATE KEY-----`), tokens (`AKIA`, `ghp_`, `sk-`), hardcoded credentials, and sensitive filenames (`*.env`, `*.pem`, `*.key`, `*id_rsa*`).
2. **Artifact, DB & Size Guard**: Reject staged paths inside `.venv/`, `out/`, `__pycache__/`, SQLite files (`*.db`, `*.db-wal`, `*.db-shm`), or blobs > 5 MB.
3. **Isolated Index Verification**: Run `bash .agents/hooks/verify-iteration.sh`, which exports the staged index to a temporary directory via `git checkout-index` (never mutating `out/` or the live working tree) and runs `memory_check.py`, `design_audit_gate.py`, and `.venv/bin/pytest -q`.
4. **Commit Execution**: Commit using the message from `out/commit-staging-manifest.json` (`git commit -F <msg_file>`).
