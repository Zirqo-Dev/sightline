# Offline research tools

Manual, offline checks for four Sightline cards. They read a local JSON or JSONL
file, print a report, and stop. They are not wired into live collectors, desks,
or existing signals. They do not open the network, and they are not on a
schedule. The owner runs them by hand.

Thresholds have documented defaults. Pass `--config FILE` or the matching CLI
flag to change them. Combined defaults live in `defaults.json`. A `--config`
file may be that combined object or a flat object of that tool's keys.

These tools refuse book ledgers, including `books.json`, and paths under
`desk-data`, `lst-count-data`, or `races-data`. Tests use synthetic fixtures
only.

## Existing overlap

- `tools/swap_score.py` scores swap-parser quality. It does not flag same-tx
  buy-sell round trips.
- `sol_forensics` counts slot-0 buyers on a scheduled RPC walk. It is not a
  caution-only bundled-launch flag, and it does not group buys by bundle id.
- `tools/replay` scores Solana desk rules on the decision bar, net of desk
  costs. It does not snapshot arbitrary Cardano or Solana signals, and it does
  not append a signal-and-outcome log.
- `solana-desk/desk/skips.py` already skips some live Solana leads for LP lock,
  dev holding, open authorities, and top-10 concentration. That path is a live
  desk filter with a different order. It does not name bundled-wallet or
  delegated-drain rejects, and it is not this offline auditor.

## SPD-63 wash round trip

```bash
python3 -m tools.offline_research wash --in tools/tests/fixtures/offline_research/wash.json
```

A transaction is flagged when the same token and the same pool are both bought
and sold in that one transaction and
`abs(buy_token - sell_token) / max(buy_token, sell_token) <= net_tol`.
Default `net_tol` is 0.05. The same signer is not required. Failed transactions
are not flagged. Flagged quote volume is the buy quote plus the sell quote for
each matching token-pool pair. Wallet ids on the input are ignored and are not
copied to the report.

Limitation: this is a same-tx pattern check. It does not find wash volume split
across transactions, and it does not rewrite desk volume inputs.

## SPD-69 bundled-launch caution

```bash
python3 -m tools.offline_research bundle --in tools/tests/fixtures/offline_research/bundle.json
```

Solana only. Buys from `create_slot` through `create_slot + early_slots`
(default 2) are grouped by slot and by `bundle_id`. If either group has at
least `min_wallets` distinct wallets (default 8), the launch is tagged
`caution`. At `strong_wallets` (default 31) the tag is `strong_caution`.
`veto` is always false. The report keeps counts, not wallet ids.

Limitation: the caller must already have parsed early buys. This tool does not
fetch chain data.

## SPD-70 point-in-time evaluation

```bash
python3 -m tools.offline_research pit --in tools/tests/fixtures/offline_research/pit.json --log /tmp/pit-log.jsonl
```

Each input needs `value` and `as_of`. If any `as_of` is after `decision_ts`,
the signal is `lookahead` and is not scored. Entry price is `inputs.price`.
The outcome is the first mark at or after `decision_ts + horizon_s` (default
86400). Net return subtracts a round trip of fee, slippage, and haircut.
Defaults are 25, 50, and 60 bps per side. `--log` appends one JSON line per
signal, including the input snapshot and the outcome. A later run adds to the
same file. The log path is refused when it resolves to the input file, the
config file, or another protected book or desk-data path.

Limitation: the caller supplies signals and marks. This is not the desk replay
and it does not invent missing marks.

## SPD-118 ordered rug auditor

```bash
python3 -m tools.offline_research rug --in tools/tests/fixtures/offline_research/rug.json
```

Fixed order, first failure wins:

1. `lp_pulled_or_unlocked` — `lp_pulled` is true, or `lp_locked_pct` is below 90
2. `dev_holding` — `dev_pct` above 10
3. `bundled_wallets` — `bundled_wallet_count` above 7
4. `delegated_drain` — `delegated_drain_pct` above 50
5. `authority_open` — mint or freeze authority is not revoked
6. `top10_concentration` — `top10_pct` above 35

Missing data rejects with a `missing_*` reason. The reject row names the check,
the value, and the threshold. SPD-69 still treats bundled wallets as caution
only; this auditor uses the bundled-wallet count as a pre-entry reject, as the
card's example order asks.

Limitation: the auditor reads a snapshot. It does not call RugCheck, and it
does not change frozen desk skips.

## Tests

```bash
python3 -m unittest discover -s tools/tests -t . -v
```
