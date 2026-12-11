# sol_forensics validation

Totals from the 19 October 2026 acceptance run. No per-wallet ids and no transaction signatures.

## Helius run (2026-10-19, Actions run 39243993172)

The smoke step passed: `scheme=https`, `host=mainnet.helius-rpc.com`, `api_key_len=36`, `api_key_form=uuid`, slot `458814741`, QBITS supply amount `1000000000000000` (ui `1000000000`, decimals 6). That step is 2 calls.

Acceptance calls, each report's own `calls_used`:

| Mint | Symbol | calls_total | partial | history_too_deep | calls_used |
|---|---|---:|---|---|---|
| `Ceuu7uQHwhtHuMhPWrWL9dgri3FaGJZFkTy6FoDow7NA` | QBITS | 166 | false | false | supply 1, signature pages 82, transactions 43, token accounts by owner 20, largest accounts 1, account info 19 |
| `DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263` | Bonk | 216 | false | true | supply 1, signature pages 128, largest accounts 1, account info 40, token accounts by owner 20, transactions 26 |
| `2m2m1dpqQPa97MU1voKG2p7G9ts4eR7GjmYNeXiTpump` | Tesla | 109 | false | false | supply 1, signature pages 40, transactions 56, token accounts by owner 8, largest accounts 1, account info 3 |

Smoke plus these three reports is 493 JSON-RPC calls. Helius meters these standard methods at 1 credit each, so this run is 493 credits. The usage dashboard was not opened.

## QBITS headline

Report `run_at` 2026-10-19T11:21:13Z. `partial` is false. Nine holder rows were written. `getTokenLargestAccounts` succeeded in one call.

Summary:

- `pct_supply_slot0` 0.5321, `n_buyers_slot0` 1
- `pct_supply_window` 34.1687 across 15 wallets
- `fresh_wallet_ratio` 0.0667
- `largest_cluster_pct` 17.2745
- `largest_cluster_still_held_pct` 14.9346
- flags: `CLUSTERED`, `STILL_LOADED`, `DEV_PAID_BUY`
- `dev_pct_supply` 0.5321, so `DEV_HEAVY` stays off
- `pump_time_matches` true

Largest cluster `c1` is the Solada deployer and the backing wallet, joined by direct QBITS transfers (8 edges, weight 1.0). Window amounts are 8.6438% and 8.6307%. Still held is 14.9346%: backing wallet 14.9215% plus deployer 0.0132%. The earlier public-RPC read of the backing wallet was 15.4388%; the balance moved between the two runs.

## Bonk

`run_at` 2026-10-19T11:22:52Z. pump.fun still returns a bonding curve, so the tool paged that account. After 50 pages the oldest page was still ahead of creation. `history_too_deep` is true, `partial` is false, buyers is empty, and no funder was taken from the capped page. `--holders` then ran: 20 holder rows, no flags, largest cluster 0. Eight of those holder wallets are `unresolved_busy`.

## Tesla

`run_at` 2026-10-19T11:24:50Z. This was the non-Solada pump mint in the Helius acceptance job. It is not a quiet launch. Slot 0 holds 50.4316% of supply across 2 wallets, so `HIGH_SNIPE` fires. One slot-0 buyer received 50%, and the create fee payer paid that fee (`DEV_PAID_BUY`). The dev's own slot-0 share is 0.4316%. No cluster reached the merge threshold. `fresh_wallet_ratio` is 0. `pump_time_matches` is true.

## Earlier public-endpoint runs

| Mint | Symbol | calls_total | partial | history_too_deep |
|---|---|---:|---|---|
| QBITS | QBITS | 121 | true | false |
| Echo | Echo | 427 | false | false |
| UNDINE | UNDINE | 211 | false | false |
| Bonk | Bonk | 51 | false | true |

The first QBITS index line (147 calls) still has `DEV_HEAVY` from before creation-slot supply was split from later receipts. Echo slot 0 was 33.4451% (`HIGH_SNIPE`, `CLUSTERED`). UNDINE slot 0 was 54.0738% (`HIGH_SNIPE`). Three wallets appear in both of those early-buyer lists. The tool clusters inside one mint only.

## Spot checks

Five QBITS reads were compared with a fresh parsed transaction fetch against the public RPC. The create transfer matched `dev_pct_supply` 0.5321. The fee-paid transfer matched `DEV_PAID_BUY`, and the backing wallet's still-held share on that report was 14.9215; an earlier public-RPC read was 15.4388. Two funding hops matched the report, one in SOL and one in USDC. One window buyer, slot offset 15 and 1.4445% of supply, stayed `unresolved_busy`.
