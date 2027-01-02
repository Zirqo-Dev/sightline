"""SPD-118: ordered pre-entry rug auditor with named reject reasons.

Checks run in a fixed order. The first failed check rejects the candidate and
names that check and the number that failed. Later checks are not used as the
reject reason. Missing data fails closed. This auditor reads a snapshot the
caller already collected. It does not call RugCheck and it is not a desk skip.

Fixed order:
  1. lp_pulled_or_unlocked
  2. dev_holding
  3. bundled_wallets
  4. delegated_drain
  5. authority_open
  6. top10_concentration

  python3 -m tools.offline_research rug --in FILE [--config FILE]
"""

from __future__ import annotations

import argparse
import json
import sys

from .common import ResearchError, finite_number, load_config, load_records, require_keys

CHECKS = (
    "lp_pulled_or_unlocked",
    "dev_holding",
    "bundled_wallets",
    "delegated_drain",
    "authority_open",
    "top10_concentration",
)
DEFAULTS = {
    "min_lp_locked_pct": 90.0,
    "max_dev_pct": 10.0,
    "max_bundled_wallets": 7,
    "max_delegated_drain_pct": 50.0,
    "max_top10_pct": 35.0,
}
_REVOKED = frozenset({"revoked", "none", "null"})


def _reject(candidate_id, check, value, threshold, reason):
    return {
        "id": candidate_id,
        "decision": "reject",
        "check": check,
        "value": value,
        "threshold": threshold,
        "reason": reason,
        "order": list(CHECKS),
    }


def _pass(candidate_id):
    return {
        "id": candidate_id,
        "decision": "pass",
        "check": None,
        "value": None,
        "threshold": None,
        "reason": "pass",
        "order": list(CHECKS),
    }


def _missing(candidate, field):
    return field not in candidate or candidate.get(field) is None


def audit_candidate(candidate, thresholds=None):
    cfg = require_keys(DEFAULTS, thresholds)
    min_lp = finite_number(cfg["min_lp_locked_pct"], "min_lp_locked_pct")
    max_dev = finite_number(cfg["max_dev_pct"], "max_dev_pct")
    max_bundle = int(finite_number(cfg["max_bundled_wallets"], "max_bundled_wallets"))
    max_drain = finite_number(cfg["max_delegated_drain_pct"], "max_delegated_drain_pct")
    max_top10 = finite_number(cfg["max_top10_pct"], "max_top10_pct")
    if not isinstance(candidate, dict):
        raise ResearchError("each candidate must be an object")
    candidate_id = str(candidate.get("id") or "").strip()
    if not candidate_id:
        raise ResearchError("candidate id is required")

    if _missing(candidate, "lp_pulled") or _missing(candidate, "lp_locked_pct"):
        return _reject(candidate_id, "lp_pulled_or_unlocked", None, min_lp, "missing_lp")
    pulled = candidate.get("lp_pulled")
    if not isinstance(pulled, bool):
        raise ResearchError("lp_pulled must be true or false")
    locked = finite_number(candidate.get("lp_locked_pct"), "lp_locked_pct")
    if pulled:
        return _reject(candidate_id, "lp_pulled_or_unlocked", locked, min_lp, "lp_pulled")
    if locked < min_lp:
        return _reject(candidate_id, "lp_pulled_or_unlocked", locked, min_lp, "lp_unlocked")

    if _missing(candidate, "dev_pct"):
        return _reject(candidate_id, "dev_holding", None, max_dev, "missing_dev_pct")
    dev = finite_number(candidate.get("dev_pct"), "dev_pct")
    if dev > max_dev:
        return _reject(candidate_id, "dev_holding", dev, max_dev, "dev_holding")

    if _missing(candidate, "bundled_wallet_count"):
        return _reject(candidate_id, "bundled_wallets", None, max_bundle, "missing_bundled_wallet_count")
    bundled = candidate.get("bundled_wallet_count")
    if isinstance(bundled, bool) or not isinstance(bundled, int):
        raise ResearchError("bundled_wallet_count must be an integer")
    if bundled > max_bundle:
        return _reject(candidate_id, "bundled_wallets", bundled, max_bundle, "bundled_wallets")

    if _missing(candidate, "delegated_drain_pct"):
        return _reject(candidate_id, "delegated_drain", None, max_drain, "missing_delegated_drain_pct")
    drain = finite_number(candidate.get("delegated_drain_pct"), "delegated_drain_pct")
    if drain > max_drain:
        return _reject(candidate_id, "delegated_drain", drain, max_drain, "delegated_drain")

    if _missing(candidate, "mint_authority") or _missing(candidate, "freeze_authority"):
        return _reject(candidate_id, "authority_open", None, "revoked", "missing_authority")
    mint_auth = str(candidate.get("mint_authority") or "").strip().lower()
    freeze_auth = str(candidate.get("freeze_authority") or "").strip().lower()
    if mint_auth not in _REVOKED or freeze_auth not in _REVOKED:
        value = f"mint={mint_auth or 'unknown'},freeze={freeze_auth or 'unknown'}"
        return _reject(candidate_id, "authority_open", value, "revoked", "authority_open")

    if _missing(candidate, "top10_pct"):
        return _reject(candidate_id, "top10_concentration", None, max_top10, "missing_top10_pct")
    top10 = finite_number(candidate.get("top10_pct"), "top10_pct")
    if top10 > max_top10:
        return _reject(candidate_id, "top10_concentration", top10, max_top10, "top10_concentration")

    return _pass(candidate_id)


def audit_candidates(records, thresholds=None):
    rows = [audit_candidate(row, thresholds) for row in records]
    return {
        "card": "SPD-118",
        "n": len(rows),
        "n_reject": sum(1 for row in rows if row["decision"] == "reject"),
        "n_pass": sum(1 for row in rows if row["decision"] == "pass"),
        "order": list(CHECKS),
        "rows": rows,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Run the ordered pre-entry rug auditor.")
    parser.add_argument("--in", dest="infile", required=True)
    parser.add_argument("--config")
    parser.add_argument("--min-lp-locked-pct", type=float)
    parser.add_argument("--max-dev-pct", type=float)
    parser.add_argument("--max-bundled-wallets", type=int)
    parser.add_argument("--max-delegated-drain-pct", type=float)
    parser.add_argument("--max-top10-pct", type=float)
    args = parser.parse_args(argv)
    try:
        cfg = load_config(args.config, DEFAULTS, section="rug")
        cfg = require_keys(cfg, {
            "min_lp_locked_pct": args.min_lp_locked_pct,
            "max_dev_pct": args.max_dev_pct,
            "max_bundled_wallets": args.max_bundled_wallets,
            "max_delegated_drain_pct": args.max_delegated_drain_pct,
            "max_top10_pct": args.max_top10_pct,
        })
        report = audit_candidates(load_records(args.infile), cfg)
    except ResearchError as exc:
        print(f"rug: {exc}", file=sys.stderr)
        return 2
    json.dump(report, sys.stdout, indent=1)
    sys.stdout.write("\n")
    return 0
