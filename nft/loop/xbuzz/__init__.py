"""NH-05 option B: a versioned, fixture-first X buzz log for the top 30.

Descriptive only. This arm does not open a call and does not feed a paper call,
KING, SPD-5, or v6.5. Option A names v1 / query v1 are not modified here.
The daily routine stays outside this module. No schedule is defined here.

Public outputs are counts, slugs, and safe collection names. Post ids, author ids,
handles, and wallet fields are refused.
"""
from __future__ import annotations

from .stamps import (
    DAILY_READ_CAP,
    NAMES_VERSION,
    QUERY_VERSION,
    UNIVERSE_VERSION,
    VERSION,
)

__version__ = VERSION

__all__ = [
    "DAILY_READ_CAP",
    "NAMES_VERSION",
    "QUERY_VERSION",
    "UNIVERSE_VERSION",
    "VERSION",
    "__version__",
]
