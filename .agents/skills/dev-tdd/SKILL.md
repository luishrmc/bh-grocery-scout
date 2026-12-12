---
name: dev-tdd
description: Execute test-driven development with a strict red-green vertical slice loop at public seams.
---

# TDD at Public Seams

Drive implementation through a tight **Red → Green** loop one vertical slice at a time at public **seams** (`StoreAdapter`, unit normalizer, FastAPI routes).

## Three Anti-Patterns to Reject
1. **Implementation-Coupled Tests**: Mocking private helpers or asserting internal call counts instead of exercising the public seam.
2. **Tautological Tests**: Recomputing expected values with the production formula; use concrete literals or recorded store fixtures.
3. **Horizontal Bulk Testing**: Writing all tests upfront before any implementation; work in vertical slices.

## Red → Green Loop
1. **Red First**: Write one failing seam test and verify it fails for the expected reason.
2. **Minimal Green**: Write only the production code required to pass that test.
3. **Incremental Check**: Run the targeted test file after each slice, then the full offline suite (`pytest -q`).
