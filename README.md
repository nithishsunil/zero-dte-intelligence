# ZeroDTE Intelligence (ZDI)

Standalone SPX/SPXW 0DTE analytics. This repository has **no ScanGrok dependency**.

## First milestone: useful results quickly
- Upload and analyze a historical trade-log CSV.
- Upload an options-chain CSV and inspect quote quality.
- Display provider Greeks and an explicitly-labelled OI-based gamma-exposure proxy.
- Explore results in a Streamlit dashboard.

This is research software, not an execution system. It does not connect to a broker or place orders.

## Run locally
```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
# macOS/Linux: source .venv/bin/activate
pip install -e ".[dev]"
streamlit run app.py
```

## Trade log
Upload CSV with a `pnl` column. Common optional fields: `type`, `description`, `status`, `openDate`, `closeDate`, `expiration`, `quantity`, `risk`, `ror`, `returnPct`, `underlyingOpen`, `underlyingClose`.

## Options chain
Required columns: `symbol, expiration, strike, option_type, bid, ask, iv, delta, gamma, open_interest, volume`.

- `option_type`: `call` or `put`
- `iv`: decimal (0.20 means 20%)
- `delta` and `gamma`: provider-supplied values
- `bid` / `ask`: option price per share

The GEX display uses gamma × open interest × 100 × spot² × 1% and a call-positive/put-negative convention. **This is a heuristic, not actual dealer positioning. Open interest alone cannot reveal dealer inventory or its sign.**

## Guardrails
- No live feed is connected yet; do not mistake uploaded snapshots for real-time data.
- No naked short calls or puts.
- No automatic order placement.
- Future decisions must reject stale/wide quotes and retain timestamped input snapshots.
- The previously discussed $5,000 capital budget and $2,000 daily-loss limit are provisional configuration inputs, not enabled execution controls.

## Next increments
1. Confirm SPX/SPXW data provider, fields, timestamps, and entitlement.
2. Independently validate IV/Greeks and expiry handling.
3. Add expected move, gamma flip, key levels, and explainable regime.
4. Add defined-risk strategy evaluation, replay, and paper tracking.
