#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"

echo "=== Pre-Flight Audit: bh-grocery-scout ==="
git status -sb || true
echo "--- Memory Check ---"
python3 .agents/hooks/memory_check.py || true
echo "--- Active Plan Status ---"
head -n 25 utils/plan/STATUS.md 2>/dev/null || echo "No STATUS.md yet."
