# sol_forensics validation

Totals from the 19 October 2026 acceptance run. Percentages are rounded to one decimal. A slot-0 count under 3, or a largest cluster under 3 wallets, is withheld: slot-0 supply in the first case, and cluster percentages and flag codes in either case. The note says suppressed (small count) instead.

## Helius run (2026-10-19, Actions run 39243993172)

The smoke step passed: `scheme=https`, `host=mainnet.helius-rpc.com`, slot `458814741`, QBITS supply amount `1000000000000000` (ui `1000000000`, decimals 6). That step is 2 calls.

Acceptance calls, each report's own `calls_used`:

| Mint | Symbol | calls_total | partial | history_too_deep | calls_used |
|---|---|---:|---|---|---|
| `Ceuu7uQHwhtHuMhPWrWL9dgri3FaGJZFkTy6FoDow7NA` | QBITS | 166 | false | false | supply 1, signature pages 82, transactions 43, token accounts by owner 20, largest accounts 1, account info 19 |
| `DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263` | Bonk | 216 | false | true | supply 1, signature pages 128, largest accounts 1, account info 40, token accounts by owner 20, transactions 26 |
| `2m2m1dpqQPa97MU1voKG2p7G9ts4eR7GjmYNeXiTpump` | Tesla | 109 | false | false | supply 1, signature pages 40, transactions 56, token accounts by owner 8, largest accounts 1, account info 3 |

Smoke plus these three reports is 493 JSON-RPC calls. Helius meters these standard methods at 1 credit each, so this run is 493 credits. The usage dashboard was not opened.

## QBITS headline

Report `run_at` 2026-10-19T11:21:13Z. `partial` is false. Nine holder rows were written. `getTokenLargestAccounts` succeeded in one call.

Slot-0 buyers: 1. Slot-0 supply: suppressed (small count). Window supply bought: 34.2% across 15 wallets. `fresh_wallet_ratio` 0.1. Cluster percentages: suppressed (small count). The largest cluster is the Solada deployer and the backing wallet. `pump_time_matches` true.

## Bonk

`run_at` 2026-10-19T11:22:52Z. pump.fun still returns a bonding curve, so the tool paged that account. After 50 pages the oldest page was still ahead of creation. `history_too_deep` is true, `partial` is false, buyers is empty, and no funder was taken from the capped page. `--holders` then ran: 20 holder rows. Slot-0 buyers: 0. Slot-0 supply and cluster percentages: suppressed (small count). Eight of those holder wallets are `unresolved_busy`.

## Tesla

`run_at` 2026-10-19T11:24:50Z. This was the non-Solada pump mint in the Helius acceptance job. It is not a quiet launch. Slot-0 buyers: 2. Slot-0 supply, cluster percentages, and flag codes: suppressed (small count). `fresh_wallet_ratio` is 0. `pump_time_matches` is true.

## Earlier public-endpoint runs

| Mint | Symbol | calls_total | partial | history_too_deep |
|---|---|---:|---|---|
| QBITS | QBITS | 121 | true | false |
| Echo | Echo | 427 | false | false |
| UNDINE | UNDINE | 211 | false | false |
| Bonk | Bonk | 51 | false | true |

The first QBITS index line (147 calls) predates the split between creation-slot supply and later receipts. Echo slot-0 buyers were above the small-count line: slot-0 supply 33.4% (`HIGH_SNIPE`, `CLUSTERED`). UNDINE slot-0 buyers were 3 and the largest cluster was 3 wallets: slot-0 supply 54.1% (`HIGH_SNIPE`). Three wallets appear in both of those early-buyer lists. The tool clusters inside one mint only.

## Spot checks

Five QBITS reads were compared with a fresh parsed transaction fetch against the public RPC. They matched the report totals. Slot-0 supply, the single-wallet still-held shares, cluster percentages, and flag codes for that mint are suppressed (small count). Window supply bought was 34.2% across 15 wallets. Two funding hops matched, one in SOL and one in USDC. One window buyer stayed `unresolved_busy`.
