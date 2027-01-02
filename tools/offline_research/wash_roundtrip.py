"""SPD-63: same-transaction buy-and-sell round-trip detector.

Flags a transaction when the same token and the same pool are both bought and
sold inside that one transaction and the token net is near flat. The rule does
not require the same signer. Output uses short tags and counts. Wallet ids are
not copied out.

This is a pattern check, not an intent finding. It does not rewrite desk volume.
`--volume FILE` adds a separate adjusted-volume report. The volume input is
read and left unchanged. A repeated chain and transaction id is counted once
in the top-level summary and in the adjusted-volume report.

  python3 -m tools.offline_research wash --in FILE [--config FILE]
      [--net-tol DECIMAL] [--min-token-amount N] [--volume FILE]
"""

from __future__ import annotations

import argparse
import json
import sys

from .common import ResearchError, finite_number, load_config, load_records, require_keys

CHAINS = frozenset({"solana", "cardano"})
DEFAULTS = {
    "net_tol": 0.05,
    "min_token_amount": 0.0,
}


def _side(value):
    text = str(value or "").strip().lower()
    if text in {"buy", "b"}:
        return "buy"
    if text in {"sell", "s"}:
        return "sell"
    raise ResearchError("leg side must be buy or sell")


def _leg(raw):
    if not isinstance(raw, dict):
        raise ResearchError("each leg must be an object")
    token = str(raw.get("token") or "").strip()
    pool = str(raw.get("pool") or "").strip()
    if not token or not pool:
        raise ResearchError("each leg needs token and pool")
    amount = finite_number(raw.get("token_amount"), "token_amount")
    quote = finite_number(raw.get("quote_amount", 0.0), "quote_amount")
    if amount < 0 or quote < 0:
        raise ResearchError("token_amount and quote_amount must be >= 0")
    return {
        "token": token,
        "pool": pool,
        "side": _side(raw.get("side")),
        "token_amount": amount,
        "quote_amount": quote,
    }


def score_transaction(tx, thresholds=None):
    """Score one transaction. Returns a public row with no wallet ids."""
    cfg = require_keys(DEFAULTS, thresholds)
    net_tol = finite_number(cfg["net_tol"], "net_tol")
    min_amount = finite_number(cfg["min_token_amount"], "min_token_amount")
    if net_tol < 0 or net_tol > 1:
        raise ResearchError("net_tol must be between 0 and 1")
    if min_amount < 0:
        raise ResearchError("min_token_amount must be >= 0")
    if not isinstance(tx, dict):
        raise ResearchError("each transaction must be an object")
    chain = str(tx.get("chain") or "").strip().lower()
    if chain not in CHAINS:
        raise ResearchError("chain must be solana or cardano")
    tx_id = str(tx.get("tx_id") or "").strip()
    if not tx_id:
        raise ResearchError("tx_id is required")
    if tx.get("failed") is True:
        return {
            "chain": chain,
            "tx_id": tx_id,
            "flagged": False,
            "tag": "failed_tx",
            "pairs": [],
            "excluded_quote": 0.0,
        }
    legs = tx.get("legs")
    if not isinstance(legs, list):
        raise ResearchError("legs must be a list")
    grouped = {}
    for raw in legs:
        leg = _leg(raw)
        key = (leg["token"], leg["pool"])
        bucket = grouped.setdefault(key, {"buy_token": 0.0, "sell_token": 0.0, "buy_quote": 0.0, "sell_quote": 0.0})
        if leg["side"] == "buy":
            bucket["buy_token"] += leg["token_amount"]
            bucket["buy_quote"] += leg["quote_amount"]
        else:
            bucket["sell_token"] += leg["token_amount"]
            bucket["sell_quote"] += leg["quote_amount"]
    pairs = []
    excluded = 0.0
    for (token, pool), bucket in grouped.items():
        buy_token = bucket["buy_token"]
        sell_token = bucket["sell_token"]
        if buy_token < min_amount or sell_token < min_amount:
            continue
        if buy_token <= 0 or sell_token <= 0:
            continue
        larger = max(buy_token, sell_token)
        net_frac = abs(buy_token - sell_token) / larger
        if net_frac > net_tol:
            continue
        round_trip_quote = bucket["buy_quote"] + bucket["sell_quote"]
        excluded += round_trip_quote
        pairs.append({
            "token": token,
            "pool": pool,
            "buy_token": buy_token,
            "sell_token": sell_token,
            "net_frac": net_frac,
            "round_trip_quote": round_trip_quote,
            "tag": "same_tx_round_trip",
        })
    flagged = bool(pairs)
    return {
        "chain": chain,
        "tx_id": tx_id,
        "flagged": flagged,
        "tag": "same_tx_round_trip" if flagged else "clean",
        "pairs": pairs,
        "excluded_quote": excluded,
    }


def score_transactions(records, thresholds=None):
    rows = [score_transaction(tx, thresholds) for tx in records]
    seen = set()
    flagged = []
    excluded = 0.0
    for row in rows:
        key = (row.get("chain"), str(row.get("tx_id") or "").strip())
        if key in seen:
            continue
        seen.add(key)
        if row["flagged"]:
            flagged.append(row)
            excluded += row["excluded_quote"]
    return {
        "card": "SPD-63",
        "n": len(rows),
        "n_flagged": len(flagged),
        "excluded_quote": excluded,
        "same_signer_required": False,
        "rows": rows,
    }


def _volume_rows(payload):
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in ("volumes", "records"):
            value = payload.get(key)
            if isinstance(value, list):
                return value
        return [payload]
    raise ResearchError("volume input must be a JSON object, a JSON list, or JSONL")


def _volume_key(row):
    if not isinstance(row, dict):
        raise ResearchError("each volume row must be an object")
    chain = str(row.get("chain") or "").strip().lower()
    token = str(row.get("token") or "").strip()
    pool = str(row.get("pool") or "").strip()
    if chain not in CHAINS:
        raise ResearchError("volume chain must be solana or cardano")
    if not token or not pool:
        raise ResearchError("each volume row needs token and pool")
    volume = finite_number(row.get("volume"), "volume")
    if volume < 0:
        raise ResearchError("volume must be >= 0")
    return (chain, token, pool), volume


def subtract_flagged_volume(report, volume_payload):
    """Return a new volume report with flagged wash quote subtracted.

    The supplied volume payload is not modified. A repeated wash transaction
    is counted once. Each chain/token/pool volume key may appear only once,
    so the flagged amount is not subtracted from every matching row.
    """
    flagged = {}
    seen_tx = set()
    for row in report.get("rows") or []:
        chain = row.get("chain")
        tx_id = str(row.get("tx_id") or "").strip()
        tx_key = (chain, tx_id)
        if tx_id and tx_key in seen_tx:
            continue
        if tx_id:
            seen_tx.add(tx_key)
        for pair in row.get("pairs") or []:
            key = (chain, pair["token"], pair["pool"])
            flagged[key] = flagged.get(key, 0.0) + float(pair["round_trip_quote"])
    adjusted = []
    unmatched = []
    seen = set()
    for raw in _volume_rows(volume_payload):
        key, volume = _volume_key(raw)
        if key in seen:
            raise ResearchError("duplicate volume row for chain, token, and pool")
        seen.add(key)
        wash_quote = flagged.get(key, 0.0)
        remaining = volume - wash_quote
        floored = remaining < 0
        if floored:
            remaining = 0.0
        adjusted.append({
            "chain": key[0],
            "token": key[1],
            "pool": key[2],
            "volume": volume,
            "flagged_quote": wash_quote,
            "adjusted_volume": remaining,
            "floored_at_zero": floored,
        })
    for key, wash_quote in flagged.items():
        if key not in seen:
            unmatched.append({
                "chain": key[0],
                "token": key[1],
                "pool": key[2],
                "flagged_quote": wash_quote,
                "reason": "missing_volume",
            })
    return {
        "card": "SPD-63",
        "input_modified": False,
        "n": len(adjusted),
        "n_unmatched": len(unmatched),
        "rows": adjusted,
        "unmatched": unmatched,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Detect same-tx buy-sell round trips.")
    parser.add_argument("--in", dest="infile", required=True)
    parser.add_argument("--config")
    parser.add_argument("--net-tol", type=float)
    parser.add_argument("--min-token-amount", type=float)
    parser.add_argument("--volume")
    args = parser.parse_args(argv)
    try:
        cfg = load_config(args.config, DEFAULTS, section="wash")
        cfg = require_keys(cfg, {"net_tol": args.net_tol, "min_token_amount": args.min_token_amount})
        report = score_transactions(load_records(args.infile), cfg)
        if args.volume:
            report = dict(report)
            report["adjusted_volume"] = subtract_flagged_volume(report, load_records(args.volume))
    except ResearchError as exc:
        print(f"wash: {exc}", file=sys.stderr)
        return 2
    json.dump(report, sys.stdout, indent=1)
    sys.stdout.write("\n")
    return 0
