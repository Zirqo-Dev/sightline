# Solana forensics data

Research output for `sol_forensics` (see `../../sol_forensics/README.md`). Paper and on-chain research only. No owner wallets, no keys, no trading.

| Path | What it is |
|---|---|
| `config.json` | Thresholds, watchlist, sourced infrastructure list, stablecoin mints. The CEX list is empty on purpose. |
| `reports/<mint>.json` | Latest totals for that mint. Overwritten each run. Counts, percentages rounded to one decimal, and flag codes. A slot-0 count under 3 suppresses that supply percentage. A slot-0 count under 3, or a largest cluster under 3 wallets, suppresses cluster percentages and flag codes. |
| `index.jsonl` | One summary line per run, with the same rounding and small-count rule. |
| `panel.json` | Notes for the desk's Experimental forensics panel. Counts and rounded percentages. A small count says suppressed (small count). Flag codes are not written here. |
| `VALIDATION.md` | Spot checks against public explorers. |

These files are not desk paper, logs, or pulse. `scripts/validate-desks.py` does not schema-check them. The privacy guard still scans them.
