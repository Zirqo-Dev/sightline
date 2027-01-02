"""SPD-68: whale or smart-money activity is confirmation only.

Whale or smart-money activity may confirm an existing independent signal.
It can never trigger an entry by itself. Missing data fails closed. This
offline check does not read desk books and is not wired into entry paths.

`independent_signal` accepts only documented booleans (`true`/`false`) or
an explicit independent-signal label: pass, safety, random_match, rule_k,
rule_y, or swarm. Negative strings such as "false" are not treated as a
present signal. Whale-derived labels such as whale_buy are rejected.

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
TRUE_BOOL = frozenset({"true"})
FALSE_BOOL = frozenset({"false"})
INDEPENDENT_LABELS = frozenset({
    "pass",
    "safety",
    "random_match",
    "rule_k",
    "rule_y",
    "swarm",
})
WHALE_LABELS = frozenset({
    "whale",
    "whale_buy",
    "whale_activity",
    "whale_move",
    "whale_watch",
    "whale_only",
    "smart_money",
    "smart-money",
    "copy_trade",
})


def _documented_bool(value, name):
    if isinstance(value, bool):
        return value, None
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in TRUE_BOOL:
            return True, None
        if lowered in FALSE_BOOL:
            return False, None
        return None, f"invalid_{name}"
    raise ResearchError(f"{name} must be a documented boolean")


def _independent(candidate):
    """Return (present, reject_reason). present is None when the field is missing."""
    if "independent_signal" not in candidate or candidate.get("independent_signal") is None:
        return None, None
    value = candidate.get("independent_signal")
    if isinstance(value, bool):
        return value, None
    if not isinstance(value, str):
        raise ResearchError("independent_signal must be a documented boolean or independent-signal label")
    lowered = value.strip().lower()
    if not lowered:
        return False, None
    if lowered in TRUE_BOOL:
        return True, None
    if lowered in FALSE_BOOL:
        return False, None
    if lowered in WHALE_LABELS or lowered.startswith("whale_") or lowered.startswith("smart_"):
        return False, "whale_derived_signal"
    if lowered in INDEPENDENT_LABELS:
        return True, None
    return False, "unknown_independent_signal"


def _activity(candidate):
    whale_present = "whale_activity" in candidate and candidate.get("whale_activity") is not None
    smart_present = "smart_money" in candidate and candidate.get("smart_money") is not None
    if not whale_present and not smart_present:
        return None, None
    reasons = []
    whale = False
    smart = False
    if whale_present:
        whale, reason = _documented_bool(candidate.get("whale_activity"), "whale_activity")
        if reason:
            reasons.append(reason)
            whale = False
    if smart_present:
        smart, reason = _documented_bool(candidate.get("smart_money"), "smart_money")
        if reason:
            reasons.append(reason)
            smart = False
    if reasons:
        return None, reasons
    return whale or smart, None


def _reject(candidate_id, chain, reasons):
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

    independent, independent_reason = _independent(candidate)
    activity, activity_reasons = _activity(candidate)
    reasons = []
    if independent is None:
        reasons.append("missing_independent_signal")
    if independent_reason:
        reasons.append(independent_reason)
    if activity is None and not activity_reasons:
        reasons.append("missing_whale_activity")
    if activity_reasons:
        reasons.extend(activity_reasons)
    if reasons:
        return _reject(candidate_id, chain, reasons)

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
        "independent_labels": sorted(INDEPENDENT_LABELS),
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
