# Historical trade replay and calibration

ZDI can analyze user-provided CSV exports without committing those private files
to the repository. The analyzer produces descriptive strategy, entry-hour,
holding-time, daily-outcome, and export-field summaries.

## Run

```bash
python scripts/analyze_trade_history.py path/to/export1.csv path/to/export2.csv --output output/trade-history.json
```

## Interpretation safeguards

- The tool does not infer that a strategy is safe or profitable in future sessions.
- Entry-hour comparisons are descriptive and must include sample counts.
- Exported `risk` and `premium` values are reported as supplied; they are not
  accepted as authoritative maximum-loss values without reconstructing all legs.
- Daily totals sum the supplied records and may not represent account-level P&L
  when trades overlap or exports omit activity.
- No execution limits, strategy routing, or automated order behavior are changed
  by this report. Results are inputs to shadow evaluation only.

## Initial dataset observations

The four supplied exports contained 152 records across eight strategy types,
with a combined exported P&L of $13,597. The largest reported losing date was
December 14, 2026 (-$5,030), followed by December 23, 2026 (-$4,070). These
are record-level sums, not verified account-level results. Strategy samples
are uneven (for example, only five iron butterflies), so the report must show
counts alongside win rates and average outcomes.
