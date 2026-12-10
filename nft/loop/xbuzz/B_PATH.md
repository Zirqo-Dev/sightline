# NH-05 option B path

The freeze job writes three public files on the `nft-data` branch, under `nft-pilot/xbuzz-b/`: `history.jsonl`, `universe.json`, and `freeze-receipts.jsonl`. `publish_nft_data.sh` already stages `nft-pilot/` and no other destination. The hourly snapshot does not delete unknown files there.

Daily rows, the ledger, and state are not wired to `nft-data` (R7 owner decision). A private labelled payload is not part of that tree. It holds per-post labels and opaque author keys and must not be written under `nft-pilot/`.

No schedule in this repository is armed. The freeze workflow accepts `workflow_dispatch` only. It reads OpenSea only when the repository variable `XBUZZ_B_FREEZE_ENABLED` is the string `true`. The daily logger is not created here.

## Layout on `nft-data`

| Path | What it is |
|---|---|
| `nft-pilot/xbuzz-b/history.jsonl` | One stamped weekly snapshot per line. This is the gate universe. Written by the freeze job. |
| `nft-pilot/xbuzz-b/universe.json` | Latest snapshot, same object as the last history line. Written by the freeze job. |
| `nft-pilot/xbuzz-b/freeze-receipts.jsonl` | Real start and finish. `frozen_at` on the snapshot stays the nominal Monday 00:00:00Z. Written by the freeze job. |
| rows, ledger, state | Not wired to `nft-data`. R7 owner decision. |

## Freeze

The package freezes only at the exact instant Monday 00:00:00Z. The job stamps that nominal instant when the wall clock is Monday and at most 20 minutes late (`GRACE_SECONDS` 1200). The receipt stores the real start, the finish, and `lateness_s`.

A list row whose slug fails the public check is not stored. Other free-text fields that fail the same check are dropped, and the slug and counts stay when the slug itself is safe. The refusal value is never printed. The receipt counts those drops by kind and how many of them were verified with 7-day volume at least as high as the 30th member. A residual error still appends one `SNAPSHOT_FAILED` record and a receipt that names the reason class and a sanitised field path. The first week's failure has an empty list. A failure after that week carries the previous list. The gate treats an empty failed list like a missed empty list. A live run that recorded the failure exits 0 so the receipt is published. A dry run, and any error that wrote nothing, still exits non-zero.

A Monday start after 20 minutes appends one `MISSED` record and does not fetch. A second dispatch in a week that already has a record returns `NOT_DUE` and writes nothing. Any other weekday returns `NOT_MONDAY` and writes nothing. It does not append `MISSED`. A failed primary fetch appends `SNAPSHOT_FAILED` and carries the previous list. There is no second source and no retry.

The job exits 0 for those recorded outcomes, including `MISSED` and `SNAPSHOT_FAILED`. It exits non-zero only for a code or IO failure, including a missing credential before any record is written.

```text
python3 nft/loop/xbuzz_freeze_job.py --data-dir /path/to/nft-data-checkout --code-sha <sha>
python3 nft/loop/xbuzz_freeze_job.py --dry-run --data-dir /path/to/nft-data-checkout --code-sha <sha>
```

`--dry-run` runs the same decisions, can take `--simulate-nominal`, and does not write under `--data-dir`. An injected client makes that path runnable with no network. `--simulate-nominal` is refused unless `--dry-run` is set. The workflow dry-run input `simulate_nominal` is passed only on that step, so a dry dispatch before Monday can still exercise the fetch. The live step does not take it. The flag still has to be the string `true`, and a dry run does not publish.

## Daily rows

The routine agent labels each in-window post. On-topic means the post is about this NFT collection (its art, mint, holders, floor, sales or trading), not the generic word or a parent brand. A term the query requires is not evidence. The frozen query is the public v2 string on the member. No contract term is added in this path.

`plan` lists first reads and Monday rechecks only. Second pages are chosen after page one returns.

```text
python3 -m xbuzz plan --date YYYY-MM-DD --universe universe.json --state state.json --out plan.json
python3 -m xbuzz run --date YYYY-MM-DD --universe universe.json --payload <private> \
  --state state.json --state-out state.next.json --prior rows/rows_<yesterday>.jsonl \
  --out rows/rows_<date>.jsonl --ledger ledger/ledger_<date>.json \
  --budget 40 --shared-reads <option A reads_used sum for this UTC day> --refuse-existing
```

Rename `state.next.json` over `state.json` only after a zero exit. `--refuse-existing` exits 2 with `xbuzz: ValueError` if the rows file, the ledger, or the state-out path already exists, and it does that before any write. A day with no file stays missing. It is not backfilled.

## Shared ledger

The daily B run passes `--shared-reads` as that UTC day's own X reads so far: the sum of option A `reads_used` for the same date. This package does not open the option A log. The caller supplies the sum.

The ledger records the value that was passed as `shared_reads_today`. `shared_skip_above` stays 700. A passed total greater than 700 marks every row that would have been read `SKIPPED` with reason `shared_ledger_above_700`. 700 itself does not skip. The threshold is not changed.

## Gate

Read-only. `window_start` is always 2026-11-30. The default end is 2026-12-21.

```text
python3 -m xbuzz gate --history history.jsonl --rows-dir rows --end 2026-12-21 --out gate.json
```

| Result | Exit | Output |
|---|---|---|
| Missing history, empty history, or `universe stamps` | 3 | `THIN, fails closed: B1/v4/v2 rows and stamped weekly B1 list not found (UNKNOWN). Not a measured shortfall.` and `fails_closed` true. |
| Every covering week is `MISSED` or `SNAPSHOT_FAILED` and its member list is empty | 3 | `THIN, fails closed: weekly B1 freeze MISSED/failed, list not found (UNKNOWN). Not a measured shortfall.` |
| Stamped history with a real list, including zero qualifying rows | 0 | `verdict` `USEFUL` or `THIN`, `fails_closed` false, `reading` `measured: USEFUL` or `measured: THIN` |
| Any other malformed input (`count`, `duplicate count`, `universe freeze`, `universe size`, `gate window`) | 2 | Class and message only. No verdict file. |

The command never writes into the history directory or the rows directory.

A first freeze on 2026-12-14 counts only rows dated that day through Dec 21, because membership is per date. The Nov 30 constant is unchanged. Two weekly snapshots in one history file are both used. A row counts only when its slug is in the latest list whose freeze day is on or before that row's date, so a collection that leaves at the second freeze loses that later day only. A `MISSED` or `SNAPSHOT_FAILED` week that still carries members is measured. One whose member list is empty is the second fails-closed sentence above.
