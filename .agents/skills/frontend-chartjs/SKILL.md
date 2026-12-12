---
name: frontend-chartjs
description: Zero-build vanilla ES module conventions and in-place Chart.js 4.4.7 updates.
---

# Frontend Chart.js Protocol

1. Keep `frontend/` zero-build: native ES modules (`frontend/js/*.js`), Tailwind CSS CDN, Lucide icons, and Chart.js 4.4.7 (`chart.js@4.4.7`).
2. Use relative `/api/...` `fetch()` calls via `apiFetch()`.
3. Update Chart.js instances in place (`chart.update('none')`) on polling, filter, or item-selection changes instead of destroying and recreating canvases.
4. Format all BRL currency values (`R$ 12,90`) and unit prices (`R$ 25,80/kg`) with `tabular-nums`.
