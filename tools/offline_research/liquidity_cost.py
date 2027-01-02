"""SPD-67: liquidity and estimated buy-and-sell round-trip cost.

Evaluates a Solana or Cardano candidate on quote-side pool liquidity and an
estimated round-trip cost for the ticket: buy slippage, sell slippage, and
fees. Missing data fails closed. Named reasons are returned. This is an
offline research check. It is not a desk skip and it does not change frozen
rules.

Slippage defaults to the constant-product estimate ticket / (quote + ticket)
on each side, matching the desk's verified-impact formula. A caller may
supply buy_slippage_bps and sell_slippage_bps instead. The 10% round-trip
research default is looser than existing desk limits.

  python3 -m tools.offline_research liquidity --in FILE [--config FILE]
      [--solana-min-quote N] [--cardano-min-quote N]
      [--max-round-trip-frac N] [--fee-bps N]
"""

from __future__ import annotations

import argparse
import json
import sys

from .common import ResearchError, finite_number, load_config, load_records, require_keys

CHAINS = frozenset({"solana", "cardano"})
DEFAULTS = {
    "solana_min_quote": 10.0,
    "cardano_min_quote": 25000.0,
    "max_round_trip_frac": 0.10,
    "fee_bps_per_side": 25.0,
}


def _missing(candidate, field):
    return field not in candidate or candidate.get(field) is None


def _min_quote(chain, cfg):
    if chain == "solana":
        return finite_number(cfg["solana_min_quote"], "solana_min_quote")
    return finite_number(cfg["cardano_min_quote"], "cardano_min_quote")


def _row(candidate_id, chain, decision, reasons, **extra):
    row = {
        "id": candidate_id,
        "chain": chain,
        "decision": decision,
        "reasons": reasons,
        "reason": reasons[0] if reasons else "pass",
    }
    row.update(extra)
    return row


def evaluate_candidate(candidate, thresholds=None):
    """Score one candidate. Missing required fields reject with named reasons."""
    cfg = require_keys(DEFAULTS, thresholds)
    max_cost = finite_number(cfg["max_round_trip_frac"], "max_round_trip_frac")
    fee_bps = finite_number(cfg["fee_bps_per_side"], "fee_bps_per_side")
    if max_cost < 0:
        raise ResearchError("max_round_trip_frac must be >= 0")
    if fee_bps < 0:
        raise ResearchError("fee_bps_per_side must be >= 0")
    if not isinstance(candidate, dict):
        raise ResearchError("each candidate must be an object")
    candidate_id = str(candidate.get("id") or "").strip()
    if not candidate_id:
        raise ResearchError("candidate id is required")
    chain = str(candidate.get("chain") or "").strip().lower()
    if chain not in CHAINS:
        raise ResearchError("chain must be solana or cardano")
    min_quote = _min_quote(chain, cfg)
    if min_quote < 0:
        raise ResearchError("min quote liquidity must be >= 0")

    missing = []
    if _missing(candidate, "quote_liquidity"):
        missing.append("missing_quote_liquidity")
    if _missing(candidate, "ticket_size"):
        missing.append("missing_ticket_size")
    has_buy_slip = not _missing(candidate, "buy_slippage_bps")
    has_sell_slip = not _missing(candidate, "sell_slippage_bps")
    if has_buy_slip != has_sell_slip:
        missing.append("missing_slippage")
    if missing:
        return _row(
            candidate_id,
            chain,
            "reject",
            missing,
            quote_liquidity=None,
            ticket_size=None,
            min_quote=min_quote,
            buy_slippage_frac=None,
            sell_slippage_frac=None,
            fee_frac=None,
            round_trip_frac=None,
            max_round_trip_frac=max_cost,
            slippage_source=None,
        )

    quote = finite_number(candidate.get("quote_liquidity"), "quote_liquidity")
    ticket = finite_number(candidate.get("ticket_size"), "ticket_size")
    if quote < 0:
        raise ResearchError("quote_liquidity must be >= 0")
    if ticket <= 0:
        raise ResearchError("ticket_size must be > 0")

    reasons = []
    if quote < min_quote:
        reasons.append("quote_liquidity_below_min")
    if ticket > quote:
        reasons.append("ticket_above_quote")

    if has_buy_slip:
        buy_bps = finite_number(candidate.get("buy_slippage_bps"), "buy_slippage_bps")
        sell_bps = finite_number(candidate.get("sell_slippage_bps"), "sell_slippage_bps")
        if buy_bps < 0 or sell_bps < 0:
            raise ResearchError("slippage bps must be >= 0")
        buy_slip = buy_bps / 10000.0
        sell_slip = sell_bps / 10000.0
        source = "supplied"
    elif ticket > quote or quote <= 0:
        buy_slip = None
        sell_slip = None
        source = "unestimated"
    else:
        buy_slip = ticket / (quote + ticket)
        sell_slip = ticket / (quote + ticket)
        source = "constant_product"

    fee_frac = 2.0 * fee_bps / 10000.0
    if buy_slip is None or sell_slip is None:
        round_trip = None
        if "ticket_above_quote" not in reasons and quote <= 0:
            reasons.append("missing_quote_liquidity")
    else:
        round_trip = buy_slip + sell_slip + fee_frac
        if round_trip > max_cost:
            reasons.append("round_trip_cost_above_cap")

    decision = "reject" if reasons else "pass"
    return _row(
        candidate_id,
        chain,
        decision,
        reasons or ["pass"],
        quote_liquidity=quote,
        ticket_size=ticket,
        min_quote=min_quote,
        buy_slippage_frac=buy_slip,
        sell_slippage_frac=sell_slip,
        fee_frac=fee_frac,
        round_trip_frac=round_trip,
        max_round_trip_frac=max_cost,
        slippage_source=source,
    )


def evaluate_candidates(records, thresholds=None):
    rows = [evaluate_candidate(row, thresholds) for row in records]
    return {
        "card": "SPD-67",
        "n": len(rows),
        "n_reject": sum(1 for row in rows if row["decision"] == "reject"),
        "n_pass": sum(1 for row in rows if row["decision"] == "pass"),
        "rows": rows,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Evaluate liquidity and estimated round-trip cost.")
    parser.add_argument("--in", dest="infile", required=True)
    parser.add_argument("--config")
    parser.add_argument("--solana-min-quote", type=float)
    parser.add_argument("--cardano-min-quote", type=float)
    parser.add_argument("--max-round-trip-frac", type=float)
    parser.add_argument("--fee-bps", type=float)
    args = parser.parse_args(argv)
    try:
        cfg = load_config(args.config, DEFAULTS, section="liquidity")
        cfg = require_keys(cfg, {
            "solana_min_quote": args.solana_min_quote,
            "cardano_min_quote": args.cardano_min_quote,
            "max_round_trip_frac": args.max_round_trip_frac,
            "fee_bps_per_side": args.fee_bps,
        })
        report = evaluate_candidates(load_records(args.infile), cfg)
    except ResearchError as exc:
        print(f"liquidity: {exc}", file=sys.stderr)
        return 2
    json.dump(report, sys.stdout, indent=1)
    sys.stdout.write("\n")
    return 0
