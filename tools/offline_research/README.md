# Offline research tools

Manual, offline checks for Sightline research cards. They read a local JSON or JSONL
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

The top-level `n_flagged` and `excluded_quote` count each chain and
transaction id once. Optional `--volume FILE` writes a separate `adjusted_volume` object. Each
supplied volume row keeps its original `volume` and gets `adjusted_volume`
equal to that volume minus the flagged quote for the same chain, token, and
pool. The result is floored at 0. A repeated wash transaction is counted
once. Each volume key may appear only once; a duplicate chain/token/pool
row fails closed so the flagged amount is not subtracted from every matching
row. The volume file and the wash input are not modified. A flagged pair
with no matching volume row is listed under `unmatched` with reason
`missing_volume`.

```bash
python3 -m tools.offline_research wash --in tools/tests/fixtures/offline_research/wash.json --volume tools/tests/fixtures/offline_research/wash_volume.json
```

Limitation: this is a same-tx pattern check. It does not find wash volume split
across transactions, and it does not rewrite desk volume inputs. The adjusted
volume is a separate offline report.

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
same file. If the existing log has no final newline, one is added before the
append. The log path is refused when it resolves to the input file, the
config file, or another protected book or desk-data path, and when the log
already exists as a hard link.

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

## SPD-67 liquidity and round-trip cost

```bash
python3 -m tools.offline_research liquidity --in tools/tests/fixtures/offline_research/liquidity.json
```

Each candidate needs `chain`, `id`, `quote_liquidity`, and `ticket_size`.
Quote liquidity is the pool's SOL side on Solana and the ADA side on Cardano.
Missing `quote_liquidity` or `ticket_size` rejects with `missing_quote_liquidity`
or `missing_ticket_size`. Supplying only one of `buy_slippage_bps` and
`sell_slippage_bps` rejects with `missing_slippage`.

When slippage is not supplied, each side uses the constant-product estimate
`ticket / (quote + ticket)`. Round-trip cost is buy slippage plus sell
slippage plus two sides of `fee_bps_per_side`. Named reject reasons are
`quote_liquidity_below_min`, `ticket_above_quote`, and
`round_trip_cost_above_cap`.

Defaults, documented because the card has no sourced cap:

- `solana_min_quote`: 10, the existing Solana SOL-side floor
- `cardano_min_quote`: 25000, the Cardano rule k ADA-side floor
- `max_round_trip_frac`: 0.10
- `fee_bps_per_side`: 25

These defaults are research settings. They do not change frozen desk skips.
The 10% round-trip research default is looser than existing desk limits:
the Solana desk already caps ticket share at 5% of the pool SOL side and
price impact at 3% per side.

Limitation: the caller supplies the snapshot. This tool does not fetch pool
quotes, and it is not wired into live signals.

## SPD-68 whale confirmation only

```bash
python3 -m tools.offline_research whale --in tools/tests/fixtures/offline_research/whale.json
```

Rule: whale or smart-money activity only confirms an existing independent
signal and can never trigger an entry by itself.

`independent_signal` accepts only documented booleans (`true` or `false`) or
an explicit independent-signal label: `pass`, `safety`, `random_match`,
`rule_k`, `rule_y`, or `swarm`. The string `"false"` is a negative value and
does not count as a present signal. Whale-derived labels such as `whale_buy`
are rejected with `whale_derived_signal`. An unknown label fails closed with
`unknown_independent_signal`. `whale_activity` and `smart_money` accept only
documented booleans.

- Independent signal, no whale activity: `independent_signal`, entry allowed
- Independent signal plus whale or smart-money activity: `confirmed`, entry allowed
- Whale or smart-money activity with no independent signal: `whale_only`, entry refused
- Neither: `no_independent_signal`, entry refused
- Missing `independent_signal` or both activity fields: fail closed

`whale_can_trigger` is always false. Wallet ids are not required and are not
copied out.

Existing Cardano paper-study exception, unchanged: SW-01 is recorded, not
posted, and is not a desk rule. It requires a whale-watch buy along with
other gates (swarm flag, DEX pool, pool ADA, holders, and age). This offline
tool does not change SW-01.

Limitation: this is an offline snapshot check. Existing desk entry paths are
not changed. A regression test is a source-text check: it reads those path
files and checks that the text does not mention `whale_flow`.

## Tests

```bash
python3 -m unittest discover -s tools/tests -t . -v
```
