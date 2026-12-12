---
name: vtex-scraper-protocol
description: VTEX Click & Collect (pickup-in-point) simulation, CEP session caching, and unit-price normalization rules.
---

# VTEX Scraper & Unit-Price Protocol

1. Separate **catalog discovery** (`/api/catalog_system/pub/products/search` or Intelligent Search) from **Click & Collect verification** (`POST /api/checkout/pub/orderForms/simulation`).
2. Always include `postalCode`, `country: "BRA"`, and `logisticsInfo` filtering for `"selectedDeliveryChannel": "pickup-in-point"` with the target `pickup_point_id` and `seller_id` from `store_sessions`.
3. Never report home-delivery-only stock as available for Click & Collect.
4. Normalize all prices to `R$/kg`, `R$/L`, or `R$/un` using explicit `pack_size` and `pack_unit` parsing (e.g., `500g -> 0.5 kg`, `200ml -> 0.2 L`).
5. Record any store-specific header, cookie, or rate-limit quirk in `utils/memory/known-issues.md`.
