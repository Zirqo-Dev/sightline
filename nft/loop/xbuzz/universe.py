"""Weekly top-30 freeze for universe B.

Frozen at Monday 00:00 UTC, before that Monday's re-check reads. Size is 30.
An incumbent keeps its seat while its rank is 40 or better. No mid-week replacement.
If both OpenSea paths fail, log SNAPSHOT_FAILED and carry the previous list. Do not guess.
"""
from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

import pricing as P

from . import names
from .public import assert_public
from .stamps import (
    DESCRIPTIVE_ONLY,
    FEEDS_CALL,
    FORMER_DAYS,
    ITEM_9,
    KEEP_RANK,
    LEAD_LAG,
    MAX_WASH_SHARE,
    MIN_OWNER_RATIO,
    MIN_SALES_7D,
    MIN_UNIQUE_BUYERS_7D,
    NAMES_VERSION,
    QUERY_VERSION,
    SIZE,
    UNIVERSE_VERSION,
    VERSION,
    same_arm,
)

ENDPOINT = P.PAGE_ENDPOINT
ORDER_BY = "seven_day_volume"
STATS_ENDPOINT = "/api/v2/collections/{slug}/stats"
CHAINS = P.CHAINS


def load_rwa(path=None):
    raw_path = Path(path) if path else Path(__file__).with_name("rwa_exclude.json")
    with raw_path.open(encoding="utf-8") as fh:
        doc = json.load(fh)
    return doc if isinstance(doc, dict) else {}


def as_utc(value):
    if isinstance(value, datetime):
        dt = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return datetime.fromtimestamp(value, timezone.utc)
    text = str(value).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def iso(value):
    return as_utc(value).strftime("%Y-%m-%dT%H:%M:%SZ")


def week_start(now):
    """Monday 00:00 UTC of the week that contains `now`."""
    dt = as_utc(now)
    midnight = dt.replace(hour=0, minute=0, second=0, microsecond=0)
    return midnight - timedelta(days=midnight.weekday())


def should_freeze(now, history):
    """True only at Monday 00:00 UTC, before that Monday's reads, and only once."""
    dt = as_utc(now)
    start = week_start(dt)
    if dt != start:
        return False
    for record in history or []:
        if not isinstance(record, dict) or not record.get("frozen_at"):
            continue
        if as_utc(record["frozen_at"]) >= start:
            return False
    return True


def response_sha256(bodies):
    raw = json.dumps(bodies, sort_keys=True, separators=(",", ":"), default=str).encode()
    return hashlib.sha256(raw).hexdigest()


def _num(value):
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            return None
        return value
    return None


def _seven(stats):
    if not isinstance(stats, dict):
        return {}
    block = stats.get("seven_day")
    if isinstance(block, dict):
        return block
    for interval in stats.get("intervals") or []:
        if isinstance(interval, dict) and interval.get("interval") in ("seven_day", "7d"):
            return interval
    return {}


def normalize(raw):
    """Drop marketplace fields that must not reach a public record."""
    if not isinstance(raw, dict):
        return {"slug": ""}
    slug = raw.get("slug") or raw.get("collection") or ""
    slug = str(slug).strip().lower()
    chain = raw.get("chain")
    if not chain:
        contracts = raw.get("contracts") or []
        if contracts and isinstance(contracts[0], dict):
            chain = contracts[0].get("chain")
    stats = raw.get("stats") if isinstance(raw.get("stats"), dict) else {}
    seven = _seven(stats)
    total = stats.get("total") if isinstance(stats.get("total"), dict) else {}
    official = raw.get("official_name") if isinstance(raw.get("official_name"), str) else raw.get("name")
    return {
        "slug": slug,
        "chain": str(chain or "").strip().lower(),
        "official_name": official if isinstance(official, str) else None,
        "onchain_name": raw.get("onchain_name") if isinstance(raw.get("onchain_name"), str) else None,
        "safelist_status": raw.get("safelist_status") if isinstance(raw.get("safelist_status"), str) else None,
        "is_disabled": bool(raw.get("is_disabled") or raw.get("delisted")),
        "total_supply": _num(raw.get("total_supply") if raw.get("total_supply") is not None else raw.get("supply")),
        "num_owners": _num(raw.get("num_owners") if raw.get("num_owners") is not None else total.get("num_owners")),
        "volume_7d": _num(raw.get("volume_7d") if raw.get("volume_7d") is not None else seven.get("volume")),
        "sales_7d": _num(raw.get("sales_7d") if raw.get("sales_7d") is not None else seven.get("sales")),
        "unique_buyers_7d": _num(
            raw.get("unique_buyers_7d")
            if raw.get("unique_buyers_7d") is not None
            else seven.get("unique_buyers") if seven.get("unique_buyers") is not None else seven.get("num_unique_buyers")
        ),
        "top3_wallet_share": _num(
            raw.get("top3_wallet_share") if raw.get("top3_wallet_share") is not None else raw.get("wash_share")
        ),
        "redeemable": bool(raw.get("redeemable")),
        "category": raw.get("category") if isinstance(raw.get("category"), str) else None,
        "generic": bool(raw.get("generic")),
        "parent_brand": bool(raw.get("parent_brand")),
        "unsafe_title": bool(raw.get("unsafe_title")),
    }


def _rwa(norm, rwa):
    if norm.get("redeemable"):
        return True
    category = (norm.get("category") or "").lower()
    if category in ("redeemable", "rwa"):
        return True
    slug = norm.get("slug") or ""
    official = norm.get("official_name") or ""
    if slug in set(rwa.get("slugs") or []):
        return True
    for part in rwa.get("name_contains") or []:
        token = str(part).strip().lower()
        if token and (token in slug or token in official.lower()):
            return True
    return False


def classify(raw, rwa):
    """Exclusions are decided here and never applied to an older row."""
    norm = normalize(raw)
    slug = norm["slug"]
    if not names.slug_ok(slug):
        return {"unsafe_slug": True}
    reasons = []
    if norm["chain"] not in CHAINS:
        return {
            "unsafe_slug": False,
            "slug": slug,
            "eligible": False,
            "reasons": ["chain_out"],
            "flags": [],
            "public": None,
            "volume_7d": norm["volume_7d"],
            "sales_7d": norm["sales_7d"],
        }
    if slug in names.LOOKALIKE_SLUGS:
        reasons.append("lookalike")
    identity = names.resolve_identity(norm)
    if identity.get("exclude") and identity["exclude"] not in reasons:
        reasons.append(identity["exclude"])
    if _rwa(norm, rwa):
        reasons.append("rwa_exclude")
    if norm["is_disabled"]:
        reasons.append("delisted")
    if norm.get("safelist_status") != "verified":
        reasons.append("unverified")
    if norm["volume_7d"] is None or norm["sales_7d"] is None:
        reasons.append("stats_missing")
    elif norm["sales_7d"] < MIN_SALES_7D:
        reasons.append("low_sales")
    buyers = norm["unique_buyers_7d"]
    if buyers is not None and buyers < MIN_UNIQUE_BUYERS_7D:
        reasons.append("low_unique_buyers")
    owners = norm["num_owners"]
    supply = norm["total_supply"]
    if owners is not None and supply is not None and supply > 0 and (owners / supply) < MIN_OWNER_RATIO:
        reasons.append("owner_ratio")
    flags = []
    share = norm["top3_wallet_share"]
    # A missing buyer count does not pass the check. Wash stays unchecked.
    if share is None or buyers is None:
        flags.append("WASH_UNCHECKED")
    elif share > MAX_WASH_SHARE:
        reasons.append("wash")
    eligible = not reasons
    public = None
    if eligible:
        public = {
            "slug": slug,
            "chain": norm["chain"],
            "safe_name": identity.get("safe_name"),
            "onchain_name": identity.get("onchain_name"),
            "aliases": identity.get("aliases") or [],
            "query": identity.get("query"),
            "needs_coterm": bool(identity.get("needs_coterm")),
            "title_redacted": bool(identity.get("title_redacted")),
            "volume_7d": norm["volume_7d"],
            "sales_7d": norm["sales_7d"],
            "unique_buyers_7d": buyers,
            "buyers_check": "unchecked" if buyers is None else "checked",
            "flags": flags,
            "universe_version": UNIVERSE_VERSION,
            "names_version": NAMES_VERSION,
            "query_version": QUERY_VERSION,
        }
    return {
        "unsafe_slug": False,
        "slug": slug,
        "eligible": eligible,
        "reasons": reasons,
        "flags": flags,
        "public": public,
        "volume_7d": norm["volume_7d"],
        "sales_7d": norm["sales_7d"],
    }


def _sort_key(item):
    volume = item.get("volume_7d")
    sales = item.get("sales_7d")
    # Higher volume, then more sales, then slug A→Z. Missing numbers sort last.
    volume_key = -float(volume) if volume is not None else 0.0
    sales_key = -float(sales) if sales is not None else 0.0
    return (volume_key, sales_key, item.get("slug") or "")


def _prefer(item, current):
    """An eligible row beats an ineligible row for the same slug. Else the rank key."""
    if current is None:
        return True
    if bool(item.get("eligible")) != bool(current.get("eligible")):
        return bool(item.get("eligible"))
    return _sort_key(item) < _sort_key(current)


def _select(eligible, previous_slugs):
    ranked = sorted(eligible, key=_sort_key)
    rank_of = {item["slug"]: index + 1 for index, item in enumerate(ranked)}
    kept = []
    seen = set()
    for slug in previous_slugs:
        if slug in seen:
            continue
        if rank_of.get(slug, KEEP_RANK + 1) <= KEEP_RANK:
            kept.append(slug)
            seen.add(slug)
    kept.sort(key=lambda slug: rank_of[slug])
    overflow = kept[SIZE:]
    kept = kept[:SIZE]
    entrants = []
    for item in ranked:
        if len(kept) + len(entrants) >= SIZE:
            break
        if item["slug"] in seen:
            continue
        entrants.append(item["slug"])
        seen.add(item["slug"])
    chosen = sorted(kept + entrants, key=lambda slug: rank_of[slug])
    return ranked, rank_of, chosen, overflow


def _split_carried(previous):
    """Carry only stamped B1 members. Report every member that was dropped."""
    if not isinstance(previous, dict):
        return [], [], []
    document_ok = same_arm(previous)
    carried = []
    dropped = []
    for row in previous.get("members") or []:
        if not isinstance(row, dict):
            dropped.append(None)
            continue
        slug = row.get("slug")
        public_slug = slug if names.slug_ok(slug if isinstance(slug, str) else "") else None
        if document_ok and same_arm(row):
            carried.append(deepcopy(row))
        else:
            dropped.append(public_slug)
    formers = deepcopy(previous.get("formers") or []) if document_ok else []
    return carried, formers, dropped


def _blank(now, status, source, reason, previous):
    # An option A list is not relabelled as B1. Dropped members are reported.
    carried, formers, dropped = _split_carried(previous)
    return {
        "script_version": VERSION,
        "universe_version": UNIVERSE_VERSION,
        "names_version": NAMES_VERSION,
        "query_version": QUERY_VERSION,
        "item_9": ITEM_9,
        "lead_lag": LEAD_LAG,
        "descriptive_only": DESCRIPTIVE_ONLY,
        "feeds_call": FEEDS_CALL,
        "status": status,
        "source": source,
        "carried": True,
        "frozen_at": iso(now),
        "endpoint": None,
        "params": None,
        "response_sha256": None,
        "key_health": None,
        "pool_disclosure": None,
        "size": SIZE,
        "keep_rank": KEEP_RANK,
        "members": carried,
        "exclusions": [],
        "entered": [],
        "exited": [],
        "formers": formers,
        "rejected_unsafe_slug": 0,
        "dropped_unstamped": dropped,
        "reason": reason,
    }


def _usable(block):
    return isinstance(block, dict) and block.get("ok") is True and bool(block.get("collections"))


_FROZEN_IDENTITY = (
    "safe_name", "onchain_name", "aliases", "query", "needs_coterm",
    "title_redacted", "universe_version", "names_version", "query_version",
)


def _b1_members(previous):
    """Incumbents only when the carried list is already universe B1.

    An empty previous is the first freeze. A non-empty list with any other
    stamps is refused so option A cannot become an incumbent.
    """
    if not previous:
        return []
    rows = [row for row in (previous.get("members") or []) if isinstance(row, dict) and row.get("slug")]
    if not rows:
        return []
    if not same_arm(previous):
        raise ValueError("previous stamps")
    kept = []
    for row in rows:
        if not same_arm(row):
            raise ValueError("member stamps")
        kept.append(row)
    return kept


def build_snapshot(sources, previous, now, rwa=None):
    """Build one freeze from fixture or prefetched payloads. No network.

    The freeze instant is Monday 00:00 UTC, before that Monday's reads.
    `frozen_at` is that actual time.
    """
    if as_utc(now) != week_start(now):
        raise ValueError("freeze-before-Monday")
    sources = sources or {}
    rwa = rwa if rwa is not None else load_rwa()
    primary = sources.get("primary") if isinstance(sources.get("primary"), dict) else {}
    fallback = sources.get("fallback") if isinstance(sources.get("fallback"), dict) else {}
    if _usable(primary):
        chosen = primary
        source_name = "primary"
        disclosure = None
    elif _usable(fallback):
        chosen = fallback
        source_name = "fallback"
        disclosure = "market_cap_bounded"
    else:
        failed = _blank(now, "SNAPSHOT_FAILED", "carried", "both_paths_failed", previous)
        failed["key_health"] = primary.get("key_health") if primary else None
        assert_public(failed)
        return failed

    by_slug = {}
    rejected = 0
    for raw in chosen.get("collections") or []:
        item = classify(raw, rwa)
        if item.get("unsafe_slug"):
            rejected += 1
            continue
        # Two chains can both list a slug. Keep the higher volume, then more sales.
        current = by_slug.get(item["slug"])
        if _prefer(item, current):
            by_slug[item["slug"]] = item

    eligible = [item for item in by_slug.values() if item["eligible"] and item.get("public")]
    freeze_day = as_utc(now).date()
    previous_members = _b1_members(previous)
    previous_slugs = []
    seen_prev = set()
    for member in previous_members:
        slug = member.get("slug")
        if slug in seen_prev:
            continue
        seen_prev.add(slug)
        previous_slugs.append(slug)
    _ranked, rank_of, chosen_slugs, overflow = _select(eligible, previous_slugs)
    chosen_set = set(chosen_slugs)
    public_by_slug = {item["slug"]: item["public"] for item in eligible}
    previous_by_slug = {member["slug"]: member for member in previous_members}
    former_identity = {}
    for old_former in (previous or {}).get("formers") or []:
        if not isinstance(old_former, dict) or not old_former.get("slug") or not old_former.get("former_until"):
            continue
        if old_former["slug"] in previous_by_slug:
            continue
        if freeze_day <= datetime.fromisoformat(old_former["former_until"]).date():
            former_identity[old_former["slug"]] = old_former

    members = []
    for slug in chosen_slugs:
        fresh = dict(public_by_slug[slug])
        old = previous_by_slug.get(slug) or former_identity.get(slug)
        if old:
            changed = old.get("query") != fresh.get("query") or old.get("safe_name") != fresh.get("safe_name")
            for field in _FROZEN_IDENTITY:
                if field in old:
                    fresh[field] = deepcopy(old[field])
            if "aliases" not in old and old.get("safe_name"):
                fresh["aliases"] = [old["safe_name"]]
            if "onchain_name" not in old:
                fresh["onchain_name"] = old.get("safe_name")
            fresh["identity_changed"] = bool(changed)
        else:
            fresh["identity_changed"] = False
        fresh["rank"] = rank_of[slug]
        members.append(fresh)

    exclusions = []
    for slug, item in sorted(by_slug.items()):
        if item["eligible"]:
            continue
        exclusions.append({"slug": slug, "reasons": list(item["reasons"])})

    classified = set(by_slug)
    exits = []
    overflow_set = set(overflow)
    for slug in previous_slugs:
        if slug in chosen_set:
            continue
        if slug in overflow_set:
            reasons = ["size"]
        elif slug in classified and not by_slug[slug]["eligible"]:
            reasons = list(by_slug[slug]["reasons"]) or ["excluded"]
        elif slug in classified:
            reasons = ["rank_beyond_hysteresis"]
        else:
            reasons = ["not_in_ranking"]
        exits.append({"slug": slug, "reasons": reasons})

    former_by_slug = {}
    for old in (previous or {}).get("formers") or []:
        if not isinstance(old, dict) or not old.get("slug") or not old.get("former_until"):
            continue
        if old["slug"] in chosen_set:
            continue
        if freeze_day <= datetime.fromisoformat(old["former_until"]).date():
            former_by_slug[old["slug"]] = deepcopy(old)
    entered = [slug for slug in chosen_slugs if slug not in set(previous_slugs)]
    exited = []
    for item in exits:
        until = (freeze_day + timedelta(days=FORMER_DAYS)).isoformat()
        source = previous_by_slug.get(item["slug"]) or {}
        record = {
            "slug": item["slug"],
            "reasons": item["reasons"],
            "exited_on": freeze_day.isoformat(),
            "former_until": until,
        }
        for field in _FROZEN_IDENTITY:
            if field in source:
                record[field] = deepcopy(source[field])
        exited.append(record)
        former_by_slug[item["slug"]] = deepcopy(record)
    exited.sort(key=lambda item: item["slug"])
    formers = [former_by_slug[slug] for slug in sorted(former_by_slug)]

    bodies = chosen.get("bodies")
    if bodies is None:
        bodies = chosen.get("collections")
    snapshot = {
        "script_version": VERSION,
        "universe_version": UNIVERSE_VERSION,
        "names_version": NAMES_VERSION,
        "query_version": QUERY_VERSION,
        "item_9": ITEM_9,
        "lead_lag": LEAD_LAG,
        "descriptive_only": DESCRIPTIVE_ONLY,
        "feeds_call": FEEDS_CALL,
        "status": "ok",
        "source": source_name,
        "carried": False,
        "frozen_at": iso(now),
        "endpoint": chosen.get("endpoint") or (ENDPOINT if source_name == "primary" else STATS_ENDPOINT),
        "params": chosen.get("params"),
        "response_sha256": response_sha256(bodies),
        "key_health": chosen.get("key_health") or ("ok" if source_name == "primary" else "not_used"),
        "pool_disclosure": disclosure,
        "size": SIZE,
        "keep_rank": KEEP_RANK,
        "members": members,
        "exclusions": exclusions,
        "entered": entered,
        "exited": exited,
        "formers": formers,
        "rejected_unsafe_slug": rejected,
        "reason": None,
    }
    assert_public(snapshot)
    return snapshot


def _week_has_record(now, history):
    start = week_start(now)
    for record in history or []:
        if isinstance(record, dict) and record.get("frozen_at") and as_utc(record["frozen_at"]) >= start:
            return True
    return False


def freeze_week(now, sources, previous, history, rwa=None):
    """One freeze per Monday-started week. A second call does not replace members.

    If Monday 00:00 UTC passed with no freeze, append a MISSED record that carries
    the previous list. The miss is not silent.
    """
    if should_freeze(now, history):
        snapshot = build_snapshot(sources, previous, now, rwa=rwa)
        return {"appended": True, "status": snapshot["status"], "snapshot": snapshot}
    if _week_has_record(now, history):
        return {"appended": False, "status": "NOT_DUE", "snapshot": previous}
    missed = _blank(now, "MISSED", "carried", "freeze_missed", previous)
    assert_public(missed)
    return {"appended": True, "status": "MISSED", "snapshot": missed}


def _has_volume(row):
    if not isinstance(row, dict):
        return False
    if row.get("volume_7d") is not None:
        return True
    return _seven(row.get("stats") if isinstance(row.get("stats"), dict) else {}).get("volume") is not None


def primary_from_client(client, chains=None, limit=100, max_pages=1):
    """Key health, then seven_day_volume pages, then stats where the list row has no volume.

    Uses the caller's OpenSea client. The key stays on the client. This is not wired
    into the snapshot cron. A failed key returns ok false so the caller can fall back.
    """
    import opensea

    chains = tuple(chains or CHAINS)
    health_params = {"chain": chains[0], "order_by": ORDER_BY, "limit": 1}
    try:
        client.request(ENDPOINT, health_params)
    except opensea.AuthError:
        return {"ok": False, "key_health": "failed", "error": "auth", "collections": [], "bodies": []}
    except (opensea.Budget, opensea.OpenSeaError):
        return {"ok": False, "key_health": "failed", "error": "health", "collections": [], "bodies": []}

    bodies = []
    rows = []
    try:
        for chain in chains:
            cursor = None
            for _ in range(max_pages):
                params = {"chain": chain, "order_by": ORDER_BY, "limit": limit, "next": cursor}
                body = client.request(ENDPOINT, params)
                bodies.append(body)
                for row in body.get("collections") or []:
                    if isinstance(row, dict):
                        item = dict(row)
                        item.setdefault("chain", chain)
                        rows.append(item)
                cursor = body.get("next")
                if not cursor:
                    break
        for item in rows:
            if _has_volume(item):
                continue
            slug = item.get("collection") or item.get("slug")
            if not slug:
                continue
            path = "/api/v2/collections/" + quote(str(slug), safe="") + "/stats"
            item["stats"] = client.request(path, {})
    except opensea.AuthError:
        return {"ok": False, "key_health": "failed", "error": "auth", "collections": [], "bodies": []}
    except (opensea.Budget, opensea.OpenSeaError):
        return {"ok": False, "key_health": "ok", "error": "read", "collections": [], "bodies": []}
    return {
        "ok": bool(rows),
        "key_health": "ok",
        "error": None,
        "endpoint": ENDPOINT,
        "params": {"order_by": ORDER_BY, "chains": list(chains), "limit": limit},
        "bodies": bodies,
        "collections": rows,
    }
