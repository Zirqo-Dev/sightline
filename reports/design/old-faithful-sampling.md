# SPD-160: sampled Old Faithful block reads

**DRAFT — pending confirmed archive terms; authorizes nothing**

Design spike, revised 2026-12-28. Documentation only.

This note describes how Sightline could later sample historical Solana blocks from the public Old Faithful CAR archive with HTTP byte-range requests, without downloading an epoch. It authorizes no code, no data pull, no schedule, no spend, and no change to the frozen Solana desk. The archive-terms precondition is still unmet, so this draft stays a draft.

## Borrowed ideas only

SPD-160 borrows the idea of a sampled range read: look up one slot through the archive's indexes, fetch only the bytes that slot needs, and hash-check each piece. It does not adopt, fork, vendor, install, or depend on `njarzmik/faithful-reader`. No code, tests, CLI, or fixtures from that repository are copied here. A later implementation, if the owner ever approves one, would be original code written against the public Old Faithful file layout.

The same rule applies to the archive tooling itself. Old Faithful's reference implementation is AGPL-3.0 and the project still describes the format as RFC-stage. This spike does not copy that code either.

## What Sightline has today

The Solana replay path (`tools/replay`) reads bars that are already on disk: pool-reserve snapshots and the desk's own logs. It does not open the network, and it does not hold historical blocks. A mark is a reserve mid. That is enough for the frozen exit replay. It is not a record of what a slot contained.

Old Faithful publishes a finalized epoch as one CAR file plus indexes. The public docs describe a recent epoch CAR as several hundred gigabytes, and the Historical Data Atlas note on this archive records a typical epoch at about 0.5 to 0.8 TB. Those sizes are reported, not measured by Sightline. Downloading one epoch into a desk job is not a workable plan. A sampler is useful only when a written backtest needs slots the snapshot log does not have, and only for those slots.

## Archive objects a sampler would touch

Public docs: [Old Faithful](https://docs.old-faithful.net/), [OF1 files](https://docs.old-faithful.net/references/of1-files), [HTTP retrieval](https://docs.old-faithful.net/running-old-faithful/installation-and-setup/configuration-files/http), [indexes](https://docs.old-faithful.net/introduction/architecture/indexes), [CARs and CIDs](https://docs.old-faithful.net/introduction/architecture/cars-and-cids).

Each finalized epoch `E` is published under `https://files.old-faithful.net/E/`. The HTTP docs say that host supports range requests on the CAR. The objects a slot sample needs are:

| Object | Role | Fetch |
| --- | --- | --- |
| `epoch-E.cid` | Root CID, as text. Logged on every sample. Legacy index file names include it. | One small GET, cached for the epoch. |
| `E.recap.yaml` | Epoch summary. Use it to confirm the epoch number and the slot range before any index read. | One small GET, cached. |
| `epoch-E.car` | Every node of the epoch. | Range reads only. Never a full GET. |
| `epoch-E-slot-ranges.raw` | Primary index from epoch 1020 onward. One 12-byte record per slot. | A 12-byte range read per slot, or the whole file once per epoch. |
| slot-to-cid index | Legacy fallback, pre-epoch 1020 only. Slot number to the CID of that slot's block node. | Range reads of the header and one bucket. |
| cid-to-offset-and-size index | Legacy fallback, pre-epoch 1020 only. CID to the byte offset and size of that node's CAR section. | Range reads of the header and one bucket. |
| `epoch-E.sha256` | Digest of the whole CAR. | Not used. We never hold the file, so this digest cannot check a chunk. |

Out of scope, and not fetched: the signature index, the signature-exists index, the slot-to-blocktime index, and the address index (`gsfa`). The address index maps accounts to signatures. Pulling it would put account ids into the process for no gain a slot sample needs.

The in-progress epoch is not in the archive. The docs say a CAR is built from the end-of-epoch snapshot and is expected online about 10 to 20 hours after the epoch ends. The sampler refuses the current epoch and any epoch whose CAR returns 404.

Mainnet epoch length in the published indexer is 432000 slots, so the epoch of slot `S` is `S // 432000`, and the record index inside the epoch is `S % 432000`. The sampler still reads the epoch from the recap and refuses the file if that disagrees with the epoch in the URL.

The HTTP docs note that this public host does not currently serve split CAR pieces. The design targets the monolithic CAR plus range requests. If a later host serves only pieces, that is a new design, not a silent fallback.

## Primary index: `slot-ranges.raw`

From epoch 1020 (August 2026), the index a sampler uses first is `{E}/epoch-{E}-slot-ranges.raw`. Old Faithful deprecated the legacy `slot-to-cid` and `cid-to-offset-and-size` indexes at that epoch. This draft treats those two files as unpublished for the primary path from epoch 1020 onward.

A HEAD on 2026-12-28, with no body downloaded, found `epoch-E-slot-ranges.raw` for epochs 1019, 1020, and 1115. Each response had `Content-Length: 5184000` and `Accept-Ranges: bytes`. 432000 slots times 12 bytes is 5,184,000 bytes, so the file is one fixed record per slot and the "~5 MB" size is that exact length. The same HEAD still received `200` for the legacy index names on those three epochs. The announced sunset and the objects the host still serves do not match. The sampler follows the sunset for the primary path: epoch 1020 and later use `slot-ranges.raw`. It does not treat a leftover legacy file as the primary index. If `slot-ranges.raw` returns 404 for an epoch at or after 1020, that epoch is unavailable. The legacy pair is not a silent substitute there.

Those Dec 28 HEAD requests to `files.old-faithful.net` were header-only checks taken outside the approved PR-build-only scope, and they must not be repeated.

Record layout, little-endian, addressed by slot inside the epoch:

- Bytes 0–7: CAR offset, `u64`.
- Bytes 8–11: length, `u32`.
- The record for slot `S` starts at byte `(S % 432000) * 12`.
- A zero length means the slot was skipped. A zero-length record with a nonzero offset is a malformed index, and the slot fails.

The file has no magic header and no per-record hash. A reader accepts it only when `Content-Length` is exactly 5,184,000. The offset and length are not trusted until the CAR bytes they name pass the checks below.

Published descriptions of this file say the range covers every node of that slot: transactions, entries, rewards, and the block node. This spike did not decode a block, so a later owner-approved probe still has to confirm that the range contains the block node for the requested slot.

## Legacy fallback, pre-epoch 1020 only

For an epoch before 1020, the sampler uses `slot-ranges.raw` when that file is present. The HEAD above found it on epoch 1019. If it is absent, the fallback is the legacy pair:

- `epoch-E-{root}-mainnet-slot-to-cid.index`
- `epoch-E-{root}-mainnet-cid-to-offset-and-size.index`

Those files are compact indexes. The reader does not download them. The lookup is:

1. Read the file header. Check the magic, the declared value size, the bucket count, and the metadata (`index_kind`, epoch). Refuse an unknown magic or a value size that does not match the index kind.
2. Read the bucket-header table once per index per epoch. Each bucket header is 16 bytes and names the bucket's entry count, hash length, hash domain, and absolute file offset.
3. Hash the lookup key to a bucket, range-read that one bucket, and scan its entries.

Published sizes, to be read from the header rather than assumed:

- slot-to-cid: key is an 8-byte little-endian slot; value is the raw CID bytes. The published writer uses a 36-byte CID value.
- cid-to-offset-and-size: key is the CID bytes; value is 9 bytes, a 48-bit little-endian offset and a 24-bit little-endian size.

A bucket match is a short hash of the key under that bucket's domain, not the full key. An absent key, including a skipped slot, can match some entry by chance. The sampler never treats an index hit as proof. The block node the hit leads to must be CID-verified and must carry the requested slot. If it is a verified block of a different slot, the requested slot is reported as skipped and the chance match is counted.

On the HEAD above, the epoch 1019 slot-to-cid index was about 16.8 MB and the cid-to-offset-and-size index was about 17.3 GB. Those are `Content-Length` values, not downloads. The CID index body is never cached and never written to disk.

## Lookup flow for one slot

The caller supplies an explicit slot list, or a deterministic plan (epoch, stride, count, seed). The sampler does not scan an epoch.

For slot `S`:

1. Compute epoch `E`. Refuse `S` if `E` is the in-progress epoch or is missing from the host.
2. GET `epoch-E.cid` and `E.recap.yaml` if they are not cached. Record the root CID. Do not GET the CAR.
3. Confirm range support with a one-byte range on the CAR and on the index this epoch will use. Record `Content-Length`. A response of `200` to a Range request means the server ignored the range and is about to send the whole object. Close that connection without reading the body, and abort the run (`range_ignored`). This is the control that stops an accidental epoch download. The one exception is a deliberate whole-file GET of `slot-ranges.raw`, and only when its `Content-Length` is exactly 5,184,000 and that download fits the run budget.
4. Choose the index. Epoch 1020 and later: `slot-ranges.raw` only. Epoch before 1020: `slot-ranges.raw` if present, otherwise the legacy pair.
5. Primary path: range-read the 12-byte record at `(S % 432000) * 12`, or read that record from the cached file. A zero length is a skipped slot. Skipped slots are recorded and are not retried as errors. Otherwise the CAR range is `offset` through `offset + length - 1`.
6. Refuse the CAR range before the request if `length` is greater than the 16 MB per-slot hard stop. Record `span_over_cap`.
7. Range-read that CAR span. Require `Content-Range` to match the request and the body length to equal the range. Split the span into CAR sections and verify every section CID. On the primary path, the block node is the Block-kind section whose CID is the CID stored in that section (SHA-256 recomputed over its data). Its decoded slot must equal `S`. On the legacy path, its CID must also equal the CID returned by slot-to-cid. A missing block node, a CID failure, or a slot mismatch fails the slot. Unverified bytes are not parsed.
8. If the backtest asked only for block-node fields, stop after that decode: slot, parent, block time, and height.
9. If the backtest asked for the block body, walk the verified sections only far enough to emit the counts the backtest named. Instruction data, program logs, and swap labels are not decoded.

Legacy fallback path, only for an epoch before 1020 that has no `slot-ranges.raw`:

1. Look up `S` in the slot index, then look up that CID in the CID index, then range-read the block-node section and verify it.
2. If the backtest needs the block body, the candidate span starts at the end of the parent block node and ends at the start of this block node. That contiguous span is a layout assumption. It is not used on the primary path, because `slot-ranges.raw` already names the slot's byte range.
3. On the legacy path, the block node's CID must equal the CID returned by slot-to-cid, and its decoded slot must equal `S`. A span over 16 MB is not fetched.

## Per-chunk hash verification

`slot-ranges.raw` carries no hash. The CAR section is the check.

A CARv1 section is a varint length, then that many bytes of CID followed by node data. The CID is a content address of the data. Verification:

1. Decode the CID. Require CIDv1 and a sha2-256 multihash. Any other hash function is a hard failure. Verification is not skipped for an unfamiliar codec.
2. Recompute SHA-256 over the node data only, not over the CID bytes, and compare it with the multihash inside the CID.
3. On the primary path, the block node is the Block-kind section whose CID is the CID stored in that section (SHA-256 recomputed over its data). Its decoded slot must equal `S`. On the legacy path, its CID must also equal the CID returned by slot-to-cid.
4. Require `Content-Range` to match the requested range, and the body length to equal that range. A short body, a long body, or a misplaced range is a failed read, not a parse attempt.

A mismatch discards the whole span. The bytes are not parsed. The range is retried once, because a torn read is possible. A second mismatch fails the slot and increments `cid_mismatch`. Unverified bytes never reach a decoder.

The whole-file `epoch-E.sha256` is not a substitute. A matching CID proves the bytes are the ones the archive committed to. It does not prove the chain is valid. This design does not recompute Proof of History and does not verify transaction signatures. Those checks are out of scope, and their absence is stated on any later output.

## Reproducibility log

A later run, if one is ever approved, logs these fields for every slot it touches. A sample that omits any of them is not reproducible and is discarded.

| Field | What is recorded |
| --- | --- |
| Epoch root CID | The text of `epoch-E.cid` for that epoch. |
| Index format | `slot-ranges.raw`, or the legacy pair when the pre-1020 fallback was used. |
| HTTP byte range | The URL, the `Range` request, and the `Content-Range` response, for the index read and for the CAR read. |
| Block CID | The CID of the block node, taken from the verified CAR section. |
| Requested slot | The slot the caller asked for. |
| Decoded slot | The slot decoded from that block node. It must equal the requested slot. |

The log does not hold transaction signatures, account ids, or raw transactions.

## Retry and rate limits

The host is a free public mirror. The sampler is a guest.

- One shared limiter for `files.old-faithful.net`. Index reads and CAR reads share it. Default pace: 2 requests per second. Concurrency: 1.
- HTTP 429: honor `Retry-After` when it is present. If it is absent, back off 2 s, 4 s, 8 s, then 16 s, with jitter. If `Retry-After` is longer than 120 seconds, abort the run. A desk job does not sleep for a quarter of an hour on a free host.
- HTTP 5xx, timeouts, and connection errors: at most 3 tries, exponential backoff, then fail the slot. Five consecutive slot failures abort the run.
- HTTP 404: do not retry. Mark the epoch or the object unavailable.
- HTTP 416: the offset is outside the object. Refetch `epoch-E.cid` once. If the root CID changed, drop the cached index for that epoch. A second 416 fails the slot.
- HTTP 200 on a Range request: abort the run as described above. Do not read the body.
- Other 4xx: do not retry.
- Timeouts: 10 s to connect, 30 s to read. A failed span is retried whole, not resumed. Both attempts count against the byte cap.
- No API key, no account, no secret. If the host starts requiring an account, that is a kill for SPD-160.

Counters printed at the end of a run, and kept if a later job writes a log: requests, bytes, 429s, retries, CID mismatches, skipped slots, spans over cap, and `range_ignored`. Those counters are the measurement the cost kill criterion needs. This spike does not produce them.

## Storage and bandwidth caps

A future run stops before a request that would pass a cap. There is one per-slot byte cap. The earlier draft named both a 16 MB kill line and a 32 MB hard stop. Those two numbers disagreed. The 32 MB hard stop is withdrawn. 16 MB is the hard stop and the kill line.

Index-file bytes count toward the per-run budget. They do not count toward the per-slot CAR cap.

- Per-slot CAR bytes are the CAR body bytes fetched for that slot, including a retry of the same span. The 8 MB target and the 16 MB hard stop apply to those bytes only.
- Per-run bytes are every byte the run downloads: CAR spans, `slot-ranges.raw` (5,184,000 bytes if the whole file is fetched, otherwise only the 12-byte records actually read), `epoch-E.cid`, the recap, and any legacy index range reads. A whole `slot-ranges.raw` download counts once per epoch, against the 100 MB run budget, not against each slot. A run that spans 2 epochs and fetches both whole index files spends 10,368,000 index bytes before any CAR read, so fewer slots fit than in a one-epoch run.
- A slot whose indexed `length` is already over 16 MB is not fetched. A slot whose measured CAR bytes exceed 16 MB, or whose request count exceeds 40, stops the run and SPD-160 is re-decided.

| Cap | Default | Reason |
| --- | --- | --- |
| CAR bytes per slot | 8 MB target, 16 MB hard stop | The idea card reports about 3 MB per block. 16 MB is also the kill line. |
| Requests per slot | 40 | The primary path is one index read and one CAR read, plus a retry. 40 still fails a per-transaction crawl. |
| Bytes per run | 100 MB, index bytes included | About 30 slots with one epoch, fewer if two whole index files are fetched. If only the 12-byte records are read, those record bytes count and the whole-file size does not. |
| Requests per run | 600 | About 30 slots, plus epoch headers. |
| Epochs touched per run | 2 | A window that crosses one epoch boundary. |
| Concurrency | 1 | |
| Index cache | 32 MB RAM, 0 bytes on disk | One `slot-ranges.raw` file is 5,184,000 bytes and fits. Legacy bucket tables fit too. |
| Retained sample | The named slots only | No epoch mirror, no address index, no signature store. |

The reported 15 requests and 3 MB stay labeled as reported until Sightline measures them. That report was for the older reader path. The primary path is expected to use fewer requests, and that expectation is not a measurement.

Nothing in this design writes desk-data, and nothing is added to a workflow. If a later approved job ever writes a public file, that file holds the reproducibility fields above, plus parent slot, block time, height, entry count, transaction count, skipped or failed reason, and the run counters. It does not hold transaction signatures, account ids, program data, or raw transactions. Public Solana forensics in this repo already publish aggregates only. A block sample follows that rule.

## What a later tool would not touch

A later change, only after the gates below, would be a read-only tool outside the scan path and outside `tools/replay`. It would not import into `desk.fills`, `desk.exits`, or the replay engine. It would not change v6.5 thresholds, fills, exits, or the 30-minute scan. It would not add a workflow. It would not call Orca, a Solana RPC, or Helius. Historical blocks are a different input from logged reserve snapshots, and mixing them into a frozen book would change what that book means.

Swap labels are scoped out of this design. A verified block can expose accounts and raw instruction bytes. Turning those bytes into "this transaction swapped mint A for mint B on venue V" is a parser problem. SPD-161 is the separate parked card for a weekly check that scores a parser against pre/post balance changes. SPD-161 does not select a parser, does not add a schedule, and is not approved here. This design does not choose a parser and does not depend on SPD-161 shipping.

The fields this design can emit without a swap parser are slot, parent, block time, height, and, after a confirmed range read, entry count, tick count, transaction count, and failed-transaction count if metadata decoding is separately approved. Fee and compute-unit totals need metadata decode. Newer epochs store metadata as compressed protobuf; older epochs store it as bincode. That decode is a second scope decision, not part of the range-read design. Until a backtest names those fields, the sampler stops at the verified block node and the counts above.

## Prerequisites before any code

The owner has to give a separate yes before any of this becomes code, a data pull, a schedule, or an experiment. The Dec 9 plan order parked SPD-160 until a backtest needs old Solana block history. This document does not change that. The archive-terms gate is unmet, which is why the status line says draft. Three gates are required, and all three have to be true:

1. **Archive licence and terms.** Confirm, in writing, that sampled HTTP range reads of the public CAR for a named research question are allowed, that no account is required, and what attribution or rate the host asks for. The software licence of the Old Faithful tooling (AGPL-3.0) is not a licence to copy the dataset and is not a statement of the host's terms. The Dec 28 HEAD requests named above were outside the approved scope and must not be repeated. This draft did not download a CAR body or a block, and it did not find a separate terms page. If the terms forbid sampled reads or require an account, drop SPD-160.
2. **Swap-parser selection, or an explicit scope-out.** Either the named backtest needs only the fields listed above, and swap labelling is written down as out of scope, or a parser is selected in a later owner-approved step. If a parser is selected, SPD-161's balance-diff check is the candidate quality gate for that parser: per venue, no secrets, and still no schedule unless the owner asks for one. A block sampler is not built so that a parser will have something to read.
3. **A concrete backtest need for historical blocks.** A written note has to name the decision the backtest would change, the slots or the epoch window, why pool snapshots, quotes, and the v2 manifests are not enough, the sample size, and the byte budget. It also has to say that the backtest will not refit frozen v6.5 thresholds. Today's replay answers what the frozen exit did on logged reserve mids. That question does not need this reader.

Until those three are true, the next action is none.

## Kill criteria

Drop SPD-160 if any of these hold:

- The archive terms forbid sampled reads or require an account.
- A measured slot costs far more than the reported 15 requests and 3 MB. The numeric stop is the same as the hard stop: 40 requests or 16 MB of CAR bytes for one slot.
- The hosted CAR sections do not carry a sha2-256 CID over the section data, so the hash check in this note cannot be run.
- `slot-ranges.raw` is missing for an epoch at or after 1020.
- A decoded block node's slot does not match the requested slot, or the range named by `slot-ranges.raw` does not contain that block node.
- On the legacy fallback, the contiguous span does not contain the block's linked nodes, and a node-by-node read cannot stay inside the request cap.
- No swap-labelling path exists and the backtest has no other use for the block fields this design can emit.

## Open checks, after a separate yes

These are not part of this pull request. They happen only if the owner approves a data pull, and only after the terms check:

- Read `Accept-Ranges` and `Content-Length` on `slot-ranges.raw` and on one CAR, with a one-byte range, and abort if the host returns the full body to a range request.
- Read one present slot and one skipped slot through `slot-ranges.raw`. Publish request count and bytes, including whether the index bytes were a 12-byte range or the whole 5,184,000-byte file.
- Confirm that the range for the present slot contains the block node, and that the decoded slot and block CID match the log.
- On a local synthetic fixture, flip one byte in a CAR section and confirm the CID check fails. Do not corrupt the public host to test this.
- Re-read the host terms on the day of the probe. The terms check in prerequisite 1 is not a one-time waiver.

## Non-goals

- No code, dependency, vendor tree, or copied reader.
- No full-epoch download, Filecoin retrieval, IPFS fetch, or address index.
- No workflow, cron, desk-data writer, replay change, Orca call, RPC call, or Helius call.
- No instruction decode, swap label, signature verification, or Proof of History check.
- No secrets, and no publication of signatures or account ids.
