# Build plan

## Milestone 1 — working results
- Trade-log upload and descriptive performance analytics.
- Options-chain upload and validation.
- Quote spread diagnostics and OI-based GEX proxy.
- Streamlit UI and CI tests.

## Milestone 2 — trusted market context
- Select and verify a supported SPX/SPXW feed.
- Preserve source timestamps and per-field freshness.
- Independently validate IV and Greeks; document conventions.
- Calculate expected move, gamma profile, gamma flip scenarios, and key levels.

## Milestone 3 — decision support
- Explainable market regimes.
- Adaptive strategy candidate evaluation, always defined-risk.
- No-trade state for stale data, poor liquidity, or conflicting evidence.
- Entry, max loss, target, invalidation, and time exit shown explicitly.

## Milestone 4 — evidence
- Point-in-time replay, bid/ask-aware fills, walk-forward tests.
- Manual paper tracking with actual entry/exit fills, fees, CSV persistence, and the configured per-position risk cap.
- Broker paper-account order entry remains manual; no broker execution credentials or order endpoints are added.
- Regime-segmented paper performance reports after sufficient completed paper trades.

## Non-goals for the MVP
No ScanGrok code, no equity universe scanner, no AI black-box final filter, no broker credentials, no live execution, and no microservices.
