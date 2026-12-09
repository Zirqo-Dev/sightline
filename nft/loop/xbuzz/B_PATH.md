# NH-05 option B path

Public freeze records and public daily rows live on the `nft-data` branch under `nft-pilot/xbuzz-b/`. `publish_nft_data.sh` already stages that directory and no other destination. The hourly snapshot does not delete unknown files there. A box-only directory is not the store of record: replacing the box must not drop the rows the gate reads.

The private labelled payload is not part of that tree. It holds per-post labels and opaque author keys and must not be written under `nft-pilot/`.

No schedule in this repository is armed. The freeze workflow accepts `workflow_dispatch` only. It reads OpenSea only when the repository variable `XBUZZ_B_FREEZE_ENABLED` is the string `true`. The daily logger is not created here.

## Layout on `nft-data`

| Path | What it is |
|---|---|
| `nft-pilot/xbuzz-b/history.jsonl` | One stamped weekly snapshot per line. This is the gate universe. |
| `nft-pilot/xbuzz-b/universe.json` | Latest snapshot, same object as the last history line. |
| `nft-pilot/xbuzz-b/freeze-receipts.jsonl` | Real start and finish. `frozen_at` on the snapshot stays the nominal Monday 00:00:00Z. |
| `nft-pilot/xbuzz-b/rows/rows_YYYY-MM-DD.jsonl` | One public day. Never overwritten. |
| `nft-pilot/xbuzz-b/ledger/ledger_YYYY-MM-DD.json` | That day's read ledger. |
| `nft-pilot/xbuzz-b/state.json` | Measurement carried from one day to the next. |

## Freeze

The package freezes only at the exact instant Monday 00:00:00Z. The job stamps that nominal instant when the wall clock is Monday and at most 20 minutes late (`GRACE_SECONDS` 1200). The receipt stores the real start, the finish, and `lateness_s`.

A Monday start after 20 minutes appends one `MISSED` record and does not fetch. A second dispatch in a week that already has a record returns `NOT_DUE` and writes nothing. Any other weekday writes nothing. A failed primary fetch appends `SNAPSHOT_FAILED` and carries the previous list. There is no second source and no retry.

The job exits 0 for those recorded outcomes, including `MISSED` and `SNAPSHOT_FAILED`. It exits non-zero only for a code or IO failure, including a missing credential before any record is written.

```text
python3 nft/loop/xbuzz_freeze_job.py --data-dir /path/to/nft-data-checkout --code-sha <sha>
python3 nft/loop/xbuzz_freeze_job.py --dry-run --data-dir /path/to/nft-data-checkout --code-sha <sha>
```

`--dry-run` runs the same decisions, can take `--simulate-nominal`, and does not write under `--data-dir`. An injected client makes that path runnable with no network. `--simulate-nominal` is refused unless `--dry-run` is set. The workflow dry run is the live fetch, still behind the flag, and it does not publish.

## Daily rows

The routine agent labels each in-window post. On-topic means the post is about this NFT collection (its art, mint, holders, floor, sales or trading), not the generic word or a parent brand. A term the query requires is not evidence. The frozen query is the public v2 string on the member. No contract term is added in this path.

`plan` lists first reads and Monday rechecks only. Second pages are chosen after page one returns.

```text
python3 -m xbuzz plan --date YYYY-MM-DD --universe universe.json --state state.json --out plan.json
python3 -m xbuzz run --date YYYY-MM-DD --universe universe.json --payload <private> \
  --state state.json --state-out state.next.json --prior rows/rows_<yesterday>.jsonl \
  --out rows/rows_<date>.jsonl --ledger ledger/ledger_<date>.json \
  --budget 40 --refuse-existing
```

Rename `state.next.json` over `state.json` only after a zero exit. `--refuse-existing` exits 2 with `xbuzz: ValueError` if the rows file, the ledger, or the state-out path already exists, and it does that before any write. A day with no file stays missing. It is not backfilled.

## Shared ledger

`SHARED_LEDGER_SKIP_ABOVE` stays 700. `execute_run` marks every row that would have been read as `SKIPPED` with reason `shared_ledger_above_700` when `--shared-reads` is greater than 700. 700 itself does not skip. This repository does not define what that counter counts, and it does not store the current total. The CLI default remains 0 because that was already the default. Leaving the default in place is not a decision to turn the guard off. The daily run must pass the real total once that total is known. This path does not change 700.

## Gate

Read-only. `window_start` is always 2026-11-30. The default end is 2026-12-21.

```text
python3 -m xbuzz gate --history history.jsonl --rows-dir rows --end 2026-12-21 --out gate.json
```

| Result | Exit | Output |
|---|---|---|
| Missing history, empty history, or `universe stamps` | 3 | The fails-closed sentence and `fails_closed` true. Coverage is not reported as zero. |
| Stamped history, including zero qualifying rows | 0 | `verdict` `USEFUL` or `THIN`, `fails_closed` false, `reading` `measured: USEFUL` or `measured: THIN` |
| Any other malformed input (`count`, `duplicate count`, `universe freeze`, `universe size`, `gate window`) | 2 | Class and message only. No verdict file. |

The command never writes into the history directory or the rows directory.

A first freeze on 2026-12-14 counts only rows dated that day through Dec 21, because membership is per date. The Nov 30 constant is unchanged. Two weekly snapshots in one history file are both used. A `MISSED` snapshot with an empty member list is stamped, so the verdict is measured `THIN`, not the fails-closed sentence.
