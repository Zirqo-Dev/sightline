"""Offline swap-parser quality scorer. No network, no writes, no schedule.

Compares parsed swap records with raw pre/post token balance deltas and
prints a per-DEX summary: match, missed, wrong_amount, wrong_direction.
A match is a parse whose signed legs agree with the balance deltas within
tolerance. Direction is judged from those signed legs, so an equivalent
description of the same flows still matches.

Edge rules:
  Failed transactions (`failed: true`) are not swaps. A null parse is
  unscored. A parse that still reports a swap is spurious.
  Split fills are a `parsed` list. Fills must share direction and mints;
  token and quote amounts are summed and compared with the net deltas.
  The owner SOL delta is restored by `fee_raw` and signed `rent_raw`
  (positive rent paid, negative rent refunded on account close) when the
  owner paid the fee. WSOL balances count toward the SOL leg.
  When `parsed` is present, the swap legs are the two mints named in that
  parse, after fee, rent, and WSOL adjustment. Any other moving mint is
  never `wrong_direction` by itself. Human units are not compared across
  mints. When `parsed` is null, a SOL or WSOL outflow of at most 10000000
  lamports is ignored if it is the only outflow, so an airdrop plus a
  transaction fee with no `fee_raw` is `unscored`. After that adjustment, a
  null parse with at least one inflow and one outflow is `missed`, even if
  extra legs are present. A real swap whose SOL outflow is larger than
  10000000 lamports and whose token comes in is still `missed`.
  `extra_leg` is a fixture-shape flag: the named swap legs matched, and
  another unrelated leg also moved. It stays in the summary table. A case
  scores non-failing `extra_leg` only when the parsed legs match the true
  swap legs and the extra mints are distinct from the named mints. If any
  extra mint moved in the same direction as a named leg, the choice of swap
  mint is ambiguous. An ambiguous case must declare the expected swap mints
  in `swap_mints` (two mint names). If the parse names those mints, the case
  is non-failing `extra_leg`. If the parse names a different mint, the case
  is `wrong_direction`. If an ambiguous case does not declare `swap_mints`,
  the case is failing `ambiguous_extra_leg`. An extra mint that moves in a
  direction no named leg uses stays non-failing `extra_leg`.
  `fee_raw`, `rent_raw`, `wsol_mint`, and `failed` are trusted
  transaction-metadata fields. The scorer does not re-verify them against
  the chain. Omitting `fee_raw` or `rent_raw` treats them as 0, so a fee or
  rent movement stays inside the SOL delta. Omitting `wsol_mint` uses
  `quote-wsol`. Omitting `failed` treats the transaction as successful.
  `fee_payer` must be set when a sponsor paid; if it is omitted, the owner
  is assumed to have paid and `fee_raw` plus `rent_raw` are added back.
  `fee_raw` is an integer from 0 through 10000000 lamports.
  `rent_raw` is an integer from -6117840 through 6117840 lamports, and its
  absolute value cannot exceed the raw SOL movement plus `fee_raw`.
  `rel_tol` must be between 0 and 0.01 inclusive.
  `abs_tol` must be between 0 and 0.001 inclusive.

  python3 tools/swap_score.py FIXTURE [FIXTURE ...]
      [--rel-tol DECIMAL] [--abs-tol DECIMAL] [--dust-raw N]
      [--json | --table]

Fixtures are JSON or JSONL of synthetic cases. Exit status is 0 when every
scored case matches or is only a non-failing extra_leg fixture-shape flag,
1 when any scored case is missed, wrong, spurious, or ambiguous_extra_leg,
or when the input scores zero cases, and 2 when a fixture cannot be read.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass, field
from decimal import Decimal, DecimalException, InvalidOperation
from pathlib import Path

OUTCOMES = (
    "match",
    "missed",
    "wrong_amount",
    "wrong_direction",
    "spurious",
    "extra_leg",
    "ambiguous_extra_leg",
    "unscored",
)
_FAILING = frozenset(
    {"missed", "wrong_amount", "wrong_direction", "spurious", "ambiguous_extra_leg"}
)
_CASE_KEYS = frozenset(
    {
        "id",
        "dex",
        "owner",
        "pre",
        "post",
        "parsed",
        "rel_tol",
        "abs_tol",
        "dust_raw",
        "fee_raw",
        "rent_raw",
        "fee_payer",
        "sol_mint",
        "wsol_mint",
        "failed",
        "swap_mints",
    }
)
_FILE_KEYS = frozenset({"cases", "rel_tol", "abs_tol", "dust_raw"})
_BALANCE_KEYS = frozenset({"mint", "raw", "decimals", "owner"})
_PARSED_KEYS = frozenset(
    {"direction", "mint", "token_amount", "quote_mint", "quote_amount"}
)
_BUY = frozenset({"buy", "b"})
_SELL = frozenset({"sell", "s"})
MAX_REL_TOL = Decimal("0.01")
MAX_ABS_TOL = Decimal("0.001")
MAX_FEE_RAW = 10_000_000
# Three token-account rent deposits of 2_039_280 lamports.
MAX_RENT_RAW = 6_117_840
DEFAULT_SOL_MINT = "quote-sol"
DEFAULT_WSOL_MINT = "quote-wsol"
_MAX_JSON_DEPTH = 64


class ScoreError(ValueError):
    """A fixture or flag the scorer cannot use."""


@dataclass(frozen=True)
class CaseScore:
    id: str
    dex: str
    outcome: str
    reason: str


@dataclass
class DexTotals:
    dex: str
    match: int = 0
    missed: int = 0
    wrong_amount: int = 0
    wrong_direction: int = 0
    spurious: int = 0
    extra_leg: int = 0
    ambiguous_extra_leg: int = 0
    unscored: int = 0

    @property
    def scored(self) -> int:
        return (
            self.match
            + self.missed
            + self.wrong_amount
            + self.wrong_direction
            + self.spurious
            + self.extra_leg
            + self.ambiguous_extra_leg
        )

    def add(self, outcome: str) -> None:
        if outcome not in OUTCOMES:
            raise ScoreError(f"unknown outcome {outcome}")
        setattr(self, outcome, getattr(self, outcome) + 1)

    def as_dict(self) -> dict:
        return {
            "dex": self.dex,
            "scored": self.scored,
            "match": self.match,
            "missed": self.missed,
            "wrong_amount": self.wrong_amount,
            "wrong_direction": self.wrong_direction,
            "spurious": self.spurious,
            "extra_leg": self.extra_leg,
            "ambiguous_extra_leg": self.ambiguous_extra_leg,
            "unscored": self.unscored,
        }


@dataclass
class ScoreReport:
    cases: list[CaseScore] = field(default_factory=list)
    dexes: list[DexTotals] = field(default_factory=list)
    total: DexTotals = field(default_factory=lambda: DexTotals("TOTAL"))
    rel_tol: str = "0"
    abs_tol: str = "0"
    dust_raw: int = 0

    def failing(self) -> bool:
        return self.total.scored == 0 or any(case.outcome in _FAILING for case in self.cases)

    def as_dict(self) -> dict:
        return {
            "rel_tol": self.rel_tol,
            "abs_tol": self.abs_tol,
            "dust_raw": self.dust_raw,
            "dexes": [row.as_dict() for row in self.dexes],
            "total": self.total.as_dict(),
            "cases": [
                {
                    "id": case.id,
                    "dex": case.dex,
                    "outcome": case.outcome,
                    "reason": case.reason,
                }
                for case in self.cases
            ],
        }


@dataclass(frozen=True)
class LoadedCase:
    record: dict
    rel_tol: Decimal
    abs_tol: Decimal
    dust_raw: int


def _decimal(value, field: str) -> Decimal:
    if isinstance(value, bool) or value is None:
        raise ScoreError(f"{field} is not a decimal")
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ScoreError(f"{field} is not a decimal")
        return value
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            raise ScoreError(f"{field} is not a decimal")
        return Decimal(str(value))
    if isinstance(value, str):
        text = value.strip()
        if not text:
            raise ScoreError(f"{field} is not a decimal")
        try:
            out = Decimal(text)
        except (InvalidOperation, DecimalException) as exc:
            raise ScoreError(f"{field} is not a decimal") from exc
        if not out.is_finite():
            raise ScoreError(f"{field} is not a decimal")
        return out
    raise ScoreError(f"{field} is not a decimal")


def _nonneg_decimal(value, field: str) -> Decimal:
    out = _decimal(value, field)
    if out < 0:
        raise ScoreError(f"{field} must be >= 0")
    return out


def _rel_tol(value, field: str) -> Decimal:
    out = _nonneg_decimal(value, field)
    if out > MAX_REL_TOL:
        raise ScoreError(f"{field} must be <= {MAX_REL_TOL}")
    return out


def _abs_tol(value, field: str) -> Decimal:
    out = _nonneg_decimal(value, field)
    if out > MAX_ABS_TOL:
        raise ScoreError(f"{field} must be <= {MAX_ABS_TOL}")
    return out


def _fee_raw(value, field: str) -> int:
    out = _raw_int(value, field)
    if out > MAX_FEE_RAW:
        raise ScoreError(f"{field} must be <= {MAX_FEE_RAW}")
    return out


def _rent_raw(value, field: str) -> int:
    out = _signed_int(value, field)
    if abs(out) > MAX_RENT_RAW:
        raise ScoreError(f"{field} must be between -{MAX_RENT_RAW} and {MAX_RENT_RAW}")
    return out


def _raw_int(value, field: str) -> int:
    if isinstance(value, bool) or value is None:
        raise ScoreError(f"{field} is not an integer")
    if isinstance(value, int):
        if value < 0:
            raise ScoreError(f"{field} must be >= 0")
        return value
    if isinstance(value, str) and value.isdigit():
        try:
            return int(value)
        except ValueError as exc:
            raise ScoreError(f"{field} is not an integer") from exc
    raise ScoreError(f"{field} is not an integer")


def _signed_int(value, field: str) -> int:
    if isinstance(value, bool) or value is None:
        raise ScoreError(f"{field} is not an integer")
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        text = value.strip()
        if text.startswith("-"):
            digits = text[1:]
            sign = -1
        else:
            digits = text
            sign = 1
        if digits.isdigit():
            try:
                return sign * int(digits)
            except ValueError as exc:
                raise ScoreError(f"{field} is not an integer") from exc
    raise ScoreError(f"{field} is not an integer")


def _decimals(value, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0 or value > 18:
        raise ScoreError(f"{field} must be an integer from 0 to 18")
    return value


def _dust(value, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ScoreError(f"{field} must be a non-negative integer")
    return value


def _text(value, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ScoreError(f"{field} must be a non-empty string")
    return value.strip()


def _direction(value) -> str:
    if not isinstance(value, str):
        raise ScoreError("parsed.direction must be buy or sell")
    key = value.strip().lower()
    if key in _BUY:
        return "buy"
    if key in _SELL:
        return "sell"
    raise ScoreError("parsed.direction must be buy or sell")


def _human(raw: int, decimals: int) -> Decimal:
    return Decimal(raw).scaleb(-decimals)


def _close(got: Decimal, expected: Decimal, rel_tol: Decimal, abs_tol: Decimal) -> bool:
    diff = abs(got - expected)
    limit = abs_tol
    if rel_tol:
        limit = max(limit, rel_tol * abs(expected))
    return diff <= limit


def _check_keys(row: dict, allowed: frozenset[str], label: str) -> None:
    extra = set(row) - allowed
    if extra:
        names = ", ".join(sorted(extra))
        raise ScoreError(f"{label}: unknown field {names}")


def _validate_balances(rows, label: str) -> list[dict]:
    if not isinstance(rows, list):
        raise ScoreError(f"{label} must be a list")
    out = []
    for index, row in enumerate(rows):
        where = f"{label}[{index}]"
        if not isinstance(row, dict):
            raise ScoreError(f"{where} must be an object")
        _check_keys(row, _BALANCE_KEYS, where)
        mint = _text(row.get("mint"), f"{where}.mint")
        raw = _raw_int(row.get("raw"), f"{where}.raw")
        decimals = _decimals(row.get("decimals"), f"{where}.decimals")
        owner = row.get("owner")
        if owner is not None:
            owner = _text(owner, f"{where}.owner")
        out.append({"mint": mint, "raw": raw, "decimals": decimals, "owner": owner})
    return out


def _validate_parsed_one(parsed, label: str) -> dict:
    if not isinstance(parsed, dict):
        raise ScoreError(f"{label}.parsed must be an object or null")
    _check_keys(parsed, _PARSED_KEYS, f"{label}.parsed")
    missing = [key for key in sorted(_PARSED_KEYS) if key not in parsed]
    if missing:
        raise ScoreError(f"{label}.parsed missing {', '.join(missing)}")
    mint = _text(parsed.get("mint"), f"{label}.parsed.mint")
    quote_mint = _text(parsed.get("quote_mint"), f"{label}.parsed.quote_mint")
    if mint == quote_mint:
        raise ScoreError(f"{label}.parsed mint and quote_mint must differ")
    token_amount = _nonneg_decimal(parsed.get("token_amount"), f"{label}.parsed.token_amount")
    quote_amount = _nonneg_decimal(parsed.get("quote_amount"), f"{label}.parsed.quote_amount")
    return {
        "direction": _direction(parsed.get("direction")),
        "mint": mint,
        "token_amount": token_amount,
        "quote_mint": quote_mint,
        "quote_amount": quote_amount,
    }


def _validate_parsed(parsed, label: str):
    if parsed is None:
        return None
    if isinstance(parsed, list):
        if not parsed:
            raise ScoreError(f"{label}.parsed fills must be a non-empty list")
        fills = [_validate_parsed_one(item, f"{label}.fills[{index}]") for index, item in enumerate(parsed)]
        first = fills[0]
        token = Decimal(0)
        quote = Decimal(0)
        for fill in fills:
            if (
                fill["direction"] != first["direction"]
                or fill["mint"] != first["mint"]
                or fill["quote_mint"] != first["quote_mint"]
            ):
                raise ScoreError(f"{label}.parsed fills must share direction and mints")
            token += fill["token_amount"]
            quote += fill["quote_amount"]
        return {
            "direction": first["direction"],
            "mint": first["mint"],
            "token_amount": token,
            "quote_mint": first["quote_mint"],
            "quote_amount": quote,
        }
    return _validate_parsed_one(parsed, label)


def validate_case(record: dict) -> dict:
    if not isinstance(record, dict):
        raise ScoreError("case must be an object")
    _check_keys(record, _CASE_KEYS, "case")
    case_id = _text(record.get("id"), "case.id")
    dex = _text(record.get("dex"), f"{case_id}.dex")
    if dex.upper() == "TOTAL":
        raise ScoreError(f"{case_id}.dex cannot be TOTAL")
    owner = _text(record.get("owner"), f"{case_id}.owner")
    if "pre" not in record or "post" not in record:
        raise ScoreError(f"{case_id} needs pre and post balances")
    if "parsed" not in record:
        raise ScoreError(f"{case_id} needs parsed (object, list, or null)")
    failed = record.get("failed", False)
    if not isinstance(failed, bool):
        raise ScoreError(f"{case_id}.failed must be a boolean")
    out = {
        "id": case_id,
        "dex": dex,
        "owner": owner,
        "pre": _validate_balances(record.get("pre"), f"{case_id}.pre"),
        "post": _validate_balances(record.get("post"), f"{case_id}.post"),
        "parsed": _validate_parsed(record.get("parsed"), case_id),
        "failed": failed,
        "fee_raw": _fee_raw(record.get("fee_raw", 0), f"{case_id}.fee_raw"),
        "rent_raw": _rent_raw(record.get("rent_raw", 0), f"{case_id}.rent_raw"),
        "sol_mint": _text(record.get("sol_mint", DEFAULT_SOL_MINT), f"{case_id}.sol_mint"),
        "wsol_mint": _text(record.get("wsol_mint", DEFAULT_WSOL_MINT), f"{case_id}.wsol_mint"),
    }
    if out["sol_mint"] == out["wsol_mint"]:
        raise ScoreError(f"{case_id}: sol_mint and wsol_mint must differ")
    fee_payer = record.get("fee_payer", owner)
    out["fee_payer"] = _text(fee_payer, f"{case_id}.fee_payer")
    if "rel_tol" in record:
        out["rel_tol"] = _rel_tol(record.get("rel_tol"), f"{case_id}.rel_tol")
    if "abs_tol" in record:
        out["abs_tol"] = _abs_tol(record.get("abs_tol"), f"{case_id}.abs_tol")
    if "dust_raw" in record:
        out["dust_raw"] = _dust(record.get("dust_raw"), f"{case_id}.dust_raw")
    if "swap_mints" in record:
        out["swap_mints"] = _swap_mints(record.get("swap_mints"), f"{case_id}.swap_mints")
    return out


def _swap_mints(value, field: str) -> list[str]:
    if not isinstance(value, list) or len(value) != 2:
        raise ScoreError(f"{field} must be two mint names")
    mints = [_text(item, field) for item in value]
    if mints[0] == mints[1]:
        raise ScoreError(f"{field} mints must differ")
    return mints


def _owner_totals(case: dict) -> tuple[dict[str, int], dict[str, int], dict[str, int]]:
    pre: dict[str, int] = {}
    post: dict[str, int] = {}
    decimals: dict[str, int] = {}
    for side, bucket in (("pre", pre), ("post", post)):
        for row in case[side]:
            owner = row["owner"] if row["owner"] is not None else case["owner"]
            if owner != case["owner"]:
                continue
            mint = row["mint"]
            if mint in decimals and decimals[mint] != row["decimals"]:
                raise ScoreError(f"{case['id']}: decimals disagree for {mint}")
            decimals[mint] = row["decimals"]
            bucket[mint] = bucket.get(mint, 0) + row["raw"]
    return pre, post, decimals


def _canonical_mint(case: dict, mint: str) -> str:
    if mint == case["wsol_mint"]:
        return case["sol_mint"]
    return mint


def _balance_legs(case: dict, dust_raw: int) -> dict[str, tuple[int, int]]:
    """Signed raw deltas for the case owner, after WSOL, fee, rent, and dust."""
    pre, post, decimals = _owner_totals(case)
    sol = case["sol_mint"]
    wsol = case["wsol_mint"]
    if wsol in decimals:
        if sol in decimals and decimals[sol] != decimals[wsol]:
            raise ScoreError(f"{case['id']}: decimals disagree for SOL and WSOL")
        decimals[sol] = decimals.get(sol, decimals[wsol])
        pre[sol] = pre.get(sol, 0) + pre.get(wsol, 0)
        post[sol] = post.get(sol, 0) + post.get(wsol, 0)
        pre.pop(wsol, None)
        post.pop(wsol, None)
        decimals.pop(wsol, None)
    raw_sol_delta = post.get(sol, 0) - pre.get(sol, 0)
    if case["fee_payer"] == case["owner"] and (case["fee_raw"] or case["rent_raw"]):
        if sol not in decimals and wsol not in decimals:
            raise ScoreError(f"{case['id']}: fee_raw or rent_raw needs a SOL or WSOL balance")
        if abs(case["rent_raw"]) > abs(raw_sol_delta) + case["fee_raw"]:
            raise ScoreError(f"{case['id']}: rent_raw is inconsistent with the SOL delta")
        if sol not in decimals:
            decimals[sol] = 9
        # Fee and rent paid by the owner made the SOL delta more negative.
        # A rent refund made it more positive. Add both back so the swap
        # amount is the economic SOL leg.
        post[sol] = post.get(sol, 0) + case["fee_raw"] + case["rent_raw"]
        pre.setdefault(sol, 0)
    legs: dict[str, tuple[int, int]] = {}
    for mint in set(pre) | set(post) | set(decimals):
        if mint not in decimals:
            continue
        delta = post.get(mint, 0) - pre.get(mint, 0)
        if delta == 0 or abs(delta) <= dust_raw:
            continue
        legs[mint] = (delta, decimals[mint])
    return legs


def _human_legs(case: dict, dust_raw: int) -> dict[str, Decimal]:
    legs = _balance_legs(case, dust_raw)
    return {mint: _human(delta, decimals) for mint, (delta, decimals) in legs.items()}


def expected_flows(case: dict, dust_raw: int) -> dict[str, Decimal] | None:
    """Exactly one inflow and one outflow. Used when there is no parse to name the legs."""
    human = _human_legs(case, dust_raw)
    incoming = [mint for mint, amount in human.items() if amount > 0]
    outgoing = [mint for mint, amount in human.items() if amount < 0]
    if len(incoming) != 1 or len(outgoing) != 1:
        return None
    return {incoming[0]: human[incoming[0]], outgoing[0]: human[outgoing[0]]}


def _null_parse_directions(case: dict, dust_raw: int) -> tuple[list[str], list[str]]:
    """Inflows and outflows for a null parse, ignoring a fee-sized sole SOL outflow."""
    legs = _balance_legs(case, dust_raw)
    incoming: list[str] = []
    outgoing: list[str] = []
    for mint, (delta, decimals) in legs.items():
        amount = _human(delta, decimals)
        if amount > 0:
            incoming.append(mint)
        elif amount < 0:
            outgoing.append(mint)
    sol = case["sol_mint"]
    if outgoing == [sol]:
        raw_delta, _decimals = legs[sol]
        if abs(raw_delta) <= MAX_FEE_RAW:
            outgoing = []
    return incoming, outgoing


def _extra_shares_named_direction(
    case: dict, parsed: dict, dust_raw: int, extra: list[str]
) -> bool:
    """True when an extra mint moved the same way as a named swap leg."""
    human = _human_legs(case, dust_raw)
    named = (
        _canonical_mint(case, parsed["mint"]),
        _canonical_mint(case, parsed["quote_mint"]),
    )
    named_signs = set()
    for mint in named:
        amount = human.get(mint, Decimal(0))
        if amount > 0:
            named_signs.add(1)
        elif amount < 0:
            named_signs.add(-1)
    for mint in extra:
        amount = human.get(mint, Decimal(0))
        if amount > 0 and 1 in named_signs:
            return True
        if amount < 0 and -1 in named_signs:
            return True
    return False


def parsed_leg_flows(case: dict, parsed: dict, dust_raw: int) -> tuple[dict[str, Decimal], list[str]]:
    """Deltas for the two mints named in the parse, plus any other moving mints."""
    human = _human_legs(case, dust_raw)
    mint = _canonical_mint(case, parsed["mint"])
    quote_mint = _canonical_mint(case, parsed["quote_mint"])
    named = {
        mint: human.get(mint, Decimal(0)),
        quote_mint: human.get(quote_mint, Decimal(0)),
    }
    extra = sorted(other for other in human if other not in named)
    return named, extra


def parsed_flows(parsed: dict, case: dict | None = None) -> dict[str, Decimal]:
    token = parsed["token_amount"]
    quote = parsed["quote_amount"]
    mint = parsed["mint"]
    quote_mint = parsed["quote_mint"]
    if case is not None:
        mint = _canonical_mint(case, mint)
        quote_mint = _canonical_mint(case, quote_mint)
    if mint == quote_mint:
        raise ScoreError("parsed mint and quote_mint collapse to the same SOL leg")
    if parsed["direction"] == "buy":
        return {mint: token, quote_mint: -quote}
    return {mint: -token, quote_mint: quote}


def score_case(
    record: dict,
    *,
    rel_tol: Decimal = Decimal(0),
    abs_tol: Decimal = Decimal(0),
    dust_raw: int = 0,
) -> CaseScore:
    case = validate_case(record)
    case_rel = case.get("rel_tol", rel_tol)
    case_abs = _abs_tol(case.get("abs_tol", abs_tol), "abs_tol")
    case_dust = case.get("dust_raw", dust_raw)
    if case_rel > MAX_REL_TOL:
        raise ScoreError("rel_tol must be <= 0.01")
    parsed = case["parsed"]
    if case["failed"]:
        if parsed is None:
            return CaseScore(case["id"], case["dex"], "unscored", "failed_tx")
        return CaseScore(case["id"], case["dex"], "spurious", "failed_tx")
    if parsed is None:
        incoming, outgoing = _null_parse_directions(case, case_dust)
        if incoming and outgoing:
            return CaseScore(case["id"], case["dex"], "missed", "no_parse")
        return CaseScore(case["id"], case["dex"], "unscored", "not_a_swap")
    try:
        flows = parsed_flows(parsed, case)
    except ScoreError:
        return CaseScore(case["id"], case["dex"], "wrong_direction", "mints")
    declared = case.get("swap_mints")
    if declared is not None:
        parsed_mints = {
            _canonical_mint(case, parsed["mint"]),
            _canonical_mint(case, parsed["quote_mint"]),
        }
        declared_mints = {_canonical_mint(case, mint) for mint in declared}
        if parsed_mints != declared_mints:
            return CaseScore(case["id"], case["dex"], "wrong_direction", "mints")
    expected, extra = parsed_leg_flows(case, parsed, case_dust)
    named_in = [mint for mint, amount in expected.items() if amount > 0]
    named_out = [mint for mint, amount in expected.items() if amount < 0]
    if not named_in and not named_out:
        return CaseScore(case["id"], case["dex"], "spurious", "not_a_swap")
    if any(amount == 0 for amount in expected.values()):
        return CaseScore(case["id"], case["dex"], "wrong_direction", "mints")
    if len(named_in) != 1 or len(named_out) != 1:
        return CaseScore(case["id"], case["dex"], "spurious", "not_a_swap")
    for mint, exp in expected.items():
        got = flows[mint]
        if exp != 0 and got != 0 and (exp > 0) != (got > 0):
            return CaseScore(case["id"], case["dex"], "wrong_direction", "sign")
    failed_legs = [
        mint
        for mint, exp in expected.items()
        if not _close(flows[mint], exp, case_rel, case_abs)
    ]
    if failed_legs:
        canon_mint = _canonical_mint(case, parsed["mint"])
        canon_quote = _canonical_mint(case, parsed["quote_mint"])
        token_failed = canon_mint in failed_legs
        quote_failed = canon_quote in failed_legs
        if token_failed and quote_failed:
            reason = "both"
        elif token_failed:
            reason = "token"
        elif quote_failed:
            reason = "quote"
        else:
            reason = "amount"
        return CaseScore(case["id"], case["dex"], "wrong_amount", reason)
    if extra:
        if declared is not None:
            return CaseScore(case["id"], case["dex"], "extra_leg", "extra_leg")
        if _extra_shares_named_direction(case, parsed, case_dust, extra):
            return CaseScore(
                case["id"], case["dex"], "ambiguous_extra_leg", "ambiguous_extra_leg"
            )
        return CaseScore(case["id"], case["dex"], "extra_leg", "extra_leg")
    return CaseScore(case["id"], case["dex"], "match", "")


def _reject_constant(name: str):
    raise ScoreError("fixture contains a non-finite JSON number")


def _object_no_duplicates(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ScoreError("fixture contains a duplicate JSON key")
        out[key] = value
    return out


def _reject_nonfinite(value, depth: int = 0) -> None:
    if depth > _MAX_JSON_DEPTH:
        raise ScoreError("fixture JSON is nested too deeply")
    if isinstance(value, float) and (value != value or value in (float("inf"), float("-inf"))):
        raise ScoreError("fixture contains a non-finite JSON number")
    if isinstance(value, dict):
        for item in value.values():
            _reject_nonfinite(item, depth + 1)
    elif isinstance(value, list):
        for item in value:
            _reject_nonfinite(item, depth + 1)


def _parse_json_text(text: str, name: str):
    try:
        payload = json.loads(
            text,
            object_pairs_hook=_object_no_duplicates,
            parse_constant=_reject_constant,
        )
    except ScoreError:
        raise
    except json.JSONDecodeError as exc:
        raise ScoreError(f"{name}: fixture is not valid JSON") from exc
    except ValueError as exc:
        raise ScoreError(f"{name}: fixture integer is too large") from exc
    except RecursionError as exc:
        raise ScoreError(f"{name}: fixture JSON is nested too deeply") from exc
    _reject_nonfinite(payload)
    return payload


def _cases_from_payload(payload, name: str) -> tuple[list, dict]:
    defaults: dict = {}
    if isinstance(payload, list):
        return payload, defaults
    if not isinstance(payload, dict):
        raise ScoreError(f"{name}: fixture must be an object or a list")
    _check_keys(payload, _FILE_KEYS, name)
    if "cases" not in payload:
        raise ScoreError(f"{name}: fixture object needs cases")
    if not isinstance(payload["cases"], list):
        raise ScoreError(f"{name}: cases must be a list")
    if "rel_tol" in payload:
        defaults["rel_tol"] = _rel_tol(payload["rel_tol"], f"{name}.rel_tol")
    if "abs_tol" in payload:
        defaults["abs_tol"] = _abs_tol(payload["abs_tol"], f"{name}.abs_tol")
    if "dust_raw" in payload:
        defaults["dust_raw"] = _dust(payload["dust_raw"], f"{name}.dust_raw")
    return payload["cases"], defaults


def load_fixture(
    path: Path,
    *,
    rel_tol: Decimal | None = None,
    abs_tol: Decimal | None = None,
    dust_raw: int | None = None,
) -> list[LoadedCase]:
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise ScoreError(f"{path.name}: fixture is not valid UTF-8") from exc
    except OSError as exc:
        raise ScoreError(f"{path.name}: cannot read fixture") from exc
    name = path.name
    if path.suffix == ".jsonl":
        rows = []
        for index, line in enumerate(text.splitlines(), 1):
            if not line.strip():
                continue
            rows.append(_parse_json_text(line, f"{name}:{index}"))
        payload, file_defaults = rows, {}
    else:
        payload, file_defaults = _cases_from_payload(_parse_json_text(text, name), name)

    run_rel = Decimal(0) if rel_tol is None else _rel_tol(rel_tol, "rel_tol")
    run_abs = Decimal(0) if abs_tol is None else _abs_tol(abs_tol, "abs_tol")
    run_dust = 0 if dust_raw is None else dust_raw
    if rel_tol is None and "rel_tol" in file_defaults:
        run_rel = file_defaults["rel_tol"]
    if abs_tol is None and "abs_tol" in file_defaults:
        run_abs = file_defaults["abs_tol"]
    if dust_raw is None and "dust_raw" in file_defaults:
        run_dust = file_defaults["dust_raw"]

    loaded: list[LoadedCase] = []
    for raw in payload:
        case = validate_case(raw)
        loaded.append(
            LoadedCase(
                record=case,
                rel_tol=case.get("rel_tol", run_rel),
                abs_tol=case.get("abs_tol", run_abs),
                dust_raw=case.get("dust_raw", run_dust),
            )
        )
    return loaded


def score_loaded(cases: list[LoadedCase]) -> ScoreReport:
    seen: set[str] = set()
    scored: list[CaseScore] = []
    by_dex: dict[str, DexTotals] = {}
    total = DexTotals("TOTAL")
    for item in cases:
        case_id = item.record["id"]
        if case_id in seen:
            raise ScoreError(f"duplicate case id {case_id}")
        seen.add(case_id)
        verdict = score_case(
            item.record,
            rel_tol=item.rel_tol,
            abs_tol=item.abs_tol,
            dust_raw=item.dust_raw,
        )
        scored.append(verdict)
        bucket = by_dex.setdefault(verdict.dex, DexTotals(verdict.dex))
        bucket.add(verdict.outcome)
        total.add(verdict.outcome)
    dexes = [by_dex[name] for name in sorted(by_dex)]
    return ScoreReport(cases=scored, dexes=dexes, total=total)


def score_records(
    records: list[dict],
    *,
    rel_tol: Decimal = Decimal(0),
    abs_tol: Decimal = Decimal(0),
    dust_raw: int = 0,
) -> ScoreReport:
    rel_tol = _rel_tol(rel_tol, "rel_tol")
    loaded = [
        LoadedCase(
            record=validate_case(record),
            rel_tol=_rel_tol(record["rel_tol"], "rel_tol") if "rel_tol" in record else rel_tol,
            abs_tol=_abs_tol(record["abs_tol"], "abs_tol") if "abs_tol" in record else _abs_tol(abs_tol, "abs_tol"),
            dust_raw=_dust(record["dust_raw"], "dust_raw") if "dust_raw" in record else dust_raw,
        )
        for record in records
    ]
    report = score_loaded(loaded)
    report.rel_tol = format(rel_tol, "f")
    report.abs_tol = format(abs_tol, "f")
    report.dust_raw = dust_raw
    return report


def _shared_tol(values: list[Decimal], override: Decimal | None) -> str:
    if override is not None:
        return format(override, "f")
    uniq = set(values)
    if not uniq:
        return "0"
    if len(uniq) == 1:
        return format(next(iter(uniq)), "f")
    return "mixed"


def score_paths(
    paths: list[Path],
    *,
    rel_tol: Decimal | None = None,
    abs_tol: Decimal | None = None,
    dust_raw: int | None = None,
) -> ScoreReport:
    if rel_tol is not None:
        rel_tol = _rel_tol(rel_tol, "rel_tol")
    if abs_tol is not None:
        abs_tol = _abs_tol(abs_tol, "abs_tol")
    loaded: list[LoadedCase] = []
    for path in paths:
        loaded.extend(
            load_fixture(path, rel_tol=rel_tol, abs_tol=abs_tol, dust_raw=dust_raw)
        )
    report = score_loaded(loaded)
    report.rel_tol = _shared_tol([item.rel_tol for item in loaded], rel_tol)
    report.abs_tol = _shared_tol([item.abs_tol for item in loaded], abs_tol)
    dust_values = {item.dust_raw for item in loaded}
    if dust_raw is not None:
        report.dust_raw = dust_raw
    elif len(dust_values) == 1:
        report.dust_raw = next(iter(dust_values))
    else:
        report.dust_raw = 0
    return report


def format_table(report: ScoreReport) -> str:
    headers = [
        "dex",
        "scored",
        "match",
        "missed",
        "wrong_amount",
        "wrong_direction",
        "spurious",
        "extra_leg",
        "ambiguous_extra_leg",
        "unscored",
    ]
    rows = []
    for item in report.dexes:
        rows.append(
            [
                item.dex,
                str(item.scored),
                str(item.match),
                str(item.missed),
                str(item.wrong_amount),
                str(item.wrong_direction),
                str(item.spurious),
                str(item.extra_leg),
                str(item.ambiguous_extra_leg),
                str(item.unscored),
            ]
        )
    total = report.total
    rows.append(
        [
            "TOTAL",
            str(total.scored),
            str(total.match),
            str(total.missed),
            str(total.wrong_amount),
            str(total.wrong_direction),
            str(total.spurious),
            str(total.extra_leg),
            str(total.ambiguous_extra_leg),
            str(total.unscored),
        ]
    )
    widths = [len(header) for header in headers]
    for row in rows:
        for index, cell in enumerate(row):
            widths[index] = max(widths[index], len(cell))

    def _line(cells: list[str]) -> str:
        parts = [cells[0].ljust(widths[0])]
        for index in range(1, len(cells)):
            parts.append(cells[index].rjust(widths[index]))
        return "  ".join(parts)

    lines = [_line(headers)]
    lines.extend(_line(row) for row in rows)
    return "\n".join(lines)


def format_json(report: ScoreReport) -> str:
    return json.dumps(report.as_dict(), indent=2, sort_keys=False)


def render(report: ScoreReport, *, table: bool = True, as_json: bool = True) -> str:
    parts = []
    if table:
        parts.append(format_table(report))
    if as_json:
        parts.append(format_json(report))
    if not parts:
        return ""
    return "\n\n".join(parts) + "\n"


def _flag_decimal(value: str | None, field: str) -> Decimal | None:
    if value is None:
        return None
    if field == "--rel-tol":
        return _rel_tol(value, field)
    if field == "--abs-tol":
        return _abs_tol(value, field)
    return _nonneg_decimal(value, field)


def exit_code(report: ScoreReport) -> int:
    if report.total.scored == 0 or report.failing():
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Score parsed swaps against raw balance deltas. Offline."
    )
    parser.add_argument("fixtures", nargs="+", type=Path)
    parser.add_argument("--rel-tol", default=None, help="relative amount tolerance; default 0, max 0.01")
    parser.add_argument("--abs-tol", default=None, help="absolute amount tolerance; default 0, max 0.001")
    parser.add_argument("--dust-raw", type=int, default=None, help="drop legs at or below this raw size")
    parser.add_argument("--json", action="store_true", help="print JSON")
    parser.add_argument("--table", action="store_true", help="print the human-readable table")
    args = parser.parse_args(argv)
    try:
        rel_tol = _flag_decimal(args.rel_tol, "--rel-tol")
        abs_tol = _flag_decimal(args.abs_tol, "--abs-tol")
        if args.dust_raw is not None and args.dust_raw < 0:
            raise ScoreError("--dust-raw must be >= 0")
        report = score_paths(
            args.fixtures,
            rel_tol=rel_tol,
            abs_tol=abs_tol,
            dust_raw=args.dust_raw,
        )
    except ScoreError as exc:
        print(f"swap-score: {exc}", file=sys.stderr)
        return 2
    except (UnicodeDecodeError, RecursionError, ValueError, json.JSONDecodeError, DecimalException) as exc:
        print(f"swap-score: fixture cannot be read ({type(exc).__name__})", file=sys.stderr)
        return 2
    table = True
    as_json = True
    if args.json and not args.table:
        table = False
    if args.table and not args.json:
        as_json = False
    sys.stdout.write(render(report, table=table, as_json=as_json))
    return exit_code(report)


if __name__ == "__main__":
    sys.exit(main())
