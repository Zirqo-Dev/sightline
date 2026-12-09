"""CLI for the box routine. Payloads in, public rows out. No network and no schedule."""
from __future__ import annotations

import argparse
import glob
import json
import os
import sys

from .public import PublicError, assert_public
from .run import _run_date, _window, counts_for_gate, execute_run, plan_reads
from .stamps import DAILY_READ_CAP
from .universe import freeze_week

# Challenger, Dec 9: absent B inputs are not a measured zero.
FAILS_CLOSED_READING = (
    "THIN, fails closed: B1/v4/v2 rows and stamped weekly B1 list not found (UNKNOWN). "
    "Not a measured shortfall."
)
# A stamped week whose list is empty because the freeze was missed or failed
# is also not a measured shortfall. counts_for_gate is not changed for this.
MISSED_LIST_READING = (
    "THIN, fails closed: weekly B1 freeze MISSED/failed, list not found (UNKNOWN). "
    "Not a measured shortfall."
)
GATE_WINDOW_START = "2026-11-30"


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
    run.add_argument(
        "--shared-reads",
        type=int,
        default=0,
        help=(
            "X reads already used this UTC day: the option A reads_used sum for that date. "
            "The ledger records the passed value as shared_reads_today. "
            "A value above 700 skips the day. The threshold is not changed."
        ),
    )
    run.add_argument("--window-start")
    run.add_argument("--window-end")
    run.add_argument(
        "--refuse-existing",
        action="store_true",
        help="exit before any write if the rows, ledger, or state-out file already exists",
    )

    plan = sub.add_parser("plan", help="list today's first and recheck reads from a frozen universe")
    plan.add_argument("--date", required=True)
    plan.add_argument("--universe", required=True)
    plan.add_argument("--state")
    plan.add_argument("--prior")
    plan.add_argument("--budget", type=int, default=40)
    plan.add_argument("--out", required=True)

    gate = sub.add_parser("gate", help="read-only Dec 21 verdict from stamped history and daily rows")
    gate.add_argument("--history", required=True)
    gate.add_argument("--rows-dir", required=True)
    gate.add_argument("--rows-glob", default="rows_*.jsonl")
    gate.add_argument("--end", default="2026-12-21")
    gate.add_argument("--out", required=True)

    args = parser.parse_args(argv)
    try:
        if args.cmd == "freeze":
            return _freeze(args)
        if args.cmd == "plan":
            return _plan(args)
        if args.cmd == "gate":
            return _gate(args)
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


def _refuse_existing(paths):
    for path in paths:
        if path and os.path.exists(path):
            raise ValueError("exists")


def _run(args):
    if getattr(args, "refuse_existing", False):
        _refuse_existing((args.out, args.ledger, args.state_out))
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


def _task_out(task, queries):
    return {
        "slug": task.get("slug"),
        "kind": task.get("kind"),
        "rank": task.get("rank"),
        "query": queries.get(task.get("slug")),
    }


def _plan(args):
    snapshot = _load(args.universe)
    members = snapshot.get("members") if isinstance(snapshot, dict) else []
    if not isinstance(members, list):
        members = []
    state = _load(args.state) if args.state else {}
    prior = _load_jsonl(args.prior) if args.prior else []
    planned = plan_reads(members, args.date, full_slugs=[], budget=args.budget, state=state, prior_rows=prior)
    queries = {}
    for member in members:
        if isinstance(member, dict) and member.get("slug") and member["slug"] not in queries:
            queries[member["slug"]] = member.get("query")
    run_day = _run_date(args.date)
    start, end = _window(run_day, None, None)
    doc = {
        "date": run_day.isoformat(),
        "monday": bool(planned["monday"]),
        "budget": planned["budget"],
        "window_start": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "window_end": end.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "tasks": [_task_out(task, queries) for task in planned["tasks"]],
        "capped": [_task_out(task, queries) for task in planned["capped"]],
        "universe_frozen_at": snapshot.get("frozen_at") if isinstance(snapshot, dict) else None,
        "universe_status": snapshot.get("status") if isinstance(snapshot, dict) else None,
    }
    _write(args.out, doc)
    print("tasks=%s capped=%s monday=%s" % (len(doc["tasks"]), len(doc["capped"]), doc["monday"]))
    return 0


def _contained(path, folder):
    """True when `path` is `folder` or a file inside it. Neither has to exist yet."""
    target = os.path.realpath(path)
    folder = os.path.realpath(folder)
    return target == folder or target.startswith(folder + os.sep)


def _gate_writes_into_inputs(out, history, rows_dir):
    if _contained(out, os.path.dirname(os.path.realpath(history))):
        return True
    return _contained(out, rows_dir)


def _row_dates(rows):
    found = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        raw = row.get("date")
        if isinstance(raw, str) and raw.strip():
            found.append(raw.strip()[:10])
    if not found:
        return None, None
    return min(found), max(found)


def _gate_inputs(history, files, rows):
    weeks = []
    for record in history:
        if not isinstance(record, dict):
            continue
        weeks.append({"frozen_at": record.get("frozen_at"), "status": record.get("status")})
    first, last = _row_dates(rows)
    return {
        "history_lines": len(history),
        "weeks": weeks,
        "row_files": [{"file": os.path.basename(path), "rows": count} for path, count in files],
        "row_count": len(rows),
        "first_row_date": first,
        "last_row_date": last,
    }


def _fails_closed(args, inputs, reading=FAILS_CLOSED_READING):
    doc = {
        "verdict": reading,
        "reading": reading,
        "fails_closed": True,
        "inputs": inputs,
    }
    _write(args.out, doc)
    print(reading)
    return 3


def _covering_empty_failure(history, window_end):
    """True when every week that covers the gate window failed with an empty list.

    A carried list, an ok week, or a week after the window end does not match.
    """
    end = _run_date(window_end)
    covering = []
    for record in history or []:
        if not isinstance(record, dict) or not record.get("frozen_at"):
            continue
        try:
            frozen = _run_date(record["frozen_at"])
        except (TypeError, ValueError):
            continue
        if frozen <= end:
            covering.append(record)
    if not covering:
        return False
    for record in covering:
        members = record.get("members") or []
        if not isinstance(members, list) or members:
            return False
        if record.get("status") not in ("MISSED", "SNAPSHOT_FAILED"):
            return False
    return True


def _gate(args):
    """Read history and rows. Never writes into either folder."""
    if _gate_writes_into_inputs(args.out, args.history, args.rows_dir):
        raise ValueError("gate output")
    history = _load_jsonl(args.history)
    paths = []
    if os.path.isdir(args.rows_dir):
        paths = sorted(glob.glob(os.path.join(args.rows_dir, args.rows_glob)))
    files = []
    rows = []
    for path in paths:
        if not os.path.isfile(path):
            continue
        loaded = _load_jsonl(path)
        files.append((path, len(loaded)))
        rows.extend(loaded)
    inputs = _gate_inputs(history, files, rows)
    if not history:
        return _fails_closed(args, inputs)
    try:
        result = counts_for_gate(
            rows,
            history,
            window_start=GATE_WINDOW_START,
            window_end=args.end,
        )
    except ValueError as exc:
        if type(exc) is not ValueError:
            raise
        if str(exc) == "universe stamps":
            return _fails_closed(args, inputs)
        print("xbuzz: %s: %s" % (type(exc).__name__, exc), file=sys.stderr)
        return 2
    if _covering_empty_failure(history, args.end):
        return _fails_closed(args, inputs, MISSED_LIST_READING)
    verdict = result.get("verdict")
    doc = dict(result)
    doc["fails_closed"] = False
    doc["reading"] = "measured: %s" % verdict
    doc["inputs"] = inputs
    _write(args.out, doc)
    print("verdict=%s fails_closed=false" % verdict)
    return 0
