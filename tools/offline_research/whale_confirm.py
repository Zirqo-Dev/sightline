"""SPD-68: whale or smart-money activity is confirmation only.

Whale or smart-money activity may confirm an existing independent signal.
It can never trigger an entry by itself. Missing data fails closed. This
offline check does not read desk books and is not wired into entry paths.

  python3 -m tools.offline_research whale --in FILE
"""

from __future__ import annotations

import argparse
import json
import sys

from .common import ResearchError, load_records

CHAINS = frozenset({"solana", "cardano"})
RULE = (
    "Whale or smart-money activity only confirms an existing independent "
    "signal and can never trigger an entry by itself."
)


def _flag(value, name):
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return False
        lowered = text.lower()
        if lowered in {"true", "yes", "1"}:
            return True
        if lowered in {"false", "no", "0"}:
            return False
        return True
    raise ResearchError(f"{name} must be true, false, or a signal name")


def _independent(candidate):
    if "independent_signal" not in candidate or candidate.get("independent_signal") is None:
        return None
    value = candidate.get("independent_signal")
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return bool(value.strip())
    raise ResearchError("independent_signal must be true, false, or a signal name")


def _activity(candidate):
    whale_present = "whale_activity" in candidate and candidate.get("whale_activity") is not None
    smart_present = "smart_money" in candidate and candidate.get("smart_money") is not None
    if not whale_present and not smart_present:
        return None
    whale = _flag(candidate.get("whale_activity"), "whale_activity") if whale_present else False
    smart = _flag(candidate.get("smart_money"), "smart_money") if smart_present else False
    return whale or smart


def evaluate_candidate(candidate):
    """Apply the confirmation-only rule to one candidate snapshot."""
    if not isinstance(candidate, dict):
        raise ResearchError("each candidate must be an object")
    candidate_id = str(candidate.get("id") or "").strip()
    if not candidate_id:
        raise ResearchError("candidate id is required")
    chain = str(candidate.get("chain") or "").strip().lower()
    if chain not in CHAINS:
        raise ResearchError("chain must be solana or cardano")

    independent = _independent(candidate)
    activity = _activity(candidate)
    reasons = []
    if independent is None:
        reasons.append("missing_independent_signal")
    if activity is None:
        reasons.append("missing_whale_activity")
    if reasons:
        return {
            "id": candidate_id,
            "chain": chain,
            "decision": "reject",
            "entry_allowed": False,
            "confirmed": False,
            "whale_can_trigger": False,
            "reasons": reasons,
            "reason": reasons[0],
            "rule": RULE,
        }

    if activity and not independent:
        decision = "reject"
        entry_allowed = False
        confirmed = False
        reasons = ["whale_only"]
    elif independent and activity:
        decision = "allow"
        entry_allowed = True
        confirmed = True
        reasons = ["confirmed"]
    elif independent:
        decision = "allow"
        entry_allowed = True
        confirmed = False
        reasons = ["independent_signal"]
    else:
        decision = "reject"
        entry_allowed = False
        confirmed = False
        reasons = ["no_independent_signal"]
    return {
        "id": candidate_id,
        "chain": chain,
        "decision": decision,
        "entry_allowed": entry_allowed,
        "confirmed": confirmed,
        "whale_can_trigger": False,
        "reasons": reasons,
        "reason": reasons[0],
        "rule": RULE,
    }


def evaluate_candidates(records):
    rows = [evaluate_candidate(row) for row in records]
    return {
        "card": "SPD-68",
        "rule": RULE,
        "whale_can_trigger": False,
        "n": len(rows),
        "n_allow": sum(1 for row in rows if row["entry_allowed"]),
        "n_reject": sum(1 for row in rows if not row["entry_allowed"]),
        "n_confirmed": sum(1 for row in rows if row["confirmed"]),
        "rows": rows,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Enforce whale confirmation-only entries.")
    parser.add_argument("--in", dest="infile", required=True)
    args = parser.parse_args(argv)
    try:
        report = evaluate_candidates(load_records(args.infile))
    except ResearchError as exc:
        print(f"whale: {exc}", file=sys.stderr)
        return 2
    json.dump(report, sys.stdout, indent=1)
    sys.stdout.write("\n")
    return 0
