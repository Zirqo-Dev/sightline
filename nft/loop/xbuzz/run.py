"""Daily NH-05 option B read rules.

A MEASURABLE collection gets 1 read a day, plus 1 second page when the first page is full.
A named UNKNOWN collection gets 1 read on Mondays only.
An unnamed collection gets 0 reads.
daily = M + F. Monday = N_named + F.

The default input is a pre-fetched public-read payload. This module does not call X.
On the cap, remaining rows are CAPPED with reads_used 0. A 429 is RATE_LIMITED after
one retry, then the run continues while budget remains. A missing prior-day row is not
non_monday: an unnamed collection is name_missing.
"""
from __future__ import annotations

import math
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone

from . import names
from .public import assert_public
from .stamps import (
    AUTHOR_POST_CAP,
    DAILY_READ_CAP,
    DESCRIPTIVE_ONLY,
    FEEDS_CALL,
    ITEM_9,
    LABEL_POOL_MAX,
    LEAD_LAG,
    MIN_X_PACE_SECONDS,
    NAMES_VERSION,
    ON_TOPIC_MIN,
    PAGE_FULL,
    QUERY_VERSION,
    SCORE_NOTE,
    SHARED_LEDGER_SKIP_ABOVE,
    UNIVERSE_VERSION,
    VERSION,
    WILSON_MIN,
    WILSON_Z,
)
from .universe import as_utc


def wilson_lower(successes, total, z=WILSON_Z):
    """95% Wilson lower bound. Zero labels is 0, not a pass."""
    if total <= 0:
        return 0.0
    phat = successes / total
    z2 = z * z
    denom = 1.0 + z2 / total
    center = phat + z2 / (2.0 * total)
    margin = z * math.sqrt((phat * (1.0 - phat) + z2 / (4.0 * total)) / total)
    return (center - margin) / denom


def meets_measurable_bar(successes, total):
    """70% on-topic and a 95% Wilson lower bound of at least 50%, from up to 40 labels."""
    if total <= 0:
        return False
    return (successes / total) >= ON_TOPIC_MIN and wilson_lower(successes, total) >= WILSON_MIN


def post_on_topic(post):
    """A term the query requires is never evidence. Unlabelled posts are not on-topic.

    The old one-off counted every fetched post as on-topic. That default is refused,
    including when the only mark is query_term_only.
    """
    if not isinstance(post, dict):
        return False
    if post.get("evidence") == "query_term_only":
        return False
    if "on_topic" not in post:
        return False
    return bool(post["on_topic"])


def independent_authors(posts):
    """Unique authors with at most AUTHOR_POST_CAP posts in this pull. Counts only."""
    counts = {}
    for post in posts:
        if not isinstance(post, dict):
            continue
        key = post.get("author_key")
        if not isinstance(key, str) or not key:
            continue
        counts[key] = counts.get(key, 0) + 1
    return sum(1 for count in counts.values() if count <= AUTHOR_POST_CAP)


def pace_x_read(action, sleep, clock, last_at=None, min_seconds=MIN_X_PACE_SECONDS):
    """Wait at least 3 seconds between live X reads. The prefetched path does not call this."""
    now = float(clock())
    if last_at is not None:
        gap = float(min_seconds) - (now - float(last_at))
        if gap > 0:
            sleep(gap)
    result = action()
    return result, float(clock())


def _run_date(value):
    if isinstance(value, datetime):
        return as_utc(value).date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if "T" in text or text.endswith("Z"):
        return as_utc(text).date()
    return date.fromisoformat(text[:10])


def _window(run_day, start, end):
    if start is None or end is None:
        end_dt = datetime(run_day.year, run_day.month, run_day.day, tzinfo=timezone.utc)
        start_dt = end_dt - timedelta(days=1)
        return start_dt, end_dt
    return as_utc(start), as_utc(end)


def _in_window(post, start, end):
    raw = post.get("created_at")
    if raw is None:
        return True
    try:
        stamp = as_utc(raw)
    except (TypeError, ValueError):
        return False
    return start <= stamp < end


def _prior_index(rows):
    found = {}
    for row in rows or []:
        if isinstance(row, dict) and row.get("slug"):
            found[row["slug"]] = row
    return found


def resolve_members(members, state, prior):
    """Measurement comes from state, the member, or a prior MEASURABLE row.

    A missing prior-day row must not become non_monday. Unnamed stays unnamed.
    """
    resolved = []
    for member in members or []:
        if not isinstance(member, dict):
            continue
        slug = member.get("slug")
        if not names.slug_ok(slug if isinstance(slug, str) else ""):
            continue
        named = bool(member.get("safe_name"))
        bucket = state.get(slug) if isinstance(state.get(slug), dict) else {}
        measurement = bucket.get("measurement")
        if measurement not in ("MEASURABLE", "UNKNOWN"):
            measurement = member.get("measurement")
        if measurement not in ("MEASURABLE", "UNKNOWN"):
            previous = prior.get(slug) or {}
            # Only an explicit prior MEASURABLE seeds the flag. Absence does not.
            measurement = "MEASURABLE" if previous.get("status") == "MEASURABLE" else "UNKNOWN"
        if not named:
            measurement = "UNNAMED"
        rank = member.get("rank")
        resolved.append({
            "slug": slug,
            "rank": rank if isinstance(rank, int) and not isinstance(rank, bool) else 10 ** 9,
            "chain": member.get("chain"),
            "safe_name": member.get("safe_name"),
            "query": member.get("query"),
            "named": named,
            "measurement": measurement,
        })
    return resolved


def _page_at(payload, index):
    if not isinstance(payload, dict):
        return None
    pages = payload.get("pages")
    if not isinstance(pages, list) or index >= len(pages):
        return None
    page = pages[index]
    return page if isinstance(page, dict) else None


def _successful_attempt(page):
    if not isinstance(page, dict):
        return None
    attempts = page.get("attempts") if "attempts" in page else [page]
    for attempt in attempts or []:
        if not isinstance(attempt, dict):
            continue
        status = attempt.get("status", 200)
        try:
            status = int(status)
        except (TypeError, ValueError):
            status = 200
        if status != 429:
            return attempt
    return None


def first_page_full(payload):
    attempt = _successful_attempt(_page_at(payload, 0))
    if attempt is None:
        return False
    if "full" in attempt:
        return bool(attempt["full"])
    posts = attempt.get("posts") if isinstance(attempt.get("posts"), list) else []
    return len(posts) >= PAGE_FULL


def build_tasks(resolved, monday, full_slugs):
    """Skip order: MEASURABLE first pages, Monday re-checks by rank, then second pages."""
    tasks = []
    measurable = [item for item in resolved if item["measurement"] == "MEASURABLE"]
    measurable.sort(key=lambda item: (item["rank"], item["slug"]))
    for item in measurable:
        tasks.append({"slug": item["slug"], "kind": "first", "priority": 0, "rank": item["rank"]})
    if monday:
        unknowns = [
            item for item in resolved
            if item["measurement"] == "UNKNOWN" and item["named"]
        ]
        unknowns.sort(key=lambda item: (item["rank"], item["slug"]))
        for item in unknowns:
            tasks.append({"slug": item["slug"], "kind": "recheck", "priority": 1, "rank": item["rank"]})
    full = set(full_slugs or [])
    for item in measurable:
        if item["slug"] in full:
            tasks.append({"slug": item["slug"], "kind": "second", "priority": 2, "rank": item["rank"]})
    tasks.sort(key=lambda task: (task["priority"], task["rank"], task["slug"]))
    return tasks


def plan_reads(members, run_date, full_slugs=None, budget=None, state=None, prior_rows=None):
    """Tasks that fit in the cap, before a fetch. Each task costs one read at plan time."""
    if budget is None:
        budget = DAILY_READ_CAP
    run_day = _run_date(run_date)
    resolved = resolve_members(members, state or {}, _prior_index(prior_rows))
    tasks = build_tasks(resolved, run_day.weekday() == 0, full_slugs or [])
    kept, capped, left = [], [], budget
    for task in tasks:
        if left <= 0:
            capped.append(task)
            continue
        kept.append(task)
        left -= 1
    return {"tasks": kept, "capped": capped, "monday": run_day.weekday() == 0, "budget": budget}


def _take(page, left):
    """One read, plus one retry when the first attempt is 429 and budget remains."""
    if isinstance(page, dict) and "attempts" in page:
        attempts = [item for item in (page.get("attempts") or []) if isinstance(item, dict)][:2]
    elif isinstance(page, dict):
        attempts = [page]
    else:
        attempts = []
    used = 0
    chosen = None
    limited = False
    for attempt in attempts:
        if left - used <= 0:
            break
        used += 1
        chosen = attempt
        status = attempt.get("status", 200)
        try:
            status = int(status)
        except (TypeError, ValueError):
            status = 200
        if status == 429:
            limited = True
            continue
        return used, attempt, False
    return used, chosen, limited


def _posts(attempt, start, end):
    found = []
    for post in (attempt or {}).get("posts") or []:
        if isinstance(post, dict) and _in_window(post, start, end):
            found.append(post)
    return found


def _views(payload):
    if not isinstance(payload, dict):
        return None
    value = payload.get("views_7d")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if value != value or value in (float("inf"), float("-inf")):
        return None
    return value


def _fresh():
    return {
        "reads": 0,
        "posts": [],
        "cut": [],
        "rate_limited": False,
        "missing": False,
        "capped": False,
        "first_ok": False,
        "second": None,
    }


def _bucket(state, slug):
    bucket = state.get(slug)
    if not isinstance(bucket, dict):
        bucket = {}
        state[slug] = bucket
    if bucket.get("measurement") not in ("MEASURABLE", "UNKNOWN"):
        bucket["measurement"] = "UNKNOWN"
    bucket["label_on_topic"] = int(bucket.get("label_on_topic") or 0)
    bucket["label_n"] = int(bucket.get("label_n") or 0)
    return bucket


def _add_labels(state, slug, posts):
    bucket = _bucket(state, slug)
    for post in posts:
        if bucket["label_n"] >= LABEL_POOL_MAX:
            break
        bucket["label_n"] += 1
        if post_on_topic(post):
            bucket["label_on_topic"] += 1
    if bucket["measurement"] != "MEASURABLE" and meets_measurable_bar(bucket["label_on_topic"], bucket["label_n"]):
        bucket["measurement"] = "MEASURABLE"
    return bucket


def _stamp(row):
    row["script_version"] = VERSION
    row["universe_version"] = UNIVERSE_VERSION
    row["names_version"] = NAMES_VERSION
    row["query_version"] = QUERY_VERSION
    row["descriptive_only"] = DESCRIPTIVE_ONLY
    row["feeds_call"] = FEEDS_CALL
    row["item_9"] = ITEM_9
    row["lead_lag"] = LEAD_LAG
    row["score_note"] = SCORE_NOTE
    row["views_note"] = SCORE_NOTE
    return row


def _counts(posts):
    return {
        "on_topic_posts": sum(1 for post in posts if post_on_topic(post)),
        "posts_labelled": len(posts),
        "authors_independent": independent_authors(posts),
    }


def execute_run(
    snapshot,
    payloads,
    run_date,
    budget=None,
    shared_reads=0,
    prior_rows=None,
    state=None,
    window_start=None,
    window_end=None,
    live=False,
):
    """Score one UTC day from prefetched pages. `live=True` is refused: no X credential."""
    if live:
        raise RuntimeError("live X reads are not enabled")
    if budget is None:
        budget = DAILY_READ_CAP
    if budget < 0:
        raise ValueError("budget")
    shared_reads = int(shared_reads or 0)
    run_day = _run_date(run_date)
    start, end = _window(run_day, window_start, window_end)
    monday = run_day.weekday() == 0
    state = deepcopy(state or {})
    prior = _prior_index(prior_rows)
    resolved = resolve_members((snapshot or {}).get("members") or [], state, prior)
    payloads = payloads or {}
    for item in resolved:
        bucket = _bucket(state, item["slug"])
        if item["measurement"] == "MEASURABLE":
            bucket["measurement"] = "MEASURABLE"
        elif item["measurement"] == "UNNAMED":
            bucket["measurement"] = "UNKNOWN"
    full = {
        item["slug"]
        for item in resolved
        if item["measurement"] == "MEASURABLE" and first_page_full(payloads.get(item["slug"]))
    }
    tasks = build_tasks(resolved, monday, full)
    slots = {item["slug"]: _fresh() for item in resolved}
    shared_skip = shared_reads > SHARED_LEDGER_SKIP_ABOVE
    left = budget
    if not shared_skip:
        for task in tasks:
            slot = slots[task["slug"]]
            if left <= 0:
                slot["cut"].append(task["kind"])
                continue
            if task["kind"] == "second" and not slot["first_ok"]:
                continue
            page = _page_at(payloads.get(task["slug"]), 1 if task["kind"] == "second" else 0)
            if page is None:
                slot["missing"] = True
                continue
            used, attempt, limited = _take(page, left)
            if used <= 0:
                slot["missing"] = True
                continue
            left -= used
            slot["reads"] += used
            if limited:
                slot["rate_limited"] = True
                continue
            posts = _posts(attempt, start, end)
            slot["posts"].extend(posts)
            if task["kind"] == "second":
                slot["second"] = "read"
            else:
                slot["first_ok"] = True
        for slot in slots.values():
            if "second" in slot["cut"] and slot["second"] != "read":
                slot["second"] = "skipped_cap"
            cut = set(slot["cut"])
            if slot["reads"] == 0 and not slot["rate_limited"] and cut.intersection(("first", "recheck")):
                slot["capped"] = True

    rows = []
    by_slug = {}
    for item in sorted(resolved, key=lambda row: (row["rank"], row["slug"])):
        slot = slots[item["slug"]]
        if monday and not slot["rate_limited"] and slot["posts"]:
            _add_labels(state, item["slug"], slot["posts"])
        counts = _counts(slot["posts"]) if slot["posts"] and not slot["rate_limited"] else None
        slot["posts"] = []
        bucket = _bucket(state, item["slug"])
        measurement = "MEASURABLE" if bucket.get("measurement") == "MEASURABLE" and item["named"] else "UNKNOWN"
        status, reason, reads, counted = _outcome(item, slot, monday, shared_skip, measurement, counts)
        views = _views(payloads.get(item["slug"])) if counted is not None else None
        if item["measurement"] == "MEASURABLE" and slot["second"] == "read":
            second_page = "read"
        elif slot["second"] == "skipped_cap":
            second_page = "skipped_cap"
        elif item["measurement"] == "MEASURABLE" and reads > 0 and not slot["rate_limited"]:
            second_page = "not_full"
        else:
            second_page = None
        row = _stamp({
            "date": run_day.isoformat(),
            "window_start": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "window_end": end.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "slug": item["slug"],
            "chain": item["chain"],
            "rank": None if item["rank"] >= 10 ** 9 else item["rank"],
            "safe_name": item["safe_name"],
            "status": status,
            "reason": reason,
            "reads_used": reads,
            "membership": "member",
            "measurement": measurement if item["named"] else "UNKNOWN",
            "on_topic_posts": None if counted is None else counted["on_topic_posts"],
            "posts_labelled": None if counted is None else counted["posts_labelled"],
            "authors_independent": None if counted is None else counted["authors_independent"],
            "views_7d": views,
            "second_page": second_page,
            "author_cap": AUTHOR_POST_CAP,
        })
        rows.append(row)
        by_slug[item["slug"]] = reads

    member_slugs = {item["slug"] for item in resolved}
    for former in sorted((snapshot or {}).get("formers") or [], key=lambda item: item.get("slug") or ""):
        if not isinstance(former, dict) or not names.slug_ok(former.get("slug") or ""):
            continue
        if former["slug"] in member_slugs:
            continue
        until = former.get("former_until")
        if not isinstance(until, str):
            continue
        if run_day > date.fromisoformat(until):
            continue
        rows.append(_stamp({
            "date": run_day.isoformat(),
            "window_start": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "window_end": end.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "slug": former["slug"],
            "chain": former.get("chain"),
            "rank": None,
            "safe_name": former.get("safe_name"),
            "status": "FORMER",
            "reason": "former_window",
            "reads_used": 0,
            "membership": "former",
            "measurement": "UNKNOWN",
            "on_topic_posts": None,
            "posts_labelled": None,
            "authors_independent": None,
            "views_7d": None,
            "second_page": None,
            "author_cap": AUTHOR_POST_CAP,
            "former_until": until,
        }))

    public_state = {}
    for slug, bucket in state.items():
        if not names.slug_ok(slug):
            continue
        public_state[slug] = {
            "measurement": bucket.get("measurement") if bucket.get("measurement") in ("MEASURABLE", "UNKNOWN") else "UNKNOWN",
            "label_on_topic": int(bucket.get("label_on_topic") or 0),
            "label_n": int(bucket.get("label_n") or 0),
        }
    ledger = _stamp({
        "date": run_day.isoformat(),
        "reads_issued": sum(row["reads_used"] for row in rows),
        "cap": budget,
        "shared_reads_today": shared_reads,
        "shared_skip_above": SHARED_LEDGER_SKIP_ABOVE,
        "skipped_shared_budget": shared_skip,
        "pace_seconds": MIN_X_PACE_SECONDS,
        "live_x": False,
        "by_slug": by_slug,
        "snapshot_status": (snapshot or {}).get("status"),
    })
    result = {"rows": rows, "ledger": ledger, "state": public_state}
    assert_public(result)
    return result


def _would_read(item, monday):
    if item["measurement"] == "MEASURABLE":
        return True
    return bool(monday and item["named"] and item["measurement"] == "UNKNOWN")


def _outcome(item, slot, monday, shared_skip, measurement, counts):
    if shared_skip and _would_read(item, monday):
        return "SKIPPED", "shared_ledger_above_700", 0, None
    if slot["rate_limited"]:
        return "RATE_LIMITED", "rate_limited", slot["reads"], None
    if slot["capped"]:
        return "CAPPED", "cap", 0, None
    if slot["reads"] > 0:
        if measurement == "MEASURABLE":
            return "MEASURABLE", None, slot["reads"], counts
        return "UNKNOWN", "monday_recheck", slot["reads"], counts
    if not item["named"]:
        return "UNKNOWN", "name_missing", 0, None
    if slot["missing"]:
        return "UNKNOWN", "payload_missing", 0, None
    if not monday and item["measurement"] != "MEASURABLE":
        return "UNKNOWN", "non_monday", 0, None
    return "UNKNOWN", "payload_missing", 0, None
