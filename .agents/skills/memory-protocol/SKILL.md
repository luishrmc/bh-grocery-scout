---
name: memory-protocol
description: Rules for maintaining utils/memory/ digests, ADRs, known issues, and line budgets without bloat.
---

# Persistent Memory Protocol

1. Respect line budgets enforced by `python3 .agents/hooks/memory_check.py`:
   - `INDEX.md <= 40` lines
   - `known-issues.md <= 100` lines
   - `utils/memory/modules/*.md <= 60` lines
   - `utils/memory/handoff/*.md <= 50` lines
2. `utils/memory/decisions.md` is append-only (`ADR-NNN`). Never delete prior ADRs.
3. Log any store HTTP quirk, header requirement, or test pitfall in `utils/memory/known-issues.md` (`KI-NNN`) immediately upon discovery.
4. After editing source files in a module, refresh its SHA-256 hashes with `python3 .agents/hooks/memory_check.py --update <module>`.
