---
name: env-retro
description: Conduct a 7-lever post-iteration retrospective (Gate 3) to upgrade pointers, automated checks, skills, and memory digests.
---

# Agent Environment Retrospective (Gate 3)

Run at the end of an iteration (or when `critic-agent` / `test-runner-agent` catches recurring friction) across 7 levers:

1. **Navigation Pointers**: Add concise pointers in `utils/memory/INDEX.md` or `modules/*.md` if agents hunted for files.
2. **Automated Checks**: Move recurring mechanical violations (missing `@pytest.mark.live`, `<datalist>`, DB locks) into `verify-iteration.sh` / `design_audit_gate.py` / `pre_tool_guard.py`.
3. **Standards vs. Mechanics**: Keep judgment calls in agent/critic specs and mechanical rules in hooks.
4. **Steering Bloat**: Keep `GEMINI.md` lean; offload detail to `utils/memory/` and lazy-loaded skills.
5. **Tool Economy**: Record canonical one-liners for repetitive commands.
6. **No-Op Sediment**: Prune redundant prose instructions.
7. **Store Quirks (`known-issues.md`)**: Log newly discovered Carrefour, Supernosso, Apoio, or Verdemar header/CEP/JSON quirks as `KI-NNN`, then run `python3 .agents/hooks/memory_check.py --update <module>`.
