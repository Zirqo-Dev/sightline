# SPD-160: sampled Old Faithful block reads

Design spike, 2026-12-28. Documentation only.

This note describes how Sightline could later sample historical Solana blocks from the public Old Faithful CAR archive with HTTP byte-range requests, without downloading an epoch. It authorizes no code, no data pull, no schedule, no spend, and no change to the frozen Solana desk.

## Borrowed ideas only

SPD-160 borrows the idea of a sampled range read: look up one slot through the archive's indexes, fetch only the bytes that slot needs, and hash-check each piece. It does not adopt, fork, vendor, install, or depend on `njarzmik/faithful-reader`. No code, tests, CLI, or fixtures from that repository are copied here. A later implementation, if the owner ever approves one, would be original code written against the public Old Faithful file layout.

The same rule applies to the archive tooling itself. Old Faithful's reference implementation is AGPL-3.0 and the project still describes the format as RFC-stage. This spike does not copy that code either. A future reader must read the magic and the header of each hosted index and refuse a version it does not understand.

## What Sightline has today

The Solana replay path (`tools/replay`) reads bars that are already on disk: pool-reserve snapshots and the desk's own logs. It does not open the network, and it does not hold historical blocks. A mark is a reserve mid. That is enough for the frozen exit replay. It is not a record of what a slot contained.

Old Faithful publishes a finalized epoch as one CAR file plus indexes. The public docs describe a recent epoch CAR as several hundred gigabytes, and the Historical Data Atlas note on this archive records a typical epoch at about 0.5 to 0.8 TB. Those sizes are reported, not measured by Sightline. Downloading one epoch into a desk job is not a workable plan. A sampler is useful only when a written backtest needs slots the snapshot log does not have, and only for those slots.

## Archive objects a sampler would touch

Public docs: [Old Faithful](https://docs.old-faithful.net/), [OF1 files](https://docs.old-faithful.net/references/of1-files), [HTTP retrieval](https://docs.old-faithful.net/running-old-faithful/installation-and-setup/configuration-files/http), [indexes](https://docs.old-faithful.net/introduction/architecture/indexes), [CARs and CIDs](https://docs.old-faithful.net/introduction/architecture/cars-and-cids).

Each finalized epoch `E` is published under `https://files.old-faithful.net/E/`. The HTTP docs say that host supports range requests on the CAR. The objects a slot sample needs are:

| Object | Role | Fetch |
| --- | --- | --- |
| `epoch-E.cid` | Root CID, as text. Index file names include it. | One small GET, cached for the epoch. |
| `E.recap.yaml` | Epoch summary. Use it to confirm the epoch number and the slot range before any index read. | One small GET, cached. |
| `epoch-E.car` | Every node of the epoch. | Range reads only. Never a full GET. |
| slot-to-cid index | Slot number to the CID of that slot's block node. | Range reads of the header and one bucket. |
| cid-to-offset-and-size index | CID to the byte offset and size of that node's CAR section. | Range reads of the header and one bucket. |
| `epoch-E.sha256` | Digest of the whole CAR. | Not used. We never hold the file, so this digest cannot check a chunk. |

Out of scope, and not fetched: the signature index, the signature-exists index, the slot-to-blocktime index, and the address index (`gsfa`). The address index maps accounts to signatures. Pulling it would put account ids into the process for no gain a slot sample needs.

The in-progress epoch is not in the archive. The docs say a CAR is built from the end-of-epoch snapshot and is expected online about 10 to 20 hours after the epoch ends. The sampler refuses the current epoch and any epoch whose CAR or indexes return 404.

Mainnet epoch length in the published indexer is 432000 slots, so the epoch of slot `S` is `S // 432000`. The sampler still reads the epoch field from the index metadata and from the recap, and refuses the file if those disagree with the epoch in the URL.

The HTTP docs note that this public host does not currently serve split CAR pieces. The design targets the monolithic CAR plus range requests. If a later host serves only pieces, that is a new design, not a silent fallback.

## Index format, at the level a range read needs

The published indexes are compact index files. The reader does not download them. The lookup that public descriptions of this format support is:

1. Read the file header. Check the magic, the declared value size, the bucket count, and the metadata (`index_kind`, epoch). Refuse an unknown magic or a value size that does not match the index kind.
2. Read the bucket-header table once per index per epoch. Each bucket header is 16 bytes and names the bucket's entry count, hash length, hash domain, and absolute file offset.
3. Hash the lookup key to a bucket, range-read that one bucket, and scan its entries.

Published sizes, to be read from the header rather than assumed:

- slot-to-cid: key is an 8-byte little-endian slot; value is the raw CID bytes. The published writer uses a 36-byte CID value.
- cid-to-offset-and-size: key is the CID bytes; value is 9 bytes, a 48-bit little-endian offset and a 24-bit little-endian size.

A bucket match is a short hash of the key under that bucket's domain, not the full key. An absent key, including a skipped slot, can match some entry by chance. The sampler never treats an index hit as proof. The block node the hit leads to must be CID-verified and must carry the requested slot. If it is a verified block of a different slot, the requested slot is reported as skipped and the chance match is counted. The sampler does not walk backward slot by slot looking for a parent.

Reported sizes, not measured here: the slot index is about 16 MB, with a bucket table under a kilobyte; the CID index is gigabytes, with a bucket table of a few megabytes. Caching the two bucket tables, and the slot-index buckets actually touched, is the only index cache. The CID index body is never cached and never written to disk. Index cache stays in memory and is capped (see caps below).

## Lookup flow for one slot

The caller supplies an explicit slot list, or a deterministic plan (epoch, stride, count, seed). The sampler does not scan an epoch.

For slot `S`:

1. Compute epoch `E`. Refuse `S` if `E` is the in-progress epoch or is missing from the host.
2. GET `epoch-E.cid` and `E.recap.yaml` if they are not cached. Build the two index URLs from the root CID. Do not GET the CAR.
3. Confirm range support with a one-byte range on the CAR and on each index. Record `Content-Length`. A response of `200` to a Range request means the server ignored the range and is about to send the whole object. Close that connection without reading the body, and abort the run (`range_ignored`). This is the control that stops an accidental epoch download.
4. Look up `S` in the slot index. A miss, or a chance hit that leads to another slot, is a skipped slot. Skipped slots are recorded and are not retried as errors.
5. Look up the block CID in the CID index. Range-read that one CAR section. Verify the CID (next section). Decode only enough of the block node to confirm it is a block for slot `S`, and to read parent slot `P`, block time, and height.
6. If the backtest asked only for those block-node fields, stop. This is the cheap read.
7. If the backtest asked for the block body, locate the end of parent `P`'s block node with the same two index lookups. The candidate span starts at the end of that parent node and ends at the start of this block node. For the first block of an epoch, whose parent is in the previous epoch, the span starts after the CARv1 header. The header is read with a small range so its length is known rather than assumed.
8. Fetch the span in one Range request only if its size is inside the per-span cap. A span over the cap is not fetched. The slot is recorded as `span_over_cap` and the run stops that slot.
9. Split the span into CAR sections. Verify every section. Compare the verified CIDs with the links the block node names. If a linked CID is missing from the span, or the span is not contiguous, fail the slot. Do not fall back to reading the epoch, and do not switch to one request per transaction: a busy block has on the order of a thousand transactions, and that path blows the request cap.
10. Walk entries only far enough to emit the counts the backtest named. Instruction data, program logs, and swap labels are not decoded.

The contiguous-span step is a layout assumption, not a fact this spike measured. Public docs describe the DAG as epoch, then block, then transaction, and they document CID-to-offset lookup. They do not, in the pages cited above, promise that a block's other nodes sit in one byte range before the block node. The reported cost of about 15 requests and 3 MB per block holds only if that span read works. Before any code, an owner-approved single-slot probe has to show that the span contains the block's linked CIDs. If it does not, the cost model fails and SPD-160 is dropped.

## Per-chunk hash verification

A CARv1 section is a varint length, then that many bytes of CID followed by node data. The CID is a content address of the data. Verification:

1. Decode the CID. Require CIDv1 and a sha2-256 multihash. Any other hash function is a hard failure. Verification is not skipped for an unfamiliar codec.
2. Recompute SHA-256 over the node data only, not over the CID bytes, and compare it with the multihash inside the CID.
3. Require the section's CID to equal the CID that the index or the parent link named.
4. Require `Content-Range` to match the requested range, and the body length to equal that range. A short body, a long body, or a misplaced range is a failed read, not a parse attempt.

A mismatch discards the whole span. The bytes are not parsed. The range is retried once, because a torn read is possible. A second mismatch fails the slot and increments `cid_mismatch`. Unverified bytes never reach a decoder.

The whole-file `epoch-E.sha256` is not a substitute. A matching CID proves the bytes are the ones the archive committed to. It does not prove the chain is valid. This design does not recompute Proof of History and does not verify transaction signatures. Those checks are out of scope, and their absence is stated on any later output.

Index bytes are not content-addressed the way CAR sections are. An index read is accepted only when the header names the expected kind and epoch, the bucket offset lies inside the file's `Content-Length`, and the block node it leads to passes the CID check and the slot check above.

## Retry and rate limits

The host is a free public mirror. The sampler is a guest.

- One shared limiter for `files.old-faithful.net`. Index reads and CAR reads share it. Default pace: 2 requests per second. Concurrency: 1.
- HTTP 429: honor `Retry-After` when it is present. If it is absent, back off 2 s, 4 s, 8 s, then 16 s, with jitter. If `Retry-After` is longer than 120 seconds, abort the run. A desk job does not sleep for a quarter of an hour on a free host.
- HTTP 5xx, timeouts, and connection errors: at most 3 tries, exponential backoff, then fail the slot. Five consecutive slot failures abort the run.
- HTTP 404: do not retry. Mark the epoch or the object unavailable.
- HTTP 416: the offset is outside the object. Refetch `epoch-E.cid` once. If the root CID changed, drop the cached index headers for that epoch. A second 416 fails the slot.
- HTTP 200 on a Range request: abort the run as described above. Do not read the body.
- Other 4xx: do not retry.
- Timeouts: 10 s to connect, 30 s to read. A failed span is retried whole, not resumed. Both attempts count against the byte cap.
- No API key, no account, no secret. If the host starts requiring an account, that is a kill for SPD-160.

Counters printed at the end of a run, and kept if a later job writes a log: requests, bytes, 429s, retries, CID mismatches, chance index matches, skipped slots, spans over cap, and `range_ignored`. Those counters are the measurement the cost kill criterion needs. This spike does not produce them.

## Storage and bandwidth caps

A future run stops before a request that would pass a cap. Defaults for a first job, if one is ever approved:

| Cap | Default | Reason |
| --- | --- | --- |
| Bytes per slot | 8 MB target, 32 MB hard stop | The idea card reports about 3 MB per block. The hard stop sits far below an epoch. |
| Requests per slot | 40 | About 15 is the reported figure. 40 leaves room for a parent lookup and one retry, and still fails a per-transaction crawl. |
| Bytes per run | 100 MB | About 30 slots at the reported size. |
| Requests per run | 600 | About 30 slots at the reported request count, plus epoch headers. |
| Epochs touched per run | 2 | A window that crosses one epoch boundary. |
| Concurrency | 1 | |
| Index cache | 32 MB RAM, 0 bytes on disk | Bucket tables and touched slot-index buckets only. |
| Retained sample | The named slots only | No epoch mirror, no address index, no signature store. |

If one measured slot needs more than 16 MB or more than 40 requests, the run stops and SPD-160 is re-decided. That bar is the kill criterion "cost far above the reported figures," written as a number. The reported 15 requests and 3 MB stay labeled as reported until Sightline measures them.

Nothing in this design writes desk-data, and nothing is added to a workflow. If a later approved job ever writes a public file, that file holds slot, parent slot, block time, height, entry count, transaction count, skipped or failed reason, and the run counters. It does not hold transaction signatures, account ids, program data, or raw transactions. Public Solana forensics in this repo already publish aggregates only. A block sample follows that rule.

## What a later tool would not touch

A later change, only after the gates below, would be a read-only tool outside the scan path and outside `tools/replay`. It would not import into `desk.fills`, `desk.exits`, or the replay engine. It would not change v6.5 thresholds, fills, exits, or the 30-minute scan. It would not add a workflow. Historical blocks are a different input from logged reserve snapshots, and mixing them into a frozen book would change what that book means.

Swap labels are scoped out of this design. A verified block can expose accounts and raw instruction bytes. Turning those bytes into "this transaction swapped mint A for mint B on venue V" is a parser problem. SPD-161 is the separate parked card for a weekly check that scores a parser against pre/post balance changes. SPD-161 does not select a parser, does not add a schedule, and is not approved here. This design does not choose a parser and does not depend on SPD-161 shipping.

The fields this design can emit without a swap parser are slot, parent, block time, height, and, after a confirmed span read, entry count, tick count, transaction count, and failed-transaction count if metadata decoding is separately approved. Fee and compute-unit totals need metadata decode. Newer epochs store metadata as compressed protobuf; older epochs store it as bincode. That decode is a second scope decision, not part of the range-read design. Until a backtest names those fields, the sampler stops at the verified block node and the counts above.

## Prerequisites before any code

The owner has to give a separate yes before any of this becomes code, a data pull, a schedule, or an experiment. The Dec 9 plan order parked SPD-160 until a backtest needs old Solana block history. This document does not change that. Three gates are required, and all three have to be true:

1. **Archive licence and terms.** Confirm, in writing, that sampled HTTP range reads of the public CAR for a named research question are allowed, that no account is required, and what attribution or rate the host asks for. The software licence of the Old Faithful tooling (AGPL-3.0) is not a licence to copy the dataset and is not a statement of the host's terms. This spike did not find a separate terms page, and it did not fetch the archive. If the terms forbid sampled reads or require an account, drop SPD-160.
2. **Swap-parser selection, or an explicit scope-out.** Either the named backtest needs only the fields listed above, and swap labelling is written down as out of scope, or a parser is selected in a later owner-approved step. If a parser is selected, SPD-161's balance-diff check is the candidate quality gate for that parser: per venue, no secrets, and still no schedule unless the owner asks for one. A block sampler is not built so that a parser will have something to read.
3. **A concrete backtest need for historical blocks.** A written note has to name the decision the backtest would change, the slots or the epoch window, why pool snapshots, quotes, and the v2 manifests are not enough, the sample size, and the byte budget. It also has to say that the backtest will not refit frozen v6.5 thresholds. Today's replay answers what the frozen exit did on logged reserve mids. That question does not need this reader.

Until those three are true, the next action is none.

## Kill criteria

Drop SPD-160 if any of these hold:

- The archive terms forbid sampled reads or require an account.
- A measured slot costs far more than the reported 15 requests and 3 MB. The numeric stop in this design is 40 requests or 16 MB for one slot.
- The hosted CAR sections do not carry a sha2-256 CID over the section data, so the hash check in this note cannot be run.
- The contiguous span does not contain the block's linked nodes, and a node-by-node read cannot stay inside the request cap.
- No swap-labelling path exists and the backtest has no other use for the block fields this design can emit.

## Open checks, after a separate yes

These are not part of this pull request. They happen only if the owner approves a data pull, and only after the terms check:

- Read `Accept-Ranges` and `Content-Length` on one index and on one CAR, with a one-byte range, and abort if the host returns the full body.
- Read one present slot and one skipped slot. Publish request count and bytes.
- Confirm that the span for the present slot contains the CIDs the block node links.
- On a local synthetic fixture, flip one byte in a CAR section and confirm the CID check fails. Do not corrupt the public host to test this.
- Re-read the host terms on the day of the probe. The terms check in prerequisite 1 is not a one-time waiver.

## Non-goals

- No code, dependency, vendor tree, or copied reader.
- No full-epoch download, Filecoin retrieval, IPFS fetch, or address index.
- No workflow, cron, desk-data writer, or replay change.
- No instruction decode, swap label, signature verification, or Proof of History check.
- No secrets, and no publication of signatures or account ids.
