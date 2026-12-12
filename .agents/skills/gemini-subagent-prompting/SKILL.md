---
name: gemini-subagent-prompting
description: Compiles structured, XML-delimited subagent dispatch prompts optimized for Google Gemini models. Load in orchestrator-agent before calling invoke_subagent.
---

# Gemini Subagent Prompt Compiler

Compile every `invoke_subagent` payload using pure XML tags. Do not mix Markdown headings (`#`, `##`) inside the XML blocks, and omit conversational filler.

## Core Rules
1. **Single Delimiter Format:** Use only lowercase semantic XML tags (`<constraints>`, `<context_pointers>`, `<task>`, `<acceptance_criteria>`, `<output_format>`).
2. **Pointer Discipline:** Pass file paths, line numbers, and ADR/KI IDs instead of pasting file contents. Keep dispatch payloads under 4,000 characters unless embedding a required `git diff` or failure traceback inside `<artifact_context>`.
3. **Positive Behavioral Framing:** State exact actions and output schemas rather than long lists of negative prose.
4. **Payload Ordering:**
   - Use **Template 1 (Constraints-First)** for planning, implementation, and test runs.
   - Use **Template 2 (Context-First)** for `critic-agent` reviews and `debug-loop` retries where large diffs or logs are inspected.

## Template 1: Standard Dispatch (Planner, Implementer, Test Runner)

```xml
<constraints>
Write scope: <exact glob paths from manifest.json>
Required skills to load (max 2): <e.g., .agents/skills/dev-tdd/SKILL.md, .agents/skills/vtex-scraper-protocol/SKILL.md>
Invariants: <relevant ADR/KI IDs, e.g., ADR-001, ADR-002>
</constraints>

<context_pointers>
- Plan contract: utils/plan/current-iteration.md (<Slice ID>)
- Target files: <comma-separated file paths>
- Memory digests: <e.g., utils/memory/modules/scrapers.md>
</context_pointers>

<task>
<Concise, imperative 2-4 sentence specification of the single vertical slice to execute.>
</task>

<acceptance_criteria>
1. <Verifiable condition 1, e.g., mocked pickup-in-point JSON test passes in tests/test_vtex_adapter.py>
2. <Verifiable condition 2>
</acceptance_criteria>

<output_format>
Return a concise summary containing:
- Modified file paths
- Executed verification command and exit status
- Any newly discovered store quirks formatted for utils/memory/known-issues.md
</output_format>
```

## Template 2: Heavy-Context Dispatch (Critic Review & Debug Retry)

```xml
<artifact_context>
<Raw git diff, pytest traceback, or [DEBUG-id] probe output>
</artifact_context>

<constraints>
Read-only audit: <true for critic-agent | false for debug-loop retry>
Required skill: <e.g., .agents/skills/debug-loop/SKILL.md>
Retry budget: <e.g., Iteration 2 of 8, prior error hash: abc1234>
</constraints>

<task>
Based on the artifact context above, <audit the diff against utils/plan/current-iteration.md on both Spec and Standards axes | form 3 ranked falsifiable hypotheses and execute a minimal [DEBUG-id] probe>.
</task>

<output_format>
<For critic-agent, require strict JSON:>
{
  "spec_axis": "PASS | FAIL",
  "standards_axis": "PASS | FAIL",
  "verdict": "APPROVE | REJECT",
  "veto_reasons": ["<specific file:line and rule violated>"]
}
</output_format>
```
