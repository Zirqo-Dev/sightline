# Collector coverage dictionary

Counts only. The tools next to this file do not price a book, score a label, or open a capture log. Figures below that come from the 23 Nov 2026 audit are that audit's findings. This file does not re-open desk-data, nft-data, or lst-count-data to check them again.

`tools/collector_audit.py` is a hand run. It has no schedule and it does not write. `tools/replay/extract_history.py` rebuilds lines from git history of fixtures. Running that extractor on real v6.5 desk-data is an outcome read and needs a later yes from the owner. v2 books stay refused.

## Series counts

A manifest file is `manifest-*.jsonl`. A snap file is `pool-snaps-*.jsonl`. `death-*.jsonl` is not opened. A row whose `type` is `obs`, `label`, `skip`, or `death` is not a coverage row. A `scan` header is counted aside, not as a candidate.

A row is priced when both `sol` and `token` are numbers. The lookup is the row, then `inputs`, then `reserve`. A missing number is a null reserve. `not_attempted` is a candidate whose `pool_lookup` is `not_attempted`. Shares are those counts over candidate rows or snap rows. They are not returns.

Observation span is per mint, on snap rows with a numeric `t_s`: last minus first, in hours. One snap is a span of 0. The report's median is the 0.5 quantile and p90 is the 0.9 quantile, linear between the sorted spans. Slot coverage here is priced snap rows over snap rows.

The 23 Nov 2026 audit, about 22 Nov, reported 1,521 of 2,097 manifest rows `not_attempted` and without reserves, and a snap span with median 2.0 h and p90 2.01 h, with 311 of 812 snap rows carrying null reserves. Those live gaps are not fixed in this dictionary.

## Who each field is for

| Field | Fetched for |
|---|---|
| Manifest `mint`, `pool_lookup` | Every candidate the scan listed, including `not_attempted` |
| Manifest reserves and `inputs` | Candidates the scan looked up. A `not_attempted` row has no reserve fetch |
| Snap `sol`, `token`, `t_s` | Mints that were followed after first seen. Not the full candidate list |
| Prefilter `id`, `ticker`, `unit`, `price_ada`, `ada_side`, `mcap_ada`, `verdict` | The `results` universe below |
| Prefilter `holders` on a launch row | Only when `ada_side` passes the depth gate, and the lookup is capped |
| Death label | A judged outcome (SH-07). Not a coverage field |
| Book cash, equity, PnL | A judged paper outcome. The extractor does not copy these numbers |
| LST `captured`, `slot`, `expected_slots` | Counts on `status.json` only |

Cardano prefilter `results` are two sets written into `solada-prefilter/last-run.json`: launches under 48 h that have a pool or curve, and tracked coins. That is the universe label on each extracted line. Launch-row `holders` are not fetched for every launch. Tracked rows are the other set. Their holder read is for the kill line and is still page-capped. The extractor keeps `id`, `ticker`, `unit`, `price_ada`, `ada_side`, `mcap_ada`, `holders`, and `verdict`. It drops every other key.

## LST coverage

Read `status.json` only. Do not walk the tree and do not open `captures.jsonl`. A missing `status.json` is `MISSING`.

Elapsed coverage is captured divided by slots elapsed so far. The full-window fraction is captured divided by the full window on that file. The tool never uses the full window as the elapsed denominator.

On a file written by the counter, `captured` is the capture-row count, `slot` is whole hours from T0, and `expected_slots` is 336. After the window closes, `coverage.expected` is 336 times the frozen set size. The coverage tool uses an explicit `elapsed` or `elapsed_slots` when the file has one, otherwise `slot`. It uses an explicit `window` or `window_slots` when the file has one, otherwise `expected_slots`, otherwise `coverage.expected` when `coverage` is an object. It does not multiply by the set size and it does not print token identifiers.

The 23 Nov 2026 audit reported 207/336 (61.6%). That used the full window. At that read, 210 slots had elapsed, so elapsed coverage was 207/210 (98.6%). The prereg's 70% rule is about the finished window, not about a mid-window reading that still has the full 336 in the denominator. This tool reports both ratios and does not emit BLOCKED.

T0 `2026-11-14T21:00Z` and window end `2026-11-28T21:00Z` are the frozen values the audit read from `status.json` at 15:17Z on 23 Nov 2026. The token set stays frozen. This dictionary does not move them.

## Blinded outcomes

These are judged-test outcomes. The coverage tool does not tally them. The extractor does not print them.

- Death labels (SH-07, pool death within 2 h). `death-*.jsonl` and rows typed `obs`, `label`, `skip`, or `death`.
- Paper books: `positions.json`, `paper.json`, and the trade ledger. v6.5 book counts can be rebuilt from git only at or after `2026-11-25T15:00:00Z`. Cash and PnL stay off the line.
- Every `solana-desk/v2` book path, including a symlink or realpath into that tree, including after that cutoff.
- LST captures and the locked keys `onset` and `d_bps`. A file whose text has those keys is refused. The value is not parsed and not printed.

Book names and `lst-count-data` are refused before the file is opened, except the one `status.json` read above. No flag and no environment variable lifts a refuse. If the UTC clock cannot be read, the extractor refuses.

## What this file does not do

It does not change a collector, a workflow, or the site. It does not add a schedule. It does not open a real book to learn the schema. The book line follows `solana-desk/desk/fills.py` (`empty_book`, `load`, `paper_json`) and does not read `ledger.py` trade rows.
