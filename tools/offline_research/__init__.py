"""Manual offline research tools. Not wired into collectors, desks, or signals."""

from .bundled_launch import caution_launch
from .liquidity_cost import evaluate_candidates as evaluate_liquidity
from .pit_eval import evaluate_signals
from .rug_auditor import audit_candidate
from .wash_roundtrip import score_transactions, subtract_flagged_volume
from .whale_confirm import evaluate_candidates as evaluate_whale

__all__ = [
    "audit_candidate",
    "caution_launch",
    "evaluate_liquidity",
    "evaluate_signals",
    "evaluate_whale",
    "score_transactions",
    "subtract_flagged_volume",
]
