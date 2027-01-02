"""Manual offline research tools. Not wired into collectors, desks, or signals."""

from .bundled_launch import caution_launch
from .pit_eval import evaluate_signals
from .rug_auditor import audit_candidate
from .wash_roundtrip import score_transactions

__all__ = [
    "audit_candidate",
    "caution_launch",
    "evaluate_signals",
    "score_transactions",
]
