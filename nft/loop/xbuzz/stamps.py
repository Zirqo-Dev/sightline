"""Frozen stamps for the NH-05 option B arm. Outputs carry these; comments do not."""
from __future__ import annotations

from pathlib import Path

VERSION = Path(__file__).with_name("VERSION").read_text(encoding="utf-8").strip()

UNIVERSE_VERSION = "B1"
NAMES_VERSION = "v4"
QUERY_VERSION = "v2"

# Option A stays on names v1 / query v1 outside this module. Do not backfill.
DAILY_READ_CAP = 40
SHARED_LEDGER_SKIP_ABOVE = 700
MIN_X_PACE_SECONDS = 3

SIZE = 30
KEEP_RANK = 40
FORMER_DAYS = 14

MIN_SALES_7D = 25
MIN_UNIQUE_BUYERS_7D = 10
MIN_OWNER_RATIO = 0.05
MAX_WASH_SHARE = 0.50

PAGE_FULL = 20
AUTHOR_POST_CAP = 5
LABEL_POOL_MAX = 40
ON_TOPIC_MIN = 0.70
WILSON_MIN = 0.50
WILSON_Z = 1.959963984540054

ITEM_9 = "NOT_ARMED"
LEAD_LAG = "not_part_of_nh05"
SCORE_NOTE = "not for inference"

# Descriptive log only. This arm does not open or feed a call.
FEEDS_CALL = False
DESCRIPTIVE_ONLY = True


def same_arm(doc):
    """True only for the frozen B arm. Option A stamps are not this arm."""
    return (
        isinstance(doc, dict)
        and doc.get("universe_version") == UNIVERSE_VERSION
        and doc.get("names_version") == NAMES_VERSION
        and doc.get("query_version") == QUERY_VERSION
    )
