"""Deterministic R1/R2 risk score for a parsed mint.

R1 is the authority gate: mint authority and freeze authority.
R2 is the Token-2022 extension gate.

A reject reason sets the verdict to ``reject``. A caution reason sets
``caution`` only when nothing rejects. An unreadable mint is scored by
the caller as ``unknown`` and is never a pass.

Scores are fixed integers. The same view always produces the same
reasons, in the same order.
"""

from __future__ import annotations

from dataclasses import dataclass

from .layout import MintView

HIGH_FEE_BPS = 1000  # 10%. At or above this, the fee is a reject.

R1_POINTS = {
    "mint_authority_active": 50,
    "freeze_authority_active": 50,
}
R2_REJECT_POINTS = {
    "permanent_delegate": 40,
    "transfer_hook": 40,
    "default_account_state_frozen": 40,
    "transfer_fee_authority_active": 30,
    "transfer_fee_high": 30,
}
R2_CAUTION_POINTS = {
    "transfer_fee": 15,
}

R1_REJECT_ORDER = (
    "mint_authority_active",
    "freeze_authority_active",
)
R2_REJECT_ORDER = (
    "permanent_delegate",
    "transfer_hook",
    "default_account_state_frozen",
    "transfer_fee_authority_active",
    "transfer_fee_high",
)
R2_CAUTION_ORDER = ("transfer_fee",)


@dataclass(frozen=True)
class Gate:
    score: int
    verdict: str
    reasons: tuple[str, ...]


@dataclass(frozen=True)
class Score:
    r1: Gate
    r2: Gate
    verdict: str
    reject_reasons: tuple[str, ...]
    caution_reasons: tuple[str, ...]


def score_view(view: MintView) -> Score:
    r1_reasons = []
    if view.mint_authority == "set":
        r1_reasons.append("mint_authority_active")
    if view.freeze_authority == "set":
        r1_reasons.append("freeze_authority_active")
    r1_reasons = tuple(name for name in R1_REJECT_ORDER if name in r1_reasons)
    r1_score = sum(R1_POINTS[name] for name in r1_reasons)
    r1 = Gate(
        score=r1_score,
        verdict="reject" if r1_reasons else "pass",
        reasons=r1_reasons,
    )

    r2_reject = []
    r2_caution = []
    if view.permanent_delegate:
        r2_reject.append("permanent_delegate")
    if view.transfer_hook:
        r2_reject.append("transfer_hook")
    if view.default_account_state == "frozen":
        r2_reject.append("default_account_state_frozen")
    if view.transfer_fee_authority == "set":
        r2_reject.append("transfer_fee_authority_active")
    bps = view.transfer_fee_bps
    if bps is not None and bps >= HIGH_FEE_BPS:
        r2_reject.append("transfer_fee_high")
    elif bps is not None and bps > 0 and view.transfer_fee_authority != "set":
        r2_caution.append("transfer_fee")
    r2_reject_t = tuple(name for name in R2_REJECT_ORDER if name in r2_reject)
    r2_caution_t = tuple(name for name in R2_CAUTION_ORDER if name in r2_caution)
    r2_score = sum(R2_REJECT_POINTS[name] for name in r2_reject_t)
    r2_score += sum(R2_CAUTION_POINTS[name] for name in r2_caution_t)
    if r2_score > 100:
        r2_score = 100
    if r2_reject_t:
        r2_verdict = "reject"
    elif r2_caution_t:
        r2_verdict = "caution"
    else:
        r2_verdict = "pass"
    r2 = Gate(
        score=r2_score,
        verdict=r2_verdict,
        reasons=r2_reject_t + r2_caution_t,
    )

    reject = r1_reasons + r2_reject_t
    caution = r2_caution_t
    if reject:
        verdict = "reject"
    elif caution:
        verdict = "caution"
    else:
        verdict = "pass"
    return Score(
        r1=r1,
        r2=r2,
        verdict=verdict,
        reject_reasons=reject,
        caution_reasons=caution,
    )
