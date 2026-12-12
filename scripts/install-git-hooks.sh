#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
HOOK_PATH="$ROOT_DIR/.git/hooks/pre-commit"

mkdir -p "$(dirname "$HOOK_PATH")"
cat > "$HOOK_PATH" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
ROOT_DIR="$(git rev-parse --show-toplevel)"
exec bash "$ROOT_DIR/.agents/hooks/verify-iteration.sh"
EOF

chmod +x "$HOOK_PATH" "$ROOT_DIR/.agents/hooks/verify-iteration.sh" "$ROOT_DIR/.agents/hooks/pre_task_audit.sh"
echo "[OK] Installed pre-commit hook at $HOOK_PATH"
