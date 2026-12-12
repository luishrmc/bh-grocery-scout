#!/usr/bin/env python3
"""PreToolUse hook: guards destructive git/DB commands and malformed subagent dispatches."""

from __future__ import annotations

import json
import re
import sys

DANGEROUS_GIT_PATTERNS = (
    (
        re.compile(r"(?:^|[;&|\n]\s*)git\s+reset\s+--hard\b"),
        "Blocked destructive `git reset --hard` command.",
    ),
    (
        re.compile(r"(?:^|[;&|\n]\s*)git\s+clean\b[^\n]*-[a-zA-Z]*[fd]"),
        "Blocked destructive `git clean` command.",
    ),
    (
        re.compile(r"(?:^|[;&|\n]\s*)git\s+push\b[^\n]*(?:--force|-f\b)"),
        "Blocked destructive `git push --force` command.",
    ),
    (
        re.compile(r"(?:^|[;&|\n]\s*)git\s+commit\b[^\n]*--no-verify\b"),
        "Blocked `git commit --no-verify` (pre-commit verification cannot be bypassed).",
    ),
)

DB_DELETE_CMD_RE = re.compile(r"(?:^|[;&|\n]\s*)(?:rm|unlink|shred|mv)\b[^\n]*\.db\b")
DB_SAFE_TMP_RE = re.compile(r"(?:/tmp/|\$TMPDIR\b)")


def _strip_quotes(cmd: str) -> str:
    """Remove single- and double-quoted string literals so flags inside messages/grep are ignored."""
    return re.sub(r"'[^']*'|\"(?:\\.|[^\"\\])*\"", " ", cmd)


def check_command(cmd: str) -> str | None:
    """Return a block reason if cmd violates safety rules, else None."""
    unquoted = _strip_quotes(cmd)
    for pattern, reason in DANGEROUS_GIT_PATTERNS:
        if pattern.search(unquoted):
            return reason

    if DB_DELETE_CMD_RE.search(cmd) and not DB_SAFE_TMP_RE.search(cmd):
        return (
            "Blocked destructive operation on *.db outside /tmp/ "
            "(protects ~/.local/share/bh-grocery-scout/*.db)."
        )
    return None


def validate_subagent_dispatch(tool_input: dict) -> tuple[bool, str]:
    """Ensure subagent prompts use XML delimiters and pointer discipline."""
    prompt = str(tool_input.get("Prompt") or tool_input.get("prompt") or "")
    required_tags = ("<constraints>", "<task>", "<output_format>")
    missing = [tag for tag in required_tags if tag not in prompt]
    if missing:
        return (
            False,
            f"Blocked invoke_subagent: missing required XML tags {missing}. "
            "Load .agents/skills/gemini-subagent-prompting/SKILL.md.",
        )

    if "<artifact_context>" not in prompt and len(prompt) > 6000:
        return (
            False,
            "Blocked invoke_subagent: prompt exceeds 6000 chars without <artifact_context>. "
            "Pass file pointers instead of raw code.",
        )

    return True, ""


def main() -> int:
    raw = sys.stdin.read().strip()
    event = json.loads(raw) if raw else {}
    tool_call = event.get("toolCall", {})
    tool_name = str(tool_call.get("name", ""))
    args = tool_call.get("args", {})

    cmd = str(args.get("CommandLine", ""))
    if cmd:
        reason = check_command(cmd)
        if reason:
            print(json.dumps({"decision": "deny", "reason": f"[pre-tool-guard] {reason}"}))
            return 0

    if tool_name == "invoke_subagent" or "Prompt" in args or "prompt" in args:
        ok, reason = validate_subagent_dispatch(args)
        if not ok:
            print(json.dumps({"decision": "deny", "reason": f"[pre-tool-guard] {reason}"}))
            return 0

    print(json.dumps({"decision": "allow"}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
