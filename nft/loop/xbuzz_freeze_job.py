"""Weekly B1 freeze. This file is the only place that calls OpenSea.

The xbuzz package stays network-free. A real runner cannot start at exactly
Monday 00:00:00Z, so a start within GRACE_SECONDS stamps that nominal instant
and writes the real start on the receipt. A later start appends MISSED and
does not fetch. The repository variable XBUZZ_B_FREEZE_ENABLED must be the
string true; any other value writes nothing and does not fetch.

Public records go under nft-pilot/xbuzz-b/ on the nft-data branch. The key
is read from the environment and is never logged or written.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
import time
from datetime import datetime, timezone

import opensea
from xbuzz import stamps
from xbuzz.cli import _append, _load, _load_jsonl, _write
from xbuzz.public import FORBIDDEN_KEYS, PublicError, assert_public, locate_refusal
from xbuzz import universe

_DROP = object()

# 20 minutes. A start after this on Monday is MISSED, with no fetch.
GRACE_SECONDS = 1200

REL_DIR = os.path.join("nft-pilot", "xbuzz-b")


def classify_start(wall_now):
    """Nominal Monday 00:00:00Z, seconds late, and FREEZE, LATE, or NOT_MONDAY."""
    dt = universe.as_utc(wall_now)
    nominal = universe.week_start(dt)
    exact = (dt - nominal).total_seconds()
    lateness_s = int(exact) if float(exact).is_integer() else exact
    if dt.weekday() != 0:
        decision = "NOT_MONDAY"
    elif 0 <= exact <= GRACE_SECONDS:
        decision = "FREEZE"
    else:
        decision = "LATE"
    return {"nominal": nominal, "lateness_s": lateness_s, "decision": decision}


def _call_count(client):
    raw = getattr(client, "calls", 0)
    if isinstance(raw, bool):
        return 0
    if isinstance(raw, int):
        return raw
    if isinstance(raw, (list, tuple)):
        return len(raw)
    return 0


def fetch_primary(api_key, client=None, chains=None):
    """One primary_from_client pass. The client's own retries are the only retries.

    A missing key raises before any call. Auth, budget, and read errors come
    back as ok false; they are not retried here.
    """
    if client is None:
        if not api_key:
            raise RuntimeError("missing credential")
        client = opensea.OpenSea(api_key)
    got = universe.primary_from_client(client, chains=chains)
    if not isinstance(got, dict):
        got = {"ok": False, "key_health": "failed", "error": "read", "collections": [], "bodies": []}
    else:
        got = dict(got)
    got["calls"] = _call_count(client)
    return got


def _layout(root):
    base = os.path.join(root, REL_DIR)
    return {
        "base": base,
        "history": os.path.join(base, "history.jsonl"),
        "universe": os.path.join(base, "universe.json"),
        "receipts": os.path.join(base, "freeze-receipts.jsonl"),
    }


def _exclusion_counts(snapshot):
    counts = {}
    for item in (snapshot or {}).get("exclusions") or []:
        if not isinstance(item, dict):
            continue
        for reason in item.get("reasons") or []:
            if isinstance(reason, str):
                counts[reason] = counts.get(reason, 0) + 1
    return counts


def _scrub_node(node, key):
    """Drop forbidden keys and refused free text. Return (node, redacted_count)."""
    if isinstance(node, dict):
        out = {}
        redacted = 0
        for child, value in node.items():
            if child in FORBIDDEN_KEYS:
                redacted += 1
                continue
            cleaned, count = _scrub_node(value, child)
            redacted += count
            if cleaned is _DROP:
                redacted += 1
                continue
            out[child] = cleaned
        return out, redacted
    if isinstance(node, list):
        out = []
        redacted = 0
        for value in node:
            cleaned, count = _scrub_node(value, key)
            redacted += count
            if cleaned is _DROP:
                redacted += 1
                continue
            out.append(cleaned)
        return out, redacted
    if isinstance(node, str) and locate_refusal(node, key):
        return _DROP, 0
    return node, 0


def _kind_bucket(kind):
    if kind == "forbidden_key":
        return "key"
    if kind in ("hex40", "hex64", "handle"):
        return kind
    return "other"


def _drop_note(row):
    """Kind, verified flag, and 7-day volume for one dropped row. No free text."""
    if not isinstance(row, dict):
        return {"kind": "other", "verified": False, "volume": None}
    kind = "other"
    for ident in (row.get("slug"), row.get("collection")):
        if isinstance(ident, str):
            found = locate_refusal(ident, "slug")
            if found:
                kind = _kind_bucket(found[0])
                break
    volume = universe.normalize(row).get("volume_7d")
    return {
        "kind": kind,
        "verified": row.get("safelist_status") == "verified",
        "volume": volume,
    }


def scrub_primary(primary):
    """Drop rows whose slug is not public. Drop other refused free text, keep counts.

    The returned dict is what gets stored. Bodies used only for the response
    digest are left unchanged. Drop notes are counts and kinds, not the text.
    """
    if not isinstance(primary, dict):
        return primary, 0, 0, []
    kept = []
    dropped = 0
    redacted = 0
    notes = []
    for row in primary.get("collections") or []:
        if not isinstance(row, dict):
            dropped += 1
            notes.append({"kind": "other", "verified": False, "volume": None})
            continue
        refused = False
        for ident in (row.get("slug"), row.get("collection")):
            if isinstance(ident, str) and locate_refusal(ident, "slug"):
                refused = True
                break
        if refused:
            dropped += 1
            notes.append(_drop_note(row))
            continue
        cleaned, count = _scrub_node(row, None)
        redacted += count
        kept.append(cleaned)
    out = dict(primary)
    out["collections"] = kept
    return out, dropped, redacted, notes


def drop_stats(notes, snapshot):
    """Counts by kind, and how many verified drops outrank the 30th member."""
    kinds = {"hex40": 0, "hex64": 0, "handle": 0, "key": 0, "other": 0}
    for item in notes or []:
        bucket = item.get("kind")
        if bucket not in kinds:
            bucket = "other"
        kinds[bucket] += 1
    members = [item for item in (snapshot or {}).get("members") or [] if isinstance(item, dict)]
    threshold = None
    for member in members:
        if member.get("rank") != 30:
            continue
        volume = member.get("volume_7d")
        if isinstance(volume, bool) or not isinstance(volume, (int, float)):
            continue
        threshold = volume
    top = 0
    for item in notes or []:
        if not item.get("verified"):
            continue
        volume = item.get("volume")
        if isinstance(volume, bool) or not isinstance(volume, (int, float)):
            continue
        if len(members) < 30 or (threshold is not None and volume >= threshold):
            top += 1
    return kinds, top


def sanitise_field(field):
    """Letters, digits, underscore, and dot. Capped. Refused text becomes unknown."""
    raw = field if isinstance(field, str) else ""
    cleaned = "".join(ch for ch in raw if ch.isascii() and (ch.isalnum() or ch in "_."))
    cleaned = cleaned[:80]
    if not cleaned or locate_refusal(cleaned, "field"):
        return "unknown"
    return cleaned


def _load_previous(path):
    if not os.path.exists(path):
        return {"members": [], "formers": []}
    doc = _load(path)
    if isinstance(doc, dict):
        return doc
    return {"members": [], "formers": []}


def run_freeze(
    data_dir,
    wall_now,
    api_key,
    enabled,
    dry_run=False,
    simulate_nominal=None,
    client=None,
    code_sha=None,
):
    """Freeze one Monday, or record that this run did not.

    dry_run reads `data_dir` and writes only under a temporary directory.
    simulate_nominal replaces the clock only when dry_run is set.
    """
    started = time.monotonic()
    if not enabled:
        return {"decision": "DISABLED", "wrote": False, "calls": 0, "minutes": 0.0}
    if simulate_nominal is not None and not dry_run:
        raise ValueError("simulate")
    clock = simulate_nominal if simulate_nominal is not None else wall_now
    classified = classify_start(clock)
    nominal_iso = universe.iso(classified["nominal"])

    def done(**extra):
        out = {
            "decision": classified["decision"],
            "nominal": nominal_iso,
            "lateness_s": classified["lateness_s"],
            "wrote": False,
            "calls": 0,
            "members": 0,
            "exclusion_reasons": {},
            "minutes": (time.monotonic() - started) / 60.0,
            "dry_run": bool(dry_run),
        }
        out.update(extra)
        out["minutes"] = (time.monotonic() - started) / 60.0
        return out

    if classified["decision"] == "NOT_MONDAY":
        return done()

    paths = _layout(data_dir)
    history = _load_jsonl(paths["history"]) if os.path.exists(paths["history"]) else []
    previous = _load_previous(paths["universe"])
    if universe._week_has_record(classified["nominal"], history):
        return done(decision="NOT_DUE", status="NOT_DUE")

    calls = 0
    fetched_at = None
    dropped_rows = 0
    redacted_fields = 0
    drop_notes = []

    def fail_closed(reason_class, reason_kind=None, reason_field=None, stage=None, http_status=None):
        # Record the week. Week 1 carries nothing. A later week carries the previous list.
        frozen_fail = universe.freeze_week(nominal_iso, {}, previous, history)
        fail_snapshot = frozen_fail.get("snapshot") if frozen_fail.get("appended") else None
        safe_field = sanitise_field(reason_field)
        if not isinstance(fail_snapshot, dict):
            return done(
                decision="FREEZE",
                status="SNAPSHOT_FAILED",
                calls=calls,
                reason_class=reason_class,
                reason_kind=reason_kind or "unknown",
                reason_field=safe_field,
                stage=stage,
                http_status=http_status if isinstance(http_status, int) else None,
                wrote=False,
                dropped_rows=dropped_rows,
                redacted_fields=redacted_fields,
            )
        return _persist(
            done,
            data_dir,
            dry_run,
            fail_snapshot,
            nominal_iso,
            clock,
            fetched_at,
            classified,
            calls,
            code_sha,
            dropped_rows,
            redacted_fields,
            drop_notes,
            reason_class=reason_class,
            reason_kind=reason_kind or "unknown",
            reason_field=safe_field,
            stage=stage,
            http_status=http_status if isinstance(http_status, int) else None,
        )

    try:
        if classified["decision"] == "FREEZE":
            primary = fetch_primary(api_key, client=client)
            calls = int(primary.pop("calls", 0) or 0)
            fetched_at = datetime.now(timezone.utc)
            primary, dropped_rows, redacted_fields, drop_notes = scrub_primary(primary)
            frozen = universe.freeze_week(nominal_iso, {"primary": primary}, previous, history)
        else:
            frozen = universe.freeze_week(universe.iso(clock), {}, previous, history)
    except PublicError as exc:
        return fail_closed(
            "PRIVACY_REFUSAL",
            reason_kind=getattr(exc, "kind", None) or "unknown",
            reason_field=getattr(exc, "field", None) or "unknown",
            stage="snapshot",
        )
    except json.JSONDecodeError:
        if client is not None:
            calls = _call_count(client)
        return fail_closed("JSON_DECODE", stage="fetch")

    snapshot = frozen.get("snapshot")
    if not frozen.get("appended") or not isinstance(snapshot, dict):
        return done(
            decision=frozen.get("status") or "NOT_DUE",
            status=frozen.get("status"),
            calls=calls,
            dropped_rows=dropped_rows,
            redacted_fields=redacted_fields,
            drop_notes=drop_notes,
        )

    return _persist(
        done,
        data_dir,
        dry_run,
        snapshot,
        nominal_iso,
        clock,
        fetched_at,
        classified,
        calls,
        code_sha,
        dropped_rows,
        redacted_fields,
        drop_notes,
    )


def _persist(
    done,
    data_dir,
    dry_run,
    snapshot,
    nominal_iso,
    clock,
    fetched_at,
    classified,
    calls,
    code_sha,
    dropped_rows,
    redacted_fields,
    drop_notes,
    reason_class=None,
    reason_kind=None,
    reason_field=None,
    stage=None,
    http_status=None,
):
    temp = None
    write_root = data_dir
    if dry_run:
        temp = tempfile.mkdtemp(prefix="xbuzz-b-dry-")
        write_root = temp
    try:
        dest = _layout(write_root)
        os.makedirs(dest["base"], exist_ok=True)
        _append(dest["history"], snapshot)
        _write(dest["universe"], snapshot)
        by_kind, in_top30 = drop_stats(drop_notes, snapshot)
        # "handle" is a refused key name, so the kind is stored as a value.
        public_kinds = [
            {"kind": name, "count": by_kind[name]}
            for name in ("hex40", "hex64", "handle", "key", "other")
        ]
        receipt = {
            "nominal": nominal_iso,
            "job_started_at": universe.iso(clock),
            "fetch_finished_at": universe.iso(fetched_at) if fetched_at is not None else None,
            "lateness_s": classified["lateness_s"],
            "decision": classified["decision"],
            "status": snapshot.get("status"),
            "source": snapshot.get("source"),
            "members": len(snapshot.get("members") or []),
            "calls": calls,
            "code_sha": code_sha,
            "script_version": stamps.VERSION,
            "dropped_rows": dropped_rows,
            "redacted_fields": redacted_fields,
            "dropped_by_kind": public_kinds,
            "dropped_in_top30": in_top30,
        }
        if reason_class:
            receipt["reason_class"] = reason_class
            receipt["reason_kind"] = reason_kind
            receipt["reason_field"] = sanitise_field(reason_field)
            receipt["stage"] = stage
            if isinstance(http_status, int) and not isinstance(http_status, bool):
                receipt["http_status"] = http_status
        _append(dest["receipts"], receipt)
        return done(
            status=snapshot.get("status"),
            source=snapshot.get("source"),
            members=len(snapshot.get("members") or []),
            calls=calls,
            exclusion_reasons=_exclusion_counts(snapshot),
            dropped_rows=dropped_rows,
            redacted_fields=redacted_fields,
            dropped_by_kind=by_kind,
            dropped_in_top30=in_top30,
            wrote=not dry_run,
            reason_class=reason_class,
            reason_kind=reason_kind,
            reason_field=receipt.get("reason_field"),
            stage=stage,
            http_status=receipt.get("http_status"),
        )
    finally:
        if temp is not None:
            shutil.rmtree(temp, ignore_errors=True)


def diagnosis_line(result):
    """One privacy-safe line. It never includes the refused value."""
    kind = result.get("reason_class")
    if kind == "PRIVACY_REFUSAL":
        return "xbuzz-freeze: PRIVACY_REFUSAL kind=%s field=%s" % (
            result.get("reason_kind") or "unknown",
            result.get("reason_field") or "unknown",
        )
    if kind == "JSON_DECODE":
        line = "xbuzz-freeze: JSON_DECODE stage=%s" % (result.get("stage") or "unknown")
        status = result.get("http_status")
        if isinstance(status, int) and not isinstance(status, bool):
            line += " http_status=%s" % status
        return line
    if kind:
        return "xbuzz-freeze: %s" % kind
    return None


def format_summary(result):
    """Counts only. No slugs, no key, no response body."""
    lines = ["decision=%s" % result.get("decision")]
    if result.get("status"):
        lines.append("status=%s" % result["status"])
    if result.get("reason_class"):
        lines.append("reason_class=%s" % result["reason_class"])
    if result.get("reason_kind"):
        lines.append("reason_kind=%s" % result["reason_kind"])
    if result.get("reason_field"):
        lines.append("reason_field=%s" % result["reason_field"])
    if result.get("decision") not in ("DISABLED", "NOT_MONDAY"):
        lines.append("members=%s" % int(result.get("members") or 0))
        lines.append("calls=%s" % int(result.get("calls") or 0))
        lines.append("dropped_rows=%s" % int(result.get("dropped_rows") or 0))
        lines.append("redacted_fields=%s" % int(result.get("redacted_fields") or 0))
        if "dropped_by_kind" in result:
            by_kind = result.get("dropped_by_kind") or {}
            for name in ("hex40", "hex64", "handle", "key", "other"):
                lines.append("dropped_%s=%s" % (name, int(by_kind.get(name) or 0)))
        if "dropped_in_top30" in result:
            lines.append("dropped_in_top30=%s" % int(result.get("dropped_in_top30") or 0))
        reasons = result.get("exclusion_reasons") or {}
        for reason in sorted(reasons):
            lines.append("exclusion_%s=%s" % (reason, reasons[reason]))
        lines.append("minutes=%.3f" % float(result.get("minutes") or 0.0))
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(prog="xbuzz-freeze")
    parser.add_argument("--data-dir", required=True)
    parser.add_argument("--code-sha", default=None)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--simulate-nominal", default=None)
    args = parser.parse_args(argv)
    enabled = os.environ.get("XBUZZ_B_FREEZE_ENABLED") == "true"
    api_key = os.environ.get("OPENSEA_API_KEY")
    try:
        result = run_freeze(
            args.data_dir,
            datetime.now(timezone.utc),
            api_key,
            enabled,
            dry_run=args.dry_run,
            simulate_nominal=args.simulate_nominal,
            code_sha=args.code_sha,
        )
        text = format_summary(result)
        line = diagnosis_line(result)
        if line:
            assert_public(line)
        assert_public(text)
    except PublicError as exc:
        print(
            "xbuzz-freeze: PRIVACY_REFUSAL kind=%s field=%s"
            % (getattr(exc, "kind", None) or "unknown", getattr(exc, "field", None) or "unknown"),
            file=sys.stderr,
        )
        return 2
    except json.JSONDecodeError:
        print("xbuzz-freeze: JSON_DECODE stage=unknown http_status=unknown", file=sys.stderr)
        return 2
    except ValueError:
        print("xbuzz-freeze: ValueError", file=sys.stderr)
        return 2
    except Exception as exc:
        print("xbuzz-freeze: %s" % type(exc).__name__, file=sys.stderr)
        return 1
    recorded_live = bool(result.get("reason_class") and result.get("wrote") and not result.get("dry_run"))
    if line:
        print(line, file=sys.stderr)
    if recorded_live and line:
        print("::warning::%s" % line)
    sys.stdout.write(text)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as fh:
            if line:
                fh.write(line + "\n")
            fh.write(text)
    if result.get("reason_class") and not recorded_live:
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
