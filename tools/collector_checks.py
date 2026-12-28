"""Read-only schema, required-field, type, and range checks for collector payloads.

Validates parsed RugCheck, DexScreener, and Jupiter response bodies. No network,
no writes, and no schedule. Does not score a skip, price a book, or count
coverage. Coverage counts stay in tools.collector_audit.

This checks parsed bodies only. It does not read HTTP status codes (a RugCheck
HTTP 400 is outside this module) and it does not validate derived desk-data
rows.

A report is counts and issue codes. Payload values, mint ids, addresses, unknown
keys, and raw source strings are not copied out. An empty Jupiter object is a
no-route body and is accepted. A DexScreener body may be a pair, a list of
pairs, or an object with a pairs list. A top-level empty list `[]` or `pairs`
null is an issue. `{"pairs": []}` is a shaped page with no pairs.

Trading floors (pool SOL, risk score cut, impact cap) are not applied here.
Those stay on the desk. This module only asks whether the payload is usable
as collector data.

The CLI refuses book names, desk-data paths, and lst-count-data paths before
the file is opened.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from pathlib import Path

from tools.replay.load import BANNED_NAMES

SOURCES = ("rugcheck", "dexscreener", "jupiter")
_SOURCE_SET = frozenset(SOURCES)
_TXN_WINDOWS = frozenset({"m5", "h1", "h6", "h24"})
_BOOK_NAMES = frozenset(name.casefold() for name in BANNED_NAMES) | {"books.json", "captures.jsonl"}

# RugCheck score_normalised is a 0..100 figure. Raw score is a different field.
_SCORE_NORM_MIN = 0.0
_SCORE_NORM_MAX = 100.0
_PCT_MIN = 0.0
_PCT_MAX = 100.0
_DECIMALS_MIN = 0
_DECIMALS_MAX = 255
_SLIPPAGE_BPS_MIN = 0
_SLIPPAGE_BPS_MAX = 10_000
# Jupiter priceImpactPct is a fraction (0.049 = 4.9%). Values above 1 are out of range.
_IMPACT_MIN = 0.0
_IMPACT_MAX = 1.0

_READ_ERRORS = (OSError, json.JSONDecodeError, UnicodeDecodeError, ValueError, RecursionError)


class ChecksRefused(ValueError):
    """The path is not a collector payload file."""


def _float_or_none(value):
    """float(value), or None when the conversion overflows or is not finite."""
    try:
        number = float(value)
    except (OverflowError, ValueError, TypeError):
        return None
    if math.isnan(number) or math.isinf(number):
        return None
    return number


def _overflows_float(value) -> bool:
    if isinstance(value, bool) or not isinstance(value, int):
        return False
    try:
        float(value)
    except OverflowError:
        return True
    return False


def _finite(value) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return _float_or_none(value) is not None


def _as_number(value):
    """Finite number, or a numeric string. Bool, NaN, inf, and overflow are None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return _float_or_none(value)
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    return _float_or_none(text)


def _as_int(value):
    """Whole number from an int or a digit string. Bool is rejected."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and _finite(value) and value == int(value):
        return int(value)
    if not isinstance(value, str):
        return None
    text = value.strip()
    try:
        if text[:1] == "-" and text[1:].isdigit():
            return int(text)
        if not text or not text.isdigit():
            return None
        return int(text)
    except ValueError:
        return None


def _nonneg_int(value):
    number = _as_int(value)
    if number is None or number < 0:
        return None
    return number


def _issue(code: str, path: str) -> dict:
    return {"code": code, "path": path}


def _report(source: str, issues: list, **extra) -> dict:
    out = {
        "source": source,
        "ok": not issues,
        "issue_count": len(issues),
        "issues": issues,
    }
    out.update(extra)
    return out


def _need_object(payload, source: str):
    if isinstance(payload, dict):
        return None
    return _report(source, [_issue("not_object", "$")])


def _require_key(obj: dict, key: str, path: str, issues: list) -> bool:
    if key not in obj:
        issues.append(_issue("missing_field", path))
        return False
    return True


def _require_str(obj: dict, key: str, path: str, issues: list, *, allow_empty=False) -> None:
    if not _require_key(obj, key, path, issues):
        return
    value = obj[key]
    if not isinstance(value, str) or (not allow_empty and not value):
        issues.append(_issue("bad_type", path))


def _optional_str_or_null(obj: dict, key: str, path: str, issues: list) -> None:
    if key not in obj:
        return
    value = obj[key]
    if value is None:
        return
    if not isinstance(value, str):
        issues.append(_issue("bad_type", path))


def _require_bool(obj: dict, key: str, path: str, issues: list) -> None:
    if not _require_key(obj, key, path, issues):
        return
    if not isinstance(obj[key], bool):
        issues.append(_issue("bad_type", path))


def _require_list(obj: dict, key: str, path: str, issues: list):
    if not _require_key(obj, key, path, issues):
        return None
    value = obj[key]
    if not isinstance(value, list):
        issues.append(_issue("bad_type", path))
        return None
    return value


def _check_number_range(value, path: str, issues: list, lo, hi, *, as_string=False) -> None:
    if _overflows_float(value):
        issues.append(_issue("out_of_range", path))
        return
    number = _as_number(value) if as_string or isinstance(value, (int, float)) else None
    if number is None:
        issues.append(_issue("bad_type", path))
        return
    if number < lo or number > hi:
        issues.append(_issue("out_of_range", path))


def _check_nonneg_number(value, path: str, issues: list, *, as_string=False) -> None:
    if _overflows_float(value):
        issues.append(_issue("out_of_range", path))
        return
    number = _as_number(value) if as_string or isinstance(value, (int, float)) else None
    if number is None:
        issues.append(_issue("bad_type", path))
        return
    if number < 0:
        issues.append(_issue("out_of_range", path))


def _check_holder(row, path: str, issues: list) -> None:
    if not isinstance(row, dict):
        issues.append(_issue("bad_type", path))
        return
    if "pct" not in row:
        issues.append(_issue("missing_field", path + ".pct"))
    else:
        _check_number_range(row["pct"], path + ".pct", issues, _PCT_MIN, _PCT_MAX)
    for key in ("address", "owner"):
        if key in row and row[key] is not None and not isinstance(row[key], str):
            issues.append(_issue("bad_type", path + "." + key))


def _check_market(row, path: str, issues: list) -> None:
    if not isinstance(row, dict):
        issues.append(_issue("bad_type", path))
        return
    _require_str(row, "pubkey", path + ".pubkey", issues)
    _require_str(row, "marketType", path + ".marketType", issues)
    if "lp" not in row or row["lp"] is None:
        return
    lp = row["lp"]
    if not isinstance(lp, dict):
        issues.append(_issue("bad_type", path + ".lp"))
        return
    if "lpLockedPct" in lp and lp["lpLockedPct"] is not None:
        _check_number_range(lp["lpLockedPct"], path + ".lp.lpLockedPct", issues, _PCT_MIN, _PCT_MAX)


def _check_risk(row, path: str, issues: list) -> None:
    if not isinstance(row, dict):
        issues.append(_issue("bad_type", path))
        return
    if "level" in row and row["level"] is not None and not isinstance(row["level"], str):
        issues.append(_issue("bad_type", path + ".level"))
    if "score" in row and row["score"] is not None:
        if _overflows_float(row["score"]):
            issues.append(_issue("out_of_range", path + ".score"))
        elif not _finite(row["score"]):
            issues.append(_issue("bad_type", path + ".score"))
        elif row["score"] < 0:
            issues.append(_issue("out_of_range", path + ".score"))
    if "name" in row and row["name"] is not None and not isinstance(row["name"], str):
        issues.append(_issue("bad_type", path + ".name"))


def check_rugcheck(payload) -> dict:
    """Schema, required fields, types, and ranges for one RugCheck report."""
    bad = _need_object(payload, "rugcheck")
    if bad is not None:
        return bad
    issues: list = []
    _require_str(payload, "mint", "mint", issues)
    if _require_key(payload, "score_normalised", "score_normalised", issues):
        _check_number_range(
            payload["score_normalised"],
            "score_normalised",
            issues,
            _SCORE_NORM_MIN,
            _SCORE_NORM_MAX,
        )
    _require_bool(payload, "rugged", "rugged", issues)
    for key in ("mintAuthority", "freezeAuthority"):
        if _require_key(payload, key, key, issues):
            value = payload[key]
            if value is not None and not isinstance(value, str):
                issues.append(_issue("bad_type", key))
    holders = _require_list(payload, "topHolders", "topHolders", issues)
    if holders is not None:
        for i, row in enumerate(holders):
            _check_holder(row, f"topHolders[{i}]", issues)
    markets = _require_list(payload, "markets", "markets", issues)
    if markets is not None:
        for i, row in enumerate(markets):
            _check_market(row, f"markets[{i}]", issues)
    if _require_key(payload, "token", "token", issues):
        token = payload["token"]
        if not isinstance(token, dict):
            issues.append(_issue("bad_type", "token"))
        else:
            if _require_key(token, "supply", "token.supply", issues):
                _check_nonneg_number(token["supply"], "token.supply", issues)
            if _require_key(token, "decimals", "token.decimals", issues):
                decimals = token["decimals"]
                if isinstance(decimals, bool) or not isinstance(decimals, int):
                    issues.append(_issue("bad_type", "token.decimals"))
                elif decimals < _DECIMALS_MIN or decimals > _DECIMALS_MAX:
                    issues.append(_issue("out_of_range", "token.decimals"))
    if "risks" in payload:
        risks = payload["risks"]
        if risks is None:
            pass
        elif not isinstance(risks, list):
            issues.append(_issue("bad_type", "risks"))
        else:
            for i, row in enumerate(risks):
                _check_risk(row, f"risks[{i}]", issues)
    _optional_str_or_null(payload, "creator", "creator", issues)
    if "totalHolders" in payload and payload["totalHolders"] is not None:
        if _nonneg_int(payload["totalHolders"]) is None:
            issues.append(_issue("bad_type" if _as_int(payload["totalHolders"]) is None else "out_of_range", "totalHolders"))
    for key in ("price", "totalMarketLiquidity", "creatorBalance", "score"):
        if key in payload and payload[key] is not None:
            _check_nonneg_number(payload[key], key, issues)
    return _report("rugcheck", issues)


def _token_side(obj, path: str, issues: list) -> None:
    if not isinstance(obj, dict):
        issues.append(_issue("bad_type", path))
        return
    _require_str(obj, "address", path + ".address", issues)


def _check_txns(txns, path: str, issues: list) -> None:
    if not isinstance(txns, dict):
        issues.append(_issue("bad_type", path + ".txns"))
        return
    unknown = False
    for window, block in txns.items():
        if window not in _TXN_WINDOWS:
            unknown = True
            continue
        wpath = path + ".txns." + window
        if not isinstance(block, dict):
            issues.append(_issue("bad_type", wpath))
            continue
        for side in ("buys", "sells"):
            if side in block and block[side] is not None:
                if _nonneg_int(block[side]) is None:
                    code = "bad_type" if _as_int(block[side]) is None else "out_of_range"
                    issues.append(_issue(code, wpath + "." + side))
    if unknown:
        issues.append(_issue("unknown_key", path + ".txns"))


def _check_pair(pair, path: str, issues: list) -> None:
    if not isinstance(pair, dict):
        issues.append(_issue("not_object", path))
        return
    _require_str(pair, "chainId", path + ".chainId", issues)
    _require_str(pair, "dexId", path + ".dexId", issues)
    _require_str(pair, "pairAddress", path + ".pairAddress", issues)
    if _require_key(pair, "baseToken", path + ".baseToken", issues):
        _token_side(pair["baseToken"], path + ".baseToken", issues)
    if _require_key(pair, "quoteToken", path + ".quoteToken", issues):
        _token_side(pair["quoteToken"], path + ".quoteToken", issues)
    if _require_key(pair, "pairCreatedAt", path + ".pairCreatedAt", issues):
        created = pair["pairCreatedAt"]
        if _overflows_float(created):
            issues.append(_issue("out_of_range", path + ".pairCreatedAt"))
        elif not _finite(created):
            issues.append(_issue("bad_type", path + ".pairCreatedAt"))
        elif created <= 0:
            issues.append(_issue("out_of_range", path + ".pairCreatedAt"))
    for key in ("priceNative", "priceUsd"):
        if key in pair and pair[key] is not None:
            _check_nonneg_number(pair[key], path + "." + key, issues, as_string=True)
    if "liquidity" in pair and pair["liquidity"] is not None:
        liq = pair["liquidity"]
        if not isinstance(liq, dict):
            issues.append(_issue("bad_type", path + ".liquidity"))
        else:
            for key in ("usd", "base", "quote"):
                if key in liq and liq[key] is not None:
                    _check_nonneg_number(liq[key], path + ".liquidity." + key, issues, as_string=True)
    if "txns" in pair and pair["txns"] is not None:
        _check_txns(pair["txns"], path, issues)
    for key in ("fdv", "marketCap"):
        if key in pair and pair[key] is not None:
            _check_nonneg_number(pair[key], path + "." + key, issues, as_string=True)


def _dex_pairs(payload):
    """(pairs, envelope_issues). pairs is a list when the envelope is usable."""
    if isinstance(payload, list):
        if not payload:
            return None, [_issue("empty", "$")]
        return payload, []
    if not isinstance(payload, dict):
        return None, [_issue("not_object", "$")]
    if "pairs" in payload:
        pairs = payload["pairs"]
        if pairs is None:
            return None, [_issue("empty", "pairs")]
        if not isinstance(pairs, list):
            return None, [_issue("bad_type", "pairs")]
        return pairs, []
    if "pairAddress" in payload or "dexId" in payload or "baseToken" in payload:
        return [payload], []
    return None, [_issue("missing_field", "pairs")]


def check_dexscreener(payload) -> dict:
    """Schema, required fields, types, and ranges for a DexScreener pair page."""
    pairs, issues = _dex_pairs(payload)
    if pairs is None:
        return _report("dexscreener", issues, pair_count=0)
    for i, pair in enumerate(pairs):
        _check_pair(pair, f"pairs[{i}]", issues)
    return _report("dexscreener", issues, pair_count=len(pairs))


def _require_amount(obj: dict, key: str, path: str, issues: list) -> None:
    if not _require_key(obj, key, path, issues):
        return
    number = _as_int(obj[key])
    if number is None:
        issues.append(_issue("bad_type", path))
        return
    if number <= 0:
        issues.append(_issue("out_of_range", path))


def check_jupiter(payload) -> dict:
    """Schema, required fields, types, and ranges for one Jupiter quote.

    An empty object is the desk's no-route body and passes.
    """
    bad = _need_object(payload, "jupiter")
    if bad is not None:
        return bad
    if payload == {}:
        return _report("jupiter", [], no_route=True)
    issues: list = []
    _require_str(payload, "inputMint", "inputMint", issues)
    _require_str(payload, "outputMint", "outputMint", issues)
    _require_amount(payload, "inAmount", "inAmount", issues)
    _require_amount(payload, "outAmount", "outAmount", issues)
    if _require_key(payload, "routePlan", "routePlan", issues):
        route = payload["routePlan"]
        if not isinstance(route, list):
            issues.append(_issue("bad_type", "routePlan"))
        elif not route:
            issues.append(_issue("empty", "routePlan"))
        else:
            for i, step in enumerate(route):
                if not isinstance(step, dict):
                    issues.append(_issue("bad_type", f"routePlan[{i}]"))
    if "priceImpactPct" in payload and payload["priceImpactPct"] is not None:
        _check_number_range(
            payload["priceImpactPct"],
            "priceImpactPct",
            issues,
            _IMPACT_MIN,
            _IMPACT_MAX,
            as_string=True,
        )
    if "slippageBps" in payload and payload["slippageBps"] is not None:
        bps = payload["slippageBps"]
        if isinstance(bps, bool) or not isinstance(bps, int):
            parsed = _as_int(bps)
            if parsed is None:
                issues.append(_issue("bad_type", "slippageBps"))
            elif parsed < _SLIPPAGE_BPS_MIN or parsed > _SLIPPAGE_BPS_MAX:
                issues.append(_issue("out_of_range", "slippageBps"))
        elif bps < _SLIPPAGE_BPS_MIN or bps > _SLIPPAGE_BPS_MAX:
            issues.append(_issue("out_of_range", "slippageBps"))
    if "swapMode" in payload and payload["swapMode"] is not None:
        if not isinstance(payload["swapMode"], str) or not payload["swapMode"]:
            issues.append(_issue("bad_type", "swapMode"))
    return _report("jupiter", issues, no_route=False)


_CHECKERS = {
    "rugcheck": check_rugcheck,
    "dexscreener": check_dexscreener,
    "jupiter": check_jupiter,
}


def check_payload(source: str, payload) -> dict:
    """Run the checker named by source. Unknown source is not ok."""
    if not isinstance(source, str) or source not in _CHECKERS:
        return {
            "source": None,
            "ok": False,
            "issue_count": 1,
            "issues": [_issue("unknown_source", "source")],
        }
    return _CHECKERS[source](payload)


def check_bundle(bundle) -> dict:
    """Check rugcheck, dexscreener, and jupiter keys. Unknown keys fail."""
    if not isinstance(bundle, dict):
        return {
            "ok": False,
            "issue_count": 1,
            "issues": [_issue("not_object", "$")],
            "reports": {},
        }
    reports = {}
    issues = []
    unknown = False
    for key in bundle:
        if key not in _SOURCE_SET:
            unknown = True
            continue
        reports[key] = check_payload(key, bundle[key])
        if not reports[key]["ok"]:
            issues.append(_issue("source_failed", key))
    if unknown:
        issues.append(_issue("unknown_key", "bundle"))
    if not reports and not unknown:
        issues.append(_issue("missing_field", "rugcheck|dexscreener|jupiter"))
    return {
        "ok": not issues,
        "issue_count": len(issues),
        "issues": issues,
        "reports": reports,
    }


def _resolved_path(path: Path) -> Path:
    try:
        return Path(os.path.realpath(path))
    except OSError as exc:
        raise ChecksRefused("refused: path cannot be resolved") from exc


def _refuse_path(path: Path) -> None:
    """Book names, desk-data, and lst-count-data, before the file is opened."""
    given = Path(path)
    resolved = _resolved_path(given)
    for item in (given, resolved):
        if item.name.casefold() in _BOOK_NAMES:
            raise ChecksRefused("refused: book path is not a payload source")
        folded = tuple(part.casefold() for part in item.parts)
        if "lst-count-data" in folded:
            raise ChecksRefused("refused: lst-count-data is not a payload source")
        if "desk-data" in folded:
            raise ChecksRefused("refused: desk-data is not a payload source")


def _read_json(path: Path):
    _refuse_path(path)
    text = path.read_text(encoding="utf-8")
    return json.loads(text)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m tools.collector_checks",
        description="Read-only schema checks for RugCheck, DexScreener, and Jupiter payloads.",
    )
    parser.add_argument("--source", choices=SOURCES, help="payload source")
    parser.add_argument("--file", help="JSON file to read; omit to read stdin")
    parser.add_argument("--bundle", action="store_true", help="file is an object of source payloads")
    args = parser.parse_args(list(sys.argv[1:] if argv is None else argv))
    try:
        if args.file:
            payload = _read_json(Path(args.file))
        else:
            payload = json.loads(sys.stdin.read())
        if args.bundle:
            report = check_bundle(payload)
        else:
            if not args.source:
                print("checks: pass --source or --bundle", file=sys.stderr)
                return 2
            report = check_payload(args.source, payload)
        json.dump(report, sys.stdout, indent=1, sort_keys=True)
        sys.stdout.write("\n")
        return 0 if report.get("ok") else 1
    except ChecksRefused as exc:
        print(f"checks: {exc}", file=sys.stderr)
        return 2
    except _READ_ERRORS:
        print("checks: input could not be read", file=sys.stderr)
        return 2
    except Exception:
        print("checks: input could not be read", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
