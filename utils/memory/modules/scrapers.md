# Module Digest: `scrapers`

## Sources
  - backend/scrapers/__init__.py sha256=6f96efaaaea5ae49ab2d9a24a25580a9d41e5c3c0dd0d62bb389d0c6967174bd
  - backend/scrapers/base.py sha256=edb3b78027a7c16094374aba208813bf02871397538386b24ba88a8d6928a5e4
  - backend/scrapers/vtex.py sha256=5381c34bcab3966ac5e824254169ab9e541fabca92351b5067c61b34473bbeec
## Summary
- `backend/scrapers/base.py`: Defines `StoreSessionConfig` (`PickupSession` alias, including `pickup_branch_name`, `pickup_point_pinned`, `region_id`, `user_agent`, `cookies`), `CatalogCandidate` (with `public_url`), `UnitNorm`, `PickupQuote` (with `pickup_branch_name`, `public_url`), `StoreAdapterError`, `normalize_unit_price` (`kg`, `L`, `un` with multipack & VTEX metadata fallback), and async `StoreAdapter` protocol.
- `backend/scrapers/vtex.py`: Implements `VtexAdapter` for Carrefour (`carrefourbrfood.vtexcommercestable.com.br`, `sales_channel="2"`, `regionId`, `intelligent-search` with `count>=30`, base-token + pack-size fallback and un-regioned `trade-policy/2` augmentation when `<3` regional candidates match, `catalog_system` fallback, `public_url` mapped to `https://mercado.carrefour.com.br/...`) and Supernosso (`www.supernosso.com`) with `resolve_pickup_session` (`pickup_point_pinned=False` when auto-discovered, `True` when explicit), `load_session_overrides`, `search_catalog` (`%20` encoding, Pet Shop category mismatch guard, and normalized query-token relevance ranking), strict `pickup-in-point` `quote_pickup` (zero delivery fallback, caches active lowest-priced simulation pickup SLA and `pickup_branch_name` from `pickupStoreInfo.friendlyName`, `America/Sao_Paulo` `scraped_date`), and `python -m backend.scrapers.vtex` CLI (default `--limit 20`).
