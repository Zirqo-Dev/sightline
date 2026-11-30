"""CLI for the box routine. Payloads in, public rows out. No network and no schedule."""
from __future__ import annotations

import argparse
import json
import os
import sys

from .public import PublicError, assert_public
from .run import execute_run
from .stamps import DAILY_READ_CAP
from .universe import freeze_week


def main(argv=None):
    parser = argparse.ArgumentParser(prog="xbuzz", description="NH-05 option B xbuzz log")
    sub = parser.add_subparsers(dest="cmd", required=True)

    freeze = sub.add_parser("freeze", help="freeze universe B for this Monday-started week")
    freeze.add_argument("--now", required=True)
    freeze.add_argument("--previous", required=True)
    freeze.add_argument("--primary")
    freeze.add_argument("--fallback")
    freeze.add_argument("--history", required=True)
    freeze.add_argument("--out", required=True)

    run = sub.add_parser("run", help="score one day from a prefetched public-read payload")
    run.add_argument("--date", required=True)
    run.add_argument("--universe", required=True)
    run.add_argument("--payload", required=True)
    run.add_argument("--prior")
    run.add_argument("--state")
    run.add_argument("--out", required=True)
    run.add_argument("--ledger", required=True)
    run.add_argument("--state-out")
    run.add_argument("--budget", type=int, default=40)
    run.add_argument("--shared-reads", type=int, default=0)
    run.add_argument("--window-start")
    run.add_argument("--window-end")

    args = parser.parse_args(argv)
    try:
        if args.cmd == "freeze":
            return _freeze(args)
        return _run(args)
    except (OSError, ValueError, PublicError, json.JSONDecodeError) as exc:
        print("xbuzz: %s" % type(exc).__name__, file=sys.stderr)
        return 2


def _load(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def _load_jsonl(path):
    if not path or not os.path.exists(path):
        return []
    rows = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def _replace(path, text):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(tmp, path)


def _write(path, doc):
    assert_public(doc)
    _replace(path, json.dumps(doc, indent=2, sort_keys=True) + "\n")


def _write_jsonl(path, rows):
    for row in rows:
        assert_public(row)
    _replace(path, "".join(json.dumps(row, sort_keys=True) + "\n" for row in rows))


def _append(path, doc):
    assert_public(doc)
    line = json.dumps(doc, sort_keys=True) + "\n"
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(line)


def _freeze(args):
    previous = _load(args.previous)
    history = _load_jsonl(args.history)
    sources = {}
    if args.primary:
        sources["primary"] = _load(args.primary)
    if args.fallback:
        sources["fallback"] = _load(args.fallback)
    result = freeze_week(args.now, sources, previous, history)
    snapshot = result["snapshot"]
    if result["appended"] and snapshot is not None:
        _append(args.history, snapshot)
    if snapshot is not None:
        _write(args.out, snapshot)
    status = result["status"]
    source = snapshot.get("source") if isinstance(snapshot, dict) else None
    count = len(snapshot.get("members") or []) if isinstance(snapshot, dict) else 0
    print("status=%s source=%s members=%s" % (status, source, count))
    return 0


def _run(args):
    if args.budget < 0 or args.budget > DAILY_READ_CAP:
        raise ValueError("budget")
    snapshot = _load(args.universe)
    payloads = _load(args.payload)
    prior = _load_jsonl(args.prior) if args.prior else []
    state = _load(args.state) if args.state else {}
    result = execute_run(
        snapshot,
        payloads,
        args.date,
        budget=args.budget,
        shared_reads=args.shared_reads,
        prior_rows=prior,
        state=state,
        window_start=args.window_start,
        window_end=args.window_end,
    )
    _write_jsonl(args.out, result["rows"])
    _write(args.ledger, result["ledger"])
    if args.state_out:
        _write(args.state_out, result["state"])
    print("rows=%s reads=%s" % (len(result["rows"]), result["ledger"]["reads_issued"]))
    return 0
