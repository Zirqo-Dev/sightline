# Collector coverage dictionary

Counts only. The tools next to this file do not price a book, score a label, or open a capture log. Figures below that come from the 23 Nov 2026 audit are that audit's findings. This file does not re-open desk-data, nft-data, or lst-count-data to check them again.

`tools/collector_audit.py` is a hand run. It has no schedule and it does not write. `tools/replay/extract_history.py` rebuilds lines from git history of fixtures. Running that extractor on real v6.5 desk-data is an outcome read and needs a later yes from the owner. v2 books stay refused.

## Series counts

A manifest file is `manifest-*.jsonl`. A snap file is `pool-snaps-*.jsonl`. `death-*.jsonl` is not opened. A row whose `type` is `obs`, `label`, `skip`, or `death` is not a coverage row. A `scan` header is counted aside, not as a candidate.

A row is priced when both `sol` and `token` are numbers. The lookup is the row, then `inputs`, then `reserve`. A missing number is a null reserve. `not_attempted` is a candidate whose `pool_lookup` is `not_attempted`. Shares are those counts over candidate rows or snap rows. They are not returns.

Observation span is per mint, on snap rows with a numeric `t_s`: last minus first, in hours. One snap is a span of 0. The report's median is the 0.5 quantile and p90 is the 0.9 quantile, linear between the sorted spans. Priced share is priced snap rows over snap rows.

The 23 Nov 2026 audit, about 22 Nov, reported 1,521 of 2,097 manifest rows `not_attempted` and without reserves, and a snap span with median 2.0 h and p90 2.01 h, with 311 of 812 snap rows carrying null reserves. Those live gaps are not fixed in this dictionary.

## Group (b) files

Logging only, and off unless the owner sets `SOLANA_DESK_COLLECT_EXT`. The files are `universe-snaps-*.jsonl` (B2), `long-follow-*.jsonl` (B3 and B4), and `ext-run-*.jsonl` (one row per scan). `ext-follow-state.json` is not a coverage file. This tool does not open it. None of these names start with `manifest-`, `pool-snaps-`, or `death-`.

A fallback price (`fallback_price_native`, `fallback_price_usd`, with `fallback_dex_id` and `fallback_src`) is indicative only. On a no_liquidity pool it is a stale last-trade quote. It is not a reserve price, it is not `k`, and it is not written into `pools[mint]["obs"]`. `fallback_liq_usd` is not stored. v2 pool-snaps are unchanged.

`ext_passes` sums the ext-run counters. `b4_fallback_present` and `b4_fallback_absent` count null-reserve B3 rows only, so their ratio is the B3 fallback share. A B2 row can still carry the same fields. `hook_errors` counts rows whose `outcome` is `hook_error`.

## Clean day

`ext_days` is one object per UTC day from `ext-run-*.jsonl`. The day is the row's `t_s` when that is a whole-second count, otherwise the date in the file name. Each object has `scans`, `mints.b2` and `mints.b3` (sums of `b2_read` and `b3_read`, the mints included in a sent call), `cap_left`, `stops` (`size`, `size_unknown`, and `other` for any other reason without copying the text), `flag_rejected`, `hook_errors`, `no_v2_header`, `v2_bytes` (the largest finite size that day, or null), and `skipped_lines` (ext-run lines that were not a usable row).

`clean_day(path, day, commits=None)` judges one UTC day. `day` is `YYYYMMDD`. `commits`, when the counts exist, maps that key to `{"v2": n, "scan": n}`: v2-log commits and scan commits. The verdict is `PASS` only when every item is `PASS`. Any `FAIL` makes the verdict `FAIL`. Missing comparison data is `UNKNOWN`, and `UNKNOWN` is never turned into `PASS`.

- `ext_parse` is `PASS` only when every ext-run line for that day parsed. A malformed line is skipped and does not abort the tool. That day is `UNKNOWN`. A line whose file name has no day, and whose own `t_s` is not a day, makes the verdict `UNKNOWN` as well.
- `ext_match` requires each manifest scan header of the day to have an ext-run row with the same run id (`scan_id`, or `run_id` when `scan_id` is absent). The id is a short token of letters and digits. Fewer ext-run rows than headers, or a header id with no matching row, is `FAIL`. A header with no usable id, or a skipped ext-run line on that day, is `UNKNOWN`. The report copies the counts, not the ids.
- `hook_errors`, `stopped`, `flag_rejected`, and `no_v2_header` pass only when that day has ext-run rows and the count is zero. `stopped` counts every stop reason, including `size_unknown`. No ext-run row for the day is `UNKNOWN`.
- `follow_stop` is that day's count of manifest scan headers with `follow_stop` set, against the maximum of the prior 7 UTC days, plus 1. A prior day with no header counts as zero only when at least one of those 7 days has a header. Otherwise the item is `UNKNOWN`.
- `follow_skipped_budget` is that day's sum against the prior 7-day daily maximum plus 1, with the same availability rule.
- `extra_calls_max` is that day's per-scan maximum of v2 `extra_calls`. It passes when it is at most the prior 7 days' daily maximum plus 1. The check is one-sided: a quieter day does not fail. No samples on either side is `UNKNOWN`.
- `commit_ratio` is that day's v2/scan, at least the minimum of the prior 7 daily ratios. A day whose ratio equals that floor passes. Missing any of those eight days is `UNKNOWN`.

The report does not copy mint ids.

`coverage` on that same day lists the 48 scheduled slot ids `0000`, `0030`, … `2330`. Each id is `present`, `missing`, `re-dispatched`, or `v2_dropped`. The denominator is those 48 ids. It is not the number of ext-run rows, scan headers, or commits. A slot is `present` when `scan_timing.jsonl` has that run id, or when `state.json` `slots` still lists it for that UTC day. A slot is `re-dispatched` when it is present and either that timing line has `redispatch` true or `slot_redispatch.json` lists the run id under `redispatches`, and it is not `v2_dropped`. A slot is `v2_dropped` when it is present and the same file lists it under `v2_dropped`: the v6.5 scan committed and the v2 log did not. That mark is written into the v6.5 commit before the push, so a later push failure cannot leave the slot re-dispatched with the v2 log missing. That slot is not re-dispatched and is not recovered. A mark with no committed scan stays `missing`. Counts of `present`, `missing`, `redispatched`, and `v2_dropped` add up to 48. `recovered` is the re-dispatched count only. The cap is 2 recovered slots in a UTC day. That cap is counting-only in this report (`recovered_cap` is 2, `recovered_cap_counting_only` is true). The redispatch workflow does not stop at 2. This report is included on the clean-day object as `coverage`. It does not change the clean-day verdict.

`python -m tools.collector_audit coverage --date YYYY-MM-DD [--data-root PATH]` prints that object. `python -m tools.collector_audit clean-day --date YYYY-MM-DD [--data-root PATH]` prints the verdict, including `coverage`. `--data-root` is the desk-data git checkout. Series files are read from `<data-root>/solana-desk/v2` when that directory exists, otherwise from the checkout root. The command runs `git log` there and counts commits per UTC day. A subject that starts with `desk scan v2 log` is a v2 commit. A subject that starts with `desk scan ` and is not a v2 commit is a v6.5 scan commit. The day is the UTC date in the subject when it has one, otherwise the committer date. Those counts are the `commits` map above. If git cannot be read, `commit_ratio` is `UNKNOWN`. The command does not write. A `FAIL` or `UNKNOWN` verdict is still a successful read; the JSON carries the verdict.

## Mint window (counts only)

First seen is the earliest manifest candidate `t_s` for that mint. A reserve read is a pool-snap in the next 24 h with numeric `sol` and `token` and no `error`. A fallback in that window is a numeric `fallback_price_native` or `fallback_price_usd` on a universe or long-follow row. Never looked up means no candidate in the window whose `pool_lookup` is anything but `not_attempted`. `no_price_24h` counts mints with neither a reserve read nor a fallback in the 24 h. The 60-minute lookup count uses the same lookup rule on a 60-minute window. Shares are those counts over mints. The report does not copy mint ids.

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

## Payload checks (SPD-151)

`tools/collector_checks.py` is a hand run. It has no schedule, it does not write, and it does not call RugCheck, DexScreener, or Jupiter. It does not replace the coverage counts above, and it does not apply desk skip floors.

This checks parsed response bodies only. It does not read HTTP status codes, so a RugCheck HTTP 400 is outside this module. It does not validate derived `desk-data` rows (manifest, pool-snap, or group (b) files). Those stay on the coverage tools.

The checker reads one in-memory payload (or a JSON file on the command line) and reports issue codes. Mint ids, pool ids, unknown keys, raw source strings, and other payload values stay out of the report.

- RugCheck report: object with `mint`, `score_normalised` (finite, 0..100), `rugged` (bool), `mintAuthority` and `freezeAuthority` (null or string), `topHolders` (list; each `pct` is 0..100), `markets` (list; `pubkey` and `marketType`; `lp.lpLockedPct` 0..100 when present), and `token.supply` / `token.decimals` (decimals 0..255). Optional `risks`, `price`, and holder counts are type-checked when present.
- DexScreener: a pair, a list of pairs, or an object with `pairs`. An empty list `[]` or `pairs` null is an issue, matching the collector shape check that an empty body is not a confirmed page. `{"pairs": []}` is a shaped page with no pairs. Each pair needs `chainId`, `dexId`, `pairAddress`, `baseToken.address`, `quoteToken.address`, and a positive `pairCreatedAt`. `priceNative`, `priceUsd`, and `liquidity.usd` / `base` / `quote` are finite and non-negative when present. Missing `liquidity` is allowed (bonding-curve pages often omit it). Txn windows are `m5`, `h1`, `h6`, and `h24`. `buys` and `sells` are non-negative whole numbers when present. An unknown window key is flagged and is not copied into the report.
- Jupiter quote: an empty object is a no-route body and passes. Otherwise the quote needs `inputMint`, `outputMint`, positive `inAmount` and `outAmount` (int or digit string), and a non-empty `routePlan` whose steps are objects. `priceImpactPct` is a fraction in 0..1 when present. `slippageBps` is 0..10000 when present.

`python -m tools.collector_checks --source rugcheck|dexscreener|jupiter [--file PATH]` prints the report. `--bundle` reads an object keyed by those source names and fails on any other key. The CLI refuses book names, `desk-data` paths, and `lst-count-data` paths before the file is opened. Exit 0 means the payload passed; exit 1 means it failed; exit 2 means the input could not be read (malformed JSON, non-UTF-8, a huge integer, deeply nested JSON, or a refused path).

## What this file does not do

The coverage command does not add a schedule. It does not open a real book to learn the schema. The book line follows `solana-desk/desk/fills.py` (`empty_book`, `load`, `paper_json`) and does not read `ledger.py` trade rows. A failed desk scan can be retried by `.github/workflows/solana-desk-redispatch.yml`. That workflow has no cron. It runs after the workflow named Solana desk scan completes with failure, timed_out, or startup_failure, for a schedule, workflow_dispatch, or repository_dispatch event, and only inside the same 30-minute slot. The scan does not start at or after 20 minutes into the slot. A commit or push at or after 29 minutes is not sent. cancelled runs are not retried. The 2-recovered-slots cap is counting-only here; that workflow does not enforce it.
