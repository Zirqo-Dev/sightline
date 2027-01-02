"""SPD-70: point-in-time signal evaluation, net of costs.

A signal is scored only from inputs whose as_of is at or before decision_ts.
Any later input is lookahead and is not scored. Outcomes use the first mark at
or after decision_ts + horizon_s. Net return subtracts a round-trip of fee,
slippage, and haircut. Each signal and outcome can be appended to a log.

This tool does not generate signals and does not read desk books.

  python3 -m tools.offline_research pit --in FILE [--config FILE] [--log PATH]
      [--horizon-s N] [--fee-bps N] [--slippage-bps N] [--haircut-bps N]
"""

from __future__ import annotations

import argparse
import json
import os
import sys

from .common import ResearchError, finite_number, load_config, load_records, refuse_log_path, require_keys

CHAINS = frozenset({"solana", "cardano"})
SIDES = frozenset({"long", "short"})
DEFAULTS = {
    "horizon_s": 86400,
    "fee_bps_per_side": 25.0,
    "slippage_bps_per_side": 50.0,
    "haircut_bps_per_side": 60.0,
}


def _input_map(raw, decision_ts):
    if not isinstance(raw, dict) or not raw:
        raise ResearchError("inputs must be a non-empty object")
    snapshot = {}
    lookahead = []
    for name, item in raw.items():
        if not isinstance(item, dict) or "value" not in item or "as_of" not in item:
            raise ResearchError("each input needs value and as_of")
        as_of = finite_number(item["as_of"], f"{name}.as_of")
        snapshot[name] = {"value": item["value"], "as_of": as_of}
        if as_of > decision_ts:
            lookahead.append(name)
    return snapshot, lookahead


def _marks(raw):
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ResearchError("marks must be a list")
    marks = []
    for item in raw:
        if not isinstance(item, dict):
            raise ResearchError("each mark must be an object")
        marks.append({
            "ts": finite_number(item.get("ts"), "mark.ts"),
            "price": finite_number(item.get("price"), "mark.price"),
        })
    marks.sort(key=lambda row: row["ts"])
    return marks


def _cost_frac(cfg):
    fee = finite_number(cfg["fee_bps_per_side"], "fee_bps_per_side")
    slip = finite_number(cfg["slippage_bps_per_side"], "slippage_bps_per_side")
    haircut = finite_number(cfg["haircut_bps_per_side"], "haircut_bps_per_side")
    for name, value in (("fee_bps_per_side", fee), ("slippage_bps_per_side", slip), ("haircut_bps_per_side", haircut)):
        if value < 0:
            raise ResearchError(f"{name} must be >= 0")
    return 2.0 * (fee + slip + haircut) / 10000.0


def score_signal(signal, thresholds=None):
    cfg = require_keys(DEFAULTS, thresholds)
    horizon = finite_number(cfg["horizon_s"], "horizon_s")
    if horizon <= 0:
        raise ResearchError("horizon_s must be > 0")
    cost_frac = _cost_frac(cfg)
    if not isinstance(signal, dict):
        raise ResearchError("each signal must be an object")
    signal_id = str(signal.get("id") or "").strip()
    if not signal_id:
        raise ResearchError("signal id is required")
    chain = str(signal.get("chain") or "").strip().lower()
    if chain not in CHAINS:
        raise ResearchError("chain must be solana or cardano")
    side = str(signal.get("side") or "long").strip().lower()
    if side not in SIDES:
        raise ResearchError("side must be long or short")
    decision_ts = finite_number(signal.get("decision_ts"), "decision_ts")
    snapshot, lookahead = _input_map(signal.get("inputs"), decision_ts)
    row = {
        "id": signal_id,
        "chain": chain,
        "side": side,
        "decision_ts": decision_ts,
        "inputs": snapshot,
        "horizon_s": horizon,
        "cost_frac": cost_frac,
    }
    if lookahead:
        row.update({
            "status": "lookahead",
            "lookahead_fields": lookahead,
            "entry_price": None,
            "exit_price": None,
            "exit_ts": None,
            "gross_return": None,
            "net_return": None,
        })
        return row
    price_input = snapshot.get("price")
    if price_input is None:
        raise ResearchError("inputs.price is required")
    entry = finite_number(price_input["value"], "inputs.price")
    if entry <= 0:
        raise ResearchError("inputs.price must be > 0")
    target = decision_ts + horizon
    exit_mark = None
    for mark in _marks(signal.get("marks")):
        if mark["ts"] + 1e-12 >= target:
            exit_mark = mark
            break
    if exit_mark is None:
        row.update({
            "status": "unresolved",
            "lookahead_fields": [],
            "entry_price": entry,
            "exit_price": None,
            "exit_ts": None,
            "gross_return": None,
            "net_return": None,
        })
        return row
    exit_price = exit_mark["price"]
    if exit_price <= 0:
        raise ResearchError("exit price must be > 0")
    if side == "long":
        gross = exit_price / entry - 1.0
    else:
        gross = entry / exit_price - 1.0
    row.update({
        "status": "scored",
        "lookahead_fields": [],
        "entry_price": entry,
        "exit_price": exit_price,
        "exit_ts": exit_mark["ts"],
        "gross_return": gross,
        "net_return": gross - cost_frac,
    })
    return row


def evaluate_signals(records, thresholds=None):
    rows = [score_signal(row, thresholds) for row in records]
    scored = [row for row in rows if row["status"] == "scored"]
    mean_net = None
    if scored:
        mean_net = sum(row["net_return"] for row in scored) / len(scored)
    return {
        "card": "SPD-70",
        "n": len(rows),
        "n_scored": len(scored),
        "n_lookahead": sum(1 for row in rows if row["status"] == "lookahead"),
        "n_unresolved": sum(1 for row in rows if row["status"] == "unresolved"),
        "mean_net_return": mean_net,
        "rows": rows,
    }


def _ensure_final_newline(path):
    """If an existing log has no final newline, add one before the next append."""
    if not path.exists():
        return
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise ResearchError(f"cannot stat {path}") from exc
    if size <= 0:
        return
    try:
        with path.open("rb") as handle:
            handle.seek(-1, os.SEEK_END)
            last = handle.read(1)
    except OSError as exc:
        raise ResearchError(f"cannot read {path}") from exc
    if last != b"\n":
        try:
            with path.open("ab") as handle:
                handle.write(b"\n")
        except OSError as exc:
            raise ResearchError(f"cannot write {path}") from exc


def write_log(path, rows, protected=()):
    """Append one JSON line per signal. Never overwrite a previous log."""
    resolved = refuse_log_path(path, *protected)
    resolved.parent.mkdir(parents=True, exist_ok=True)
    _ensure_final_newline(resolved)
    with resolved.open("a", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, sort_keys=True) + "\n")
    return resolved


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Score signals on decision-time data, net of costs.")
    parser.add_argument("--in", dest="infile", required=True)
    parser.add_argument("--config")
    parser.add_argument("--log")
    parser.add_argument("--horizon-s", type=float)
    parser.add_argument("--fee-bps", type=float)
    parser.add_argument("--slippage-bps", type=float)
    parser.add_argument("--haircut-bps", type=float)
    args = parser.parse_args(argv)
    try:
        cfg = load_config(args.config, DEFAULTS, section="pit")
        cfg = require_keys(cfg, {
            "horizon_s": args.horizon_s,
            "fee_bps_per_side": args.fee_bps,
            "slippage_bps_per_side": args.slippage_bps,
            "haircut_bps_per_side": args.haircut_bps,
        })
        report = evaluate_signals(load_records(args.infile), cfg)
        if args.log:
            write_log(args.log, report["rows"], protected=(args.infile, args.config))
    except ResearchError as exc:
        print(f"pit: {exc}", file=sys.stderr)
        return 2
    json.dump(report, sys.stdout, indent=1)
    sys.stdout.write("\n")
    return 0
