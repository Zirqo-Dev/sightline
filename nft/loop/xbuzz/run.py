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
import statistics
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
    same_arm,
)
from .universe import as_utc

# Dec 21 preregistered gate. Bars do not move.
GATE_MIN_ROWS = 7
GATE_MIN_COLLECTIONS = 8
GATE_MEDIAN_ON_TOPIC = 5
GATE_MAX_COLLECTIONS = 30
GATE_END = date(2026, 12, 21)
# The gate always opens on this date. A caller cannot start earlier.
FIRST_B1_FREEZE = date(2026, 11, 30)
# "weekly": a row counts only if that date's B1 freeze listed the collection.
# "ever": a row counts if the collection appears in any B1 freeze. One-line switch.
GATE_MEMBERSHIP = "weekly"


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
    """A post with no timestamp is outside the window. It is not counted."""
    raw = post.get("created_at") if isinstance(post, dict) else None
    if raw is None:
        return False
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


def _require_arm(doc, label):
    if not same_arm(doc):
        raise ValueError(label)


def resolve_members(members, state, prior):
    """Measurement comes from state, the member, or a prior B1 MEASURABLE row.

    A missing prior-day row must not become non_monday. Unnamed stays unnamed.
    An option A prior row is refused, not treated as measurable. A duplicate slug
    is kept once. A bad slug is returned so the run can log it.
    """
    resolved = []
    bad = []
    seen = set()
    for member in members or []:
        if not isinstance(member, dict):
            bad.append(member)
            continue
        slug = member.get("slug")
        if not names.slug_ok(slug if isinstance(slug, str) else ""):
            bad.append(member)
            continue
        if slug in seen:
            continue
        seen.add(slug)
        _require_arm(member, "member stamps")
        named = bool(member.get("safe_name"))
        bucket = state.get(slug) if isinstance(state.get(slug), dict) else {}
        measurement = bucket.get("measurement")
        if measurement not in ("MEASURABLE", "UNKNOWN"):
            measurement = member.get("measurement")
        if measurement not in ("MEASURABLE", "UNKNOWN"):
            previous = prior.get(slug) or {}
            if previous:
                # Option A prior rows are not this arm, even when status says MEASURABLE.
                _require_arm(previous, "prior stamps")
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
    return resolved, bad


def _page_at(payload, index):
    if not isinstance(payload, dict):
        return None
    pages = payload.get("pages")
    if not isinstance(pages, list) or index >= len(pages):
        return None
    page = pages[index]
    return page if isinstance(page, dict) else None


def _status_code(attempt):
    """Absent status is a normal fixture page. A non-numeric status is an error.

    Booleans are not HTTP codes, even though bool is a subclass of int.
    """
    if not isinstance(attempt, dict) or "status" not in attempt:
        return 200
    raw = attempt.get("status")
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw
    if isinstance(raw, str) and raw.strip().isdigit():
        return int(raw.strip())
    return None


def _http_class(code):
    if isinstance(code, int) and not isinstance(code, bool) and 200 <= code <= 299:
        return "ok"
    if code == 429 or (isinstance(code, int) and not isinstance(code, bool) and 500 <= code <= 599):
        return "retry"
    return "error"


def _successful_attempt(page):
    if not isinstance(page, dict):
        return None
    attempts = page.get("attempts") if "attempts" in page else [page]
    for attempt in attempts or []:
        if not isinstance(attempt, dict):
            continue
        if _http_class(_status_code(attempt)) == "ok":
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


def _check_budget(budget):
    if budget is None:
        return DAILY_READ_CAP
    if isinstance(budget, bool) or not isinstance(budget, int) or budget < 0 or budget > DAILY_READ_CAP:
        raise ValueError("budget")
    return budget


def plan_reads(members, run_date, full_slugs=None, budget=None, state=None, prior_rows=None):
    """Tasks that fit in the cap, before a fetch. Each task costs one read at plan time."""
    budget = _check_budget(budget)
    run_day = _run_date(run_date)
    resolved, _bad = resolve_members(members, state or {}, _prior_index(prior_rows))
    tasks = build_tasks(resolved, run_day.weekday() == 0, full_slugs or [])
    kept, capped, left = [], [], budget
    for task in tasks:
        if left <= 0:
            capped.append(task)
            continue
        kept.append(task)
        left -= 1
    return {"tasks": kept, "capped": capped, "monday": run_day.weekday() == 0, "budget": budget}


def _attempts(page):
    """At most one retry. A third attempt is never issued."""
    if isinstance(page, dict) and "attempts" in page:
        return [item for item in (page.get("attempts") or []) if isinstance(item, dict)][:2]
    if isinstance(page, dict):
        return [page]
    return []


def _take(page, left):
    """One read, plus one retry, and only when the first status is 429 or 5xx.

    Any other non-2xx or non-numeric status is an error. Its posts are not used.
    """
    attempts = _attempts(page)
    used = 0
    chosen = None
    kind = "error"
    for attempt in attempts:
        if left - used <= 0:
            break
        if used and kind != "retry":
            break
        used += 1
        chosen = attempt
        kind = _http_class(_status_code(attempt))
        if kind == "ok":
            return used, attempt, "ok"
        if kind == "retry":
            continue
        return used, attempt, "error"
    if kind == "retry" and _status_code(chosen) == 429:
        return used, chosen, "rate_limited"
    return used, chosen, "error"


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
        "error": False,
        "missing": False,
        "capped": False,
        "scored": False,
        "pages_ok": 0,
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


def _pages_held(payloads):
    total = 0
    if not isinstance(payloads, dict):
        return 0
    for payload in payloads.values():
        pages = payload.get("pages") if isinstance(payload, dict) else None
        if isinstance(pages, list):
            total += len(pages)
    return total


def _gate_day(value):
    if isinstance(value, datetime):
        return as_utc(value).date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if "T" in text or text.endswith("Z"):
        return as_utc(text).date()
    return date.fromisoformat(text[:10])


def _universe_weeks(universe):
    """Stamped weekly B1 snapshots. A bare slug list, option A, or 31 names is refused."""
    if isinstance(universe, dict):
        snaps = [universe]
    elif (
        isinstance(universe, (list, tuple))
        and universe
        and isinstance(universe[0], dict)
        and "members" in universe[0]
    ):
        snaps = list(universe)
    else:
        raise ValueError("universe stamps")
    weeks = []
    for snap in snaps:
        if not same_arm(snap):
            raise ValueError("universe stamps")
        members = snap.get("members") or []
        if len(members) > GATE_MAX_COLLECTIONS:
            raise ValueError("universe size")
        if not snap.get("frozen_at"):
            raise ValueError("universe freeze")
        slugs = set()
        for member in members:
            if not isinstance(member, dict) or not same_arm(member):
                raise ValueError("universe stamps")
            slug = member.get("slug")
            if slug:
                slugs.add(slug)
        weeks.append((_gate_day(snap["frozen_at"]), slugs))
    weeks.sort(key=lambda item: item[0])
    return weeks


def _listed_on(slug, day, weeks):
    if GATE_MEMBERSHIP == "ever":
        return any(slug in slugs for _start, slugs in weeks)
    covering = None
    for start, slugs in weeks:
        if start <= day:
            covering = slugs
        else:
            break
    return covering is not None and slug in covering


def counts_for_gate(rows, universe, window_start=None, window_end=GATE_END):
    """Dec 21 gate for universe B.

    A row counts when it is MEASURABLE, stamped B1 / v4 / v2, has a non-null
    on-topic count, and its collection is in the weekly B1 list that covers
    that date. The window always opens on the first B1 freeze and closes on
    Dec 21 inclusive. A null count is dropped, not stored as 0. A real 0
    counts. The same collection and date with two different counts is an
    error. Exact duplicates collapse. USEFUL means at least 8 collections
    have 7 or more rows and a median of at least 5. Other qualifying
    collections do not cancel those eight. Otherwise the verdict is THIN.
    `info_pooled_median` is not read by the gate.
    """
    if window_start is None:
        raise ValueError("gate window")
    requested = _gate_day(window_start)
    if requested < FIRST_B1_FREEZE:
        raise ValueError("gate window")
    if window_end is None or _gate_day(window_end) > GATE_END:
        raise ValueError("gate window")
    start = FIRST_B1_FREEZE
    end = _gate_day(window_end)
    weeks = _universe_weeks(universe)
    chosen = {}
    order = []
    for row in rows or []:
        if not isinstance(row, dict) or row.get("status") != "MEASURABLE" or not same_arm(row):
            continue
        posts = row.get("on_topic_posts")
        if posts is None or not row.get("date"):
            continue
        if isinstance(posts, bool) or not isinstance(posts, (int, float)):
            raise ValueError("count")
        if posts < 0:
            raise ValueError("negative count")
        slug = row.get("slug")
        day = _gate_day(row["date"])
        if day < start or day > end or not _listed_on(slug, day, weeks):
            continue
        key = (slug, day)
        if key in chosen:
            if chosen[key] != posts:
                raise ValueError("duplicate count")
            continue
        chosen[key] = posts
        order.append(key)
    by_slug = {}
    for slug, _day in order:
        by_slug.setdefault(slug, []).append(chosen[(slug, _day)])
    qualifying = sorted(slug for slug, values in by_slug.items() if len(values) >= GATE_MIN_ROWS)
    if len(qualifying) > GATE_MAX_COLLECTIONS:
        raise ValueError("gate universe")
    per_median = {}
    pooled_values = []
    clearing = []
    for slug in qualifying:
        values = by_slug[slug]
        pooled_values.extend(values)
        per_median[slug] = statistics.median(values)
        if per_median[slug] >= GATE_MEDIAN_ON_TOPIC:
            clearing.append(slug)
    useful = len(clearing) >= GATE_MIN_COLLECTIONS
    return {
        "daily_rows": len(chosen),
        "measurable": len(by_slug),
        "on_topic_posts": [chosen[key] for key in order],
        "rows_by_collection": {slug: len(values) for slug, values in by_slug.items()},
        "qualifying": qualifying,
        "qualifying_collections": len(qualifying),
        "clearing": clearing,
        "median_by_collection": per_median,
        "useful": useful,
        "verdict": "USEFUL" if useful else "THIN",
        "info_pooled_median": statistics.median(pooled_values) if pooled_values else None,
    }


def _public_slug(raw):
    if not isinstance(raw, str) or not raw or "@" in raw or "0x" in raw.lower():
        return None
    return raw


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
    budget = _check_budget(budget)
    _require_arm(snapshot, "snapshot stamps")
    for row in prior_rows or []:
        if row:
            _require_arm(row, "prior stamps")
    shared_reads = int(shared_reads or 0)
    run_day = _run_date(run_date)
    start, end = _window(run_day, window_start, window_end)
    monday = run_day.weekday() == 0
    state = deepcopy(state or {})
    prior = _prior_index(prior_rows)
    resolved, bad_members = resolve_members((snapshot or {}).get("members") or [], state, prior)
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
            used, attempt, kind = _take(page, left)
            if used <= 0:
                slot["missing"] = True
                continue
            left -= used
            slot["reads"] += used
            if kind == "rate_limited":
                slot["rate_limited"] = True
                slot["posts"] = []
                slot["scored"] = False
                slot["pages_ok"] = 0
                continue
            if kind != "ok":
                slot["error"] = True
                slot["posts"] = []
                slot["scored"] = False
                slot["pages_ok"] = 0
                continue
            posts = _posts(attempt, start, end)
            slot["posts"].extend(posts)
            slot["scored"] = True
            slot["pages_ok"] += 1
            if task["kind"] == "second":
                slot["second"] = "read"
            else:
                slot["first_ok"] = True
        for slot in slots.values():
            if "second" in slot["cut"] and slot["second"] != "read":
                slot["second"] = "skipped_cap"
            cut = set(slot["cut"])
            if slot["reads"] == 0 and not slot["rate_limited"] and not slot["error"] and cut.intersection(("first", "recheck")):
                slot["capped"] = True

    rows = []
    by_slug = {}
    for item in sorted(resolved, key=lambda row: (row["rank"], row["slug"])):
        slot = slots[item["slug"]]
        if monday and slot["scored"] and not slot["error"] and not slot["rate_limited"]:
            _add_labels(state, item["slug"], slot["posts"])
        counts = _counts(slot["posts"]) if slot["scored"] and not slot["error"] and not slot["rate_limited"] else None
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
            "gate_counts": status == "MEASURABLE" and counted is not None,
        })
        rows.append(row)
        by_slug[item["slug"]] = reads

    for member in bad_members:
        raw = member.get("slug") if isinstance(member, dict) else None
        rows.append(_stamp({
            "date": run_day.isoformat(),
            "window_start": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "window_end": end.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "slug": _public_slug(raw),
            "chain": member.get("chain") if isinstance(member, dict) else None,
            "rank": None,
            "safe_name": None,
            "status": "UNKNOWN",
            "reason": "bad_slug",
            "reads_used": 0,
            "membership": "member",
            "measurement": "UNKNOWN",
            "on_topic_posts": None,
            "posts_labelled": None,
            "authors_independent": None,
            "views_7d": None,
            "second_page": None,
            "author_cap": AUTHOR_POST_CAP,
            "gate_counts": False,
        }))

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
            "gate_counts": False,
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
    pages_prefetched = _pages_held(payloads)
    pages_scored = sum(slots[item["slug"]]["pages_ok"] for item in resolved)
    ledger = _stamp({
        "date": run_day.isoformat(),
        "reads_issued": sum(row["reads_used"] for row in rows),
        "pages_prefetched": pages_prefetched,
        "pages_scored": pages_scored,
        "PREFETCH_OVER_CAP": pages_prefetched > DAILY_READ_CAP,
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
    if slot.get("error"):
        return "ERROR", "http_status", slot["reads"], None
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
