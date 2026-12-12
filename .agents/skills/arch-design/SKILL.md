---
name: arch-design
description: Design deep modules with high-leverage interfaces, clean seams, and strong locality.
---

# Deep Module Architecture & Seam Design

1. **The Deletion Test**: If inlining a module's body into callers removes complexity, it is a shallow pass-through—merge or deepen it.
2. **Two Adapters Justify a Seam**: Introduce an abstract port/seam when at least two concrete adapters exist (e.g., live `httpx` `VtexAdapter` vs. mocked `httpx.MockTransport` in tests).
3. **The Interface Is the Test Surface**: Callers and `dev-tdd` tests cross the same public seam; avoid exposing private helpers for testing.
4. **Locality**: Keep store-specific parsing, unit normalization, and error handling encapsulated behind the adapter seam.
