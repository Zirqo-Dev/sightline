"""SPD-63: same-transaction buy-and-sell round-trip detector.

Flags a transaction when the same token and the same pool are both bought and
sold inside that one transaction and the token net is near flat. The rule does
not require the same signer. Output uses short tags and counts. Wallet ids are
not copied out.

This is a pattern check, not an intent finding. It does not rewrite desk volume.

  python3 -m tools.offline_research wash --in FILE [--config FILE]
      [--net-tol DECIMAL] [--min-token-amount N]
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
    flagged = [row for row in rows if row["flagged"]]
    return {
        "card": "SPD-63",
        "n": len(rows),
        "n_flagged": len(flagged),
        "excluded_quote": sum(row["excluded_quote"] for row in rows),
        "same_signer_required": False,
        "rows": rows,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Detect same-tx buy-sell round trips.")
    parser.add_argument("--in", dest="infile", required=True)
    parser.add_argument("--config")
    parser.add_argument("--net-tol", type=float)
    parser.add_argument("--min-token-amount", type=float)
    args = parser.parse_args(argv)
    try:
        cfg = load_config(args.config, DEFAULTS, section="wash")
        cfg = require_keys(cfg, {"net_tol": args.net_tol, "min_token_amount": args.min_token_amount})
        report = score_transactions(load_records(args.infile), cfg)
    except ResearchError as exc:
        print(f"wash: {exc}", file=sys.stderr)
        return 2
    json.dump(report, sys.stdout, indent=1)
    sys.stdout.write("\n")
    return 0
