"""SPD-69: Solana bundled-launch caution flag.

Many wallets buying in the same slot or the same bundle is a caution, not a
veto. Output is counts and short tags. Wallet ids are not copied out.

  python3 -m tools.offline_research bundle --in FILE [--config FILE]
      [--min-wallets N] [--strong-wallets N] [--early-slots N]
"""

from __future__ import annotations

import argparse
import json
import sys

from .common import ResearchError, finite_number, load_config, load_records, require_keys

DEFAULTS = {
    "min_wallets": 8,
    "strong_wallets": 31,
    "early_slots": 2,
}


def _buy(raw):
    if not isinstance(raw, dict):
        raise ResearchError("each buy must be an object")
    slot = raw.get("slot")
    if isinstance(slot, bool) or not isinstance(slot, int):
        raise ResearchError("buy slot must be an integer")
    wallet = str(raw.get("wallet_tag") or raw.get("wallet") or "").strip()
    if not wallet:
        raise ResearchError("each buy needs a wallet_tag")
    bundle = str(raw.get("bundle_id") or "").strip()
    amount = finite_number(raw.get("token_amount", 0.0), "token_amount")
    supply = raw.get("supply_pct")
    supply_pct = None if supply is None else finite_number(supply, "supply_pct")
    if amount < 0:
        raise ResearchError("token_amount must be >= 0")
    return {
        "slot": slot,
        "wallet": wallet,
        "bundle_id": bundle,
        "token_amount": amount,
        "supply_pct": supply_pct,
    }


def caution_launch(launch, thresholds=None):
    """Return a caution row. veto is always false."""
    cfg = require_keys(DEFAULTS, thresholds)
    min_wallets = int(finite_number(cfg["min_wallets"], "min_wallets"))
    strong_wallets = int(finite_number(cfg["strong_wallets"], "strong_wallets"))
    early_slots = int(finite_number(cfg["early_slots"], "early_slots"))
    if min_wallets < 2:
        raise ResearchError("min_wallets must be >= 2")
    if strong_wallets < min_wallets:
        raise ResearchError("strong_wallets must be >= min_wallets")
    if early_slots < 0:
        raise ResearchError("early_slots must be >= 0")
    if not isinstance(launch, dict):
        raise ResearchError("each launch must be an object")
    mint = str(launch.get("mint") or "").strip()
    if not mint:
        raise ResearchError("mint is required")
    create_slot = launch.get("create_slot")
    if isinstance(create_slot, bool) or not isinstance(create_slot, int):
        raise ResearchError("create_slot must be an integer")
    buys = launch.get("buys")
    if not isinstance(buys, list):
        raise ResearchError("buys must be a list")
    parsed = [_buy(row) for row in buys]
    window_end = create_slot + early_slots
    early = [row for row in parsed if create_slot <= row["slot"] <= window_end]
    by_slot = {}
    by_bundle = {}
    for row in early:
        by_slot.setdefault(row["slot"], set()).add(row["wallet"])
        if row["bundle_id"]:
            by_bundle.setdefault(row["bundle_id"], set()).add(row["wallet"])
    max_slot_wallets = max((len(wallets) for wallets in by_slot.values()), default=0)
    max_bundle_wallets = max((len(wallets) for wallets in by_bundle.values()), default=0)
    peak = max(max_slot_wallets, max_bundle_wallets)
    caution = peak >= min_wallets
    if peak >= strong_wallets:
        tag = "strong_caution"
    elif caution:
        tag = "caution"
    else:
        tag = "clear"
    reasons = []
    if max_slot_wallets >= min_wallets:
        reasons.append("same_slot_buys")
    if max_bundle_wallets >= min_wallets:
        reasons.append("same_bundle_buys")
    return {
        "card": "SPD-69",
        "mint": mint,
        "create_slot": create_slot,
        "early_buy_count": len(early),
        "max_slot_wallets": max_slot_wallets,
        "max_bundle_wallets": max_bundle_wallets,
        "caution": caution,
        "veto": False,
        "tag": tag,
        "reasons": reasons,
        "min_wallets": min_wallets,
        "strong_wallets": strong_wallets,
    }


def score_launches(records, thresholds=None):
    rows = [caution_launch(row, thresholds) for row in records]
    return {
        "card": "SPD-69",
        "n": len(rows),
        "n_caution": sum(1 for row in rows if row["caution"]),
        "veto": False,
        "rows": rows,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Flag bundled Solana launches as caution only.")
    parser.add_argument("--in", dest="infile", required=True)
    parser.add_argument("--config")
    parser.add_argument("--min-wallets", type=int)
    parser.add_argument("--strong-wallets", type=int)
    parser.add_argument("--early-slots", type=int)
    args = parser.parse_args(argv)
    try:
        cfg = load_config(args.config, DEFAULTS, section="bundle")
        cfg = require_keys(cfg, {
            "min_wallets": args.min_wallets,
            "strong_wallets": args.strong_wallets,
            "early_slots": args.early_slots,
        })
        report = score_launches(load_records(args.infile), cfg)
    except ResearchError as exc:
        print(f"bundle: {exc}", file=sys.stderr)
        return 2
    json.dump(report, sys.stdout, indent=1)
    sys.stdout.write("\n")
    return 0
