"""Pipeline heartbeat. Free, read-only, no AI and no paid APIs.

Reads GitHub Actions run history (time, conclusion, event) and the last
commit time on a workflow's data branch. Writes a public health document:
workflow names, times, and statuses only. The publish target is health-data.
main, desk-data, races-data, and ua-f1-data are refused.

Status, worst wins. Expected off is one path, lst-count.yml, and only
when its Actions state is disabled_manually. That row is status disabled,
detail expected, and the roll-up skips it. missed_count stays on the row.
Any other manual disable stays red. Its failure streak, stale data
branch, and the 60-day auto-disable clock still apply. A missing state
is not expected off. If no row is enabled, overall is red.
  red   two missed cron slots in a row (or one, when the cadence is a day
        or longer, or the workflow has never run), any consecutive failure,
        a data branch older than twice its interval plus grace, a workflow
        state of disabled_inactivity or disabled_manually outside the
        expected-off set, 10 or fewer days until GitHub's 60-day schedule
        auto-disable, or no enabled row
  amber one missed slot on a cadence under a day, a data branch older than
        its interval plus grace, or 11 to 20 days left before auto-disable
  green otherwise, and at least one enabled row
  disabled  lst-count.yml with Actions state disabled_manually. Expected off.

The auto-disable clock is the last commit on main. Runs do not reset it,
and commits on data branches do not either. The expected interval is the
longest gap between scheduled fires. Grace is max(15 minutes, one quarter
of that interval). Solana forensics is the exception: run-forensics.yml
stays on cron 30 8 * * * and its slot grace is 14 hours, so the 08:30Z
slot is not due until 22:30Z. A success up to 14 hours after 08:30Z still
covers that slot. Forensics is also red when no successful schedule run,
and no successful workflow_dispatch on main, has happened within
FORENSICS_SUCCESS_GAP (38 hours) of the previous one. No successful run
at all is red. A workflow_dispatch that failed, or that ran on any other
branch, does not count. A pull-request success does not end a forensics
failure streak, and neither does a dispatch success off main. Forensics
counts failures and successes only on scheduled runs and on
workflow_dispatch runs whose head branch is main. That 14 hour grace and
that 38 hour gap apply only to forensics. The data-branch age check keeps
max(15, interval/4) for every workflow.

A due slot is filled by a successful schedule run, or by
a successful workflow_dispatch whose head_branch is main. A run that is
still in progress covers that same slot, so a snapshot taken before the
run finishes is not a miss. A failure does not cover a slot, and an
in-progress run does not clear a failure streak.
races.yml is the exception on cadence and on which runs count. The file
cron stays 12,42 * * * *. GitHub usually skips it. The heartbeat dispatches
races about every 3 hours, on the outside window (UTC hour % 3 == 2 and
minute 30-44). health.json scores races on that cadence: minute 30 of
hours 2, 5, 8, 11, 14, 17, 20, and 23. A counted races run is on main,
is attempt 1, and was scheduled, or was a workflow_dispatch whose start
falls in that window. A manual run outside the window does not count, and
a re-run does not. One missed 3-hour cycle is amber. Two are red.
races-data age uses the same 3-hour interval. The snapshot is written
about a minute before that run's commit. A counted run that is still in
progress, and that started within RACES_COMMIT_LAG, stands in for the
commit only when that commit is newer than the interval plus grace plus
the lag (240 minutes). A later start does not refresh an older commit.
An in-progress races run covers a slot only for that same lag. A
cancelled, skipped, or timed-out races run does not cover a slot. When
one of those lands in the current window, the row is at least amber at
publish time, while the slot is still inside grace. last_commit_at stays
the commit time. A failed run is red. Slots earlier than the later of the
workflow's created_at and
the commit that added its file to main are ignored.
ua-f1-data can skip a commit when a run has nothing new, so that branch is
judged from the later of its tip and its last success.

One extra flag is recorded and does not change status or missed_count: an
nft-data snapshot saved as ok whose Ethereum or Base lane screened no
collections, unless that lane stopped for budget or deadline. The prefilter
webhook receiver was retired on 2026-11-21. A missing webhook field, a stale
webhook record, or a leftover failure count is not a flag. Hoodscout's
snapshot commits are not in this repo, so that check is not made here.
"""

from __future__ import annotations

import argparse
import functools
import json
import math
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

DISABLE_AFTER_DAYS = 60
RED_WITHIN_DAYS = 10
AMBER_WITHIN_DAYS = 20
DATA_BRANCHES = ("desk-data", "races-data", "ua-f1-data")
FORBIDDEN_TARGETS = ("main", "master", "desk-data", "races-data", "ua-f1-data")
PUBLISH_BRANCH = "health-data"
FAILURES = {"failure", "timed_out", "startup_failure"}
IGNORED_CONCLUSIONS = {"cancelled", "skipped", "neutral", "stale"}
# A successful workflow_dispatch fills a slot only when head_branch is main.
# Schedule runs fill a slot on any branch. An in-progress run covers the
# same slot. races.yml is stricter and is scored on RACES_SCORE_CRON, not
# on its frozen 12,42 cron. See _counted_start.
_FILLING_EVENTS = frozenset({"schedule", "workflow_dispatch"})
RACES_WORKFLOW = ".github/workflows/races.yml"
# Dispatch hours are those with hour % 3 == 2. Minute 30 is the start of
# the outside window, so a start anywhere in that window falls in the slot.
RACES_SCORE_CRON = "30 2,5,8,11,14,17,20,23 * * *"
# The races-data commit lands about a minute after the health snapshot.
# An in-progress counted run younger than this stands in for that commit,
# and only while the real commit is newer than interval + grace + this lag.
# The same lag caps how long an in-progress races run covers a slot.
RACES_COMMIT_LAG = timedelta(minutes=15)
# A dispatch that already ended this way is not coverage. Published health
# is at least amber while that slot is still inside grace.
_SLOT_ABORTS = frozenset({"cancelled", "skipped", "timed_out"})
FORENSICS_WORKFLOW = ".github/workflows/run-forensics.yml"
# Slot grace only. 08:30Z plus 14 hours is 22:30Z.
# The data-branch age check does not use this number.
FORENSICS_SLOT_GRACE_MINUTES = 14 * 60
# No counted success within this gap of the previous one is a missed day.
# Forensics only. One assignment, so a later change is this line.
FORENSICS_SUCCESS_GAP = timedelta(hours=38)
CONCLUSIONS = FAILURES | IGNORED_CONCLUSIONS | {"success", "action_required", "in_progress"}
SLOT_SKEW = timedelta(minutes=2)
DAY_MINUTES = 24 * 60
DISABLED_STATES = {"disabled_inactivity", "disabled_manually"}
# Drop the path from this set to stop treating that manual disable as expected.
EXPECTED_OFF = frozenset({".github/workflows/lst-count.yml"})
EXPECTED_OFF_STATE = "disabled_manually"
DISABLED_ROW = "disabled"
EXPECTED_DETAIL = "expected"
WAITING_FOR_FIRST = "waiting for first scheduled run"
_NFT_LANES = ("ethereum", "base")
_FLAG_FIELDS = {
    "nft_empty_lane": {"code", "level", "lane", "screened"},
}
_STATES = DISABLED_STATES | {"active", "disabled_fork", "deleted"}

_CRON_LINE = re.compile(
    r"""^[ \t]*(?:-\s*)?cron:\s*(?:'([^']+)'|"([^"]+)"|(\S+))\s*(?:#.*)?$"""
)
_PUSH_LITERAL = re.compile(
    r'(?:git push origin |--refspec )(?:HEAD:(desk-data|races-data|ua-f1-data)\b'
    r'|"HEAD:(desk-data|races-data|ua-f1-data)")'
)
_PUSH_TARGET_VAR = re.compile(
    r'git push origin (?:"HEAD:\$\{target\}"|HEAD:\$\{target\}|HEAD:\$target\b)'
)
_TARGET_ASSIGN = re.compile(
    r"(?m)^[ \t]*target=(desk-data|races-data|ua-f1-data)[ \t]*$"
)
_NAME_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._()/:&+-]{0,80}$")
_FILE_OK = re.compile(r"^\.github/workflows/[A-Za-z0-9._-]+\.ya?ml$")
_ISO_OK = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
_EVENT_OK = re.compile(r"^[a-z][a-z0-9_]{0,40}$")
_CRON_OK = re.compile(r"^[\d*,/-]+(?:\s+[\d*,/-]+){4}$")
_TOP_KEYS = {
    "generated_at",
    "status",
    "disable_after_days",
    "red_within_days",
    "workflows",
    "flags",
}
_WF_KEYS = {
    "name",
    "file",
    "status",
    "last_run_at",
    "last_conclusion",
    "last_event",
    "crons",
    "interval_minutes",
    "grace_minutes",
    "missed_slot",
    "missed_count",
    "consecutive_failures",
    "days_until_disable",
    "disable_red",
    "state",
    "detail",
    "data_branch",
}
_BRANCH_KEYS = {"name", "last_commit_at", "stale"}
_FORBIDDEN_KEYS = {
    "actor",
    "login",
    "email",
    "author",
    "committer",
    "wallet",
    "handle",
    "user",
    "sender",
    "owner",
    "token",
    "message",
    "avatar",
    "commit",
}


def assert_target(branch):
    """health-data is the only branch this job may write."""
    if branch != PUBLISH_BRANCH or branch in FORBIDDEN_TARGETS:
        raise SystemExit("refusing to write %s" % branch)


def parse_time(value):
    if value is None or value == "":
        return None
    text = str(value).strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def iso(value):
    if value is None:
        return None
    return value.astimezone(timezone.utc).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def workflow_name(text, fallback):
    for line in text.splitlines():
        if line.startswith("name:"):
            raw = line.split(":", 1)[1].strip().strip("'\"")
            return raw or fallback
    return fallback


def crons_in(text):
    found = []
    for line in text.splitlines():
        if line.lstrip().startswith("#"):
            continue
        match = _CRON_LINE.match(line)
        if not match:
            continue
        value = (match.group(1) or match.group(2) or match.group(3) or "").strip()
        if value:
            found.append(value)
    return found


def data_branch_of(text):
    found = []
    for match in _PUSH_LITERAL.finditer(text):
        found.append(match.group(1) or match.group(2))
    if _PUSH_TARGET_VAR.search(text):
        found.extend(_TARGET_ASSIGN.findall(text))
    unique = []
    for name in found:
        if name not in unique:
            unique.append(name)
    if not unique:
        return None
    if len(unique) > 1:
        raise ValueError("workflow writes more than one data branch")
    return unique[0]


def load_workflow_files(directory):
    specs = []
    root = str(directory)
    for name in sorted(os.listdir(root)):
        if not name.endswith((".yml", ".yaml")):
            continue
        path = os.path.join(root, name)
        with open(path, encoding="utf-8") as handle:
            text = handle.read()
        rel = ".github/workflows/" + name
        branch = data_branch_of(text)
        specs.append({
            "file": rel,
            "name": workflow_name(text, name),
            "crons": crons_in(text),
            "data_branch": branch,
            # ua-f1 exits 0 without a commit when the tree is unchanged.
            "noop_commit": branch == "ua-f1-data" and "nothing to commit" in text,
        })
    return specs


def _field_values(field, low, high):
    """Expand one cron field into the ints it matches, or None for all."""
    if field == "*":
        return None
    allowed = set()
    for part in field.split(","):
        step = 1
        body = part
        if "/" in part:
            body, step_text = part.split("/", 1)
            step = int(step_text)
        if step < 1:
            continue
        if body in ("", "*"):
            start, end = low, high
        elif "-" in body:
            start_text, end_text = body.split("-", 1)
            start, end = int(start_text), int(end_text)
        else:
            start = end = int(body)
        if start > end:
            continue
        value = start
        while value <= end and value <= high:
            if value >= low:
                allowed.add(value)
            value += step
    return allowed


def _dow_ok(field, cron_dow):
    allowed = _field_values(field, 0, 7)
    if allowed is None:
        return True
    if cron_dow in allowed:
        return True
    return cron_dow == 0 and 7 in allowed


def cron_matches(expression, moment):
    fields = expression.split()
    if len(fields) != 5:
        return False
    minute, hour, dom, month, dow = fields
    minutes = _field_values(minute, 0, 59)
    hours = _field_values(hour, 0, 23)
    months = _field_values(month, 1, 12)
    if minutes is not None and moment.minute not in minutes:
        return False
    if hours is not None and moment.hour not in hours:
        return False
    if months is not None and moment.month not in months:
        return False
    dom_ok = _field_values(dom, 1, 31)
    day_matches = dom_ok is None or moment.day in dom_ok
    cron_dow = (moment.weekday() + 1) % 7
    week_matches = _dow_ok(dow, cron_dow)
    if dom == "*" and dow == "*":
        return True
    if dom == "*":
        return week_matches
    if dow == "*":
        return day_matches
    return day_matches or week_matches


def _fires(crons, start, end):
    cursor = start.replace(second=0, microsecond=0)
    if cursor < start:
        cursor += timedelta(minutes=1)
    found = []
    while cursor < end:
        if any(cron_matches(cron, cursor) for cron in crons):
            found.append(cursor)
        cursor += timedelta(minutes=1)
    return found


def interval_minutes(crons):
    """Longest quiet stretch the schedule itself allows, in minutes."""
    if not crons:
        return None
    return _interval_minutes(tuple(crons))


@functools.lru_cache(maxsize=32)
def _interval_minutes(crons):
    origin = datetime(2026, 1, 1, tzinfo=timezone.utc)
    fires = _fires(crons, origin, origin + timedelta(days=70))
    if len(fires) < 2:
        return None
    gaps = [(b - a).total_seconds() / 60 for a, b in zip(fires, fires[1:])]
    return int(max(gaps))


def grace_minutes(interval, workflow_file=None):
    """Minutes after a slot before that slot counts as missed.

    The usual grace is max(15, one quarter of the interval). Forensics uses
    14 hours so a run GitHub starts hours after 08:30Z still covers the slot.
    Callers that omit workflow_file keep the usual grace. The data-branch
    age check does that for every workflow, including forensics.
    """
    if not interval:
        return None
    if workflow_file == FORENSICS_WORKFLOW:
        return FORENSICS_SLOT_GRACE_MINUTES
    return max(15, int(interval) // 4)


def recent_slots(crons, now, count=2):
    """Newest scheduled minute at or before now, then the one before it."""
    if not crons or count < 1:
        return []
    cursor = now.astimezone(timezone.utc).replace(second=0, microsecond=0)
    if cursor > now:
        cursor -= timedelta(minutes=1)
    limit = cursor - timedelta(days=70)
    found = []
    while cursor >= limit and len(found) < count:
        if any(cron_matches(cron, cursor) for cron in crons):
            found.append(cursor)
        cursor -= timedelta(minutes=1)
    return found


def days_until_disable(last_run, now, window=DISABLE_AFTER_DAYS):
    if last_run is None:
        return None
    remaining = window - (now - last_run).total_seconds() / 86400.0
    if remaining <= 0:
        return 0
    return int(math.ceil(remaining - 1e-9))


def _forensics_counted_run(run):
    """Scheduled runs, and workflow_dispatch runs on main.

    Pull-request runs and dispatches on any other branch are not counted
    when forensics scores a failure streak. A success of either kind does
    not end the streak.
    """
    event = run.get("event")
    if event == "schedule":
        return True
    return event == "workflow_dispatch" and run.get("head_branch") == "main"


def consecutive_failures(runs, counted=None):
    """Newest-first streak of failures.

    An empty conclusion is still in progress. Cancelled, skipped, neutral,
    and stale runs are not failures and do not end the streak. counted,
    when set, drops a run before those rules. Other workflows pass no
    filter. Forensics passes _forensics_counted_run.
    """
    streak = 0
    for run in runs:
        if counted is not None and not counted(run):
            continue
        conclusion = run.get("conclusion")
        if conclusion in (None, ""):
            continue
        if conclusion == "success":
            break
        if conclusion in FAILURES:
            streak += 1
            continue
        if conclusion in IGNORED_CONCLUSIONS:
            continue
        break
    return streak


def in_dispatch_window(moment):
    """True when a UTC start is inside the outside heartbeat window.

    The outside dispatcher starts a workflow_dispatch during minutes 30-44
    of a UTC hour whose remainder modulo 3 is 2: 02:30-02:44, 05:30-05:44,
    08:30-08:44, 11:30-11:44, 14:30-14:44, 17:30-17:44, 20:30-20:44, and
    23:30-23:44. A scheduled run does not use this window. A manual run
    outside it does not dispatch or count.
    """
    stamp = _as_utc(moment)
    if stamp is None:
        return False
    return stamp.hour % 3 == 2 and 30 <= stamp.minute <= 44


def _first_attempt(run):
    """True only for attempt 1. A re-run keeps the original event."""
    attempt = run.get("run_attempt")
    return isinstance(attempt, int) and not isinstance(attempt, bool) and attempt == 1


def _counted_start(run, races=False):
    """Start time if this run is allowed to fill a slot, ignoring conclusion.

    Other workflows: a schedule run, or a workflow_dispatch whose
    head_branch is main. Schedule runs are not filtered by branch.

    races.yml is scored on RACES_SCORE_CRON (every 3 hours), not on the
    frozen 12,42 cron. A races run counts only on main and only on attempt
    1. A scheduled run counts. A workflow_dispatch counts only when its
    start is inside in_dispatch_window. A manual run outside that window
    does not count, and a re-run does not.
    """
    event = run.get("event")
    if event not in _FILLING_EVENTS:
        return None
    if races:
        if run.get("head_branch") != "main" or not _first_attempt(run):
            return None
        at = parse_time(run.get("at"))
        if event == "schedule":
            return at
        if event == "workflow_dispatch" and in_dispatch_window(at):
            return at
        return None
    if event == "workflow_dispatch" and run.get("head_branch") != "main":
        return None
    return parse_time(run.get("at"))


def _filling_run_at(run, races=False):
    """Time of a successful run that fills one cron slot.

    Successes only. The forensics success-gap check uses this. An in-progress
    run covers a slot via _covering_run_at and does not count as a success.
    """
    if run.get("conclusion") != "success":
        return None
    return _counted_start(run, races=races)


def _covering_run_at(run, races=False, now=None):
    """Time of a success, or of a young in-progress run, that covers a slot.

    An empty conclusion is still in progress. It covers the slot a success
    would cover, so a snapshot taken before the run finishes is not a miss.
    A races run that has been in progress longer than RACES_COMMIT_LAG does
    not cover. A failure, a cancel, a skip, and a timeout do not cover.
    """
    conclusion = run.get("conclusion")
    if conclusion == "success":
        return _counted_start(run, races=races)
    if conclusion not in (None, ""):
        return None
    at = _counted_start(run, races=races)
    if at is None:
        return None
    if races and now is not None and (at > now or now - at > RACES_COMMIT_LAG):
        return None
    return at


def _races_commit_hold(runs, now, commit_at, interval, grace):
    """Start of a young in-progress counted races run, or None.

    The health snapshot is taken while that run is still going. The
    races-data commit lands about a minute later. The start stands in for
    the commit only when that commit is newer than interval + grace +
    RACES_COMMIT_LAG, and only for RACES_COMMIT_LAG after the start. A new
    start does not refresh a commit older than that. last_commit_at is
    unchanged.
    """
    if commit_at is None or interval is None or grace is None:
        return None
    if now - commit_at >= timedelta(minutes=interval + grace) + RACES_COMMIT_LAG:
        return None
    held = None
    for run in runs:
        if run.get("conclusion") not in (None, ""):
            continue
        at = _counted_start(run, races=True)
        if at is None or at > now or now - at > RACES_COMMIT_LAG:
            continue
        if held is None or at > held:
            held = at
    return held


def _slot_covered(slot, newer, runs, races=False, now=None):
    """A covering run covers this slot and not the newer one."""
    start = slot - SLOT_SKEW
    end = None if newer is None else newer - SLOT_SKEW
    for run in runs:
        at = _covering_run_at(run, races=races, now=now)
        if at is None or at < start:
            continue
        if end is not None and at >= end:
            continue
        return True
    return False


def _open_slot_aborted(crons, runs, now, grace, races=False):
    """True when the newest slot is inside grace and a counted run there aborted.

    Cancelled, skipped, and timed-out runs are not coverage. health.json is
    published minutes after the races dispatch, while that slot is still
    inside grace, so the abort has to count now. A success or a young
    in-progress run in the same window still covers the slot.
    """
    if not races or not crons or grace is None:
        return False
    slots = recent_slots(crons, now, 1)
    if not slots:
        return False
    slot = slots[0]
    if now > slot + timedelta(minutes=grace):
        return False
    if _slot_covered(slot, None, runs, races=races, now=now):
        return False
    start = slot - SLOT_SKEW
    for run in runs:
        if run.get("conclusion") not in _SLOT_ABORTS:
            continue
        at = _counted_start(run, races=races)
        if at is None or at < start:
            continue
        return True
    return False


def _as_utc(value):
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)
    return parse_time(value)


def _slot_baseline(created_at, main_added_at):
    """Later of workflow created_at and the commit that added the file to main.

    GitHub records created_at when the file first appears, including on a
    pull-request branch. Slots before the file is on main are not expected.
    """
    stamps = []
    for value in (created_at, main_added_at):
        stamp = _as_utc(value)
        if stamp is not None:
            stamps.append(stamp)
    if not stamps:
        return None
    return max(stamps)


def missed_count(crons, runs, now, created_at=None, races=False, workflow_file=None):
    """How many newest due slots have no filling run.

    A filling run is a successful schedule run, or a successful
    workflow_dispatch whose head_branch is main. A run still in progress
    covers the same slot. A races run covers only for RACES_COMMIT_LAG.
    races.yml counts a run on main only when it is
    attempt 1, and only when it was scheduled or its workflow_dispatch
    start is inside the outside window. Pass RACES_SCORE_CRON for races so
    the denominator is the 3-hour dispatch, not the frozen 12,42 cron.

    Slots earlier than created_at are ignored. Callers pass the slot baseline:
    the later of the workflow created_at and the main add-commit. A file that
    merged today must not be blamed for last Monday.
    Forensics passes its file so the slot grace is 14 hours. Other files
    keep max(15, one quarter of the interval).
    """
    if not crons:
        return 0
    interval = interval_minutes(crons)
    grace = grace_minutes(interval, workflow_file)
    if grace is None:
        return 0
    created = _as_utc(created_at)
    slots = recent_slots(crons, now, 6)
    grace_td = timedelta(minutes=grace)
    count = 0
    for index, slot in enumerate(slots):
        if created is not None and slot < created:
            break
        if now <= slot + grace_td:
            continue
        newer = slots[index - 1] if index else None
        if _slot_covered(slot, newer, runs, races=races, now=now):
            break
        count += 1
    return count


def miss_level(count, interval, zero_runs):
    """One short miss is amber. A long miss, a double miss, or no runs is red."""
    if count <= 0:
        return None
    if zero_runs or (interval is not None and interval >= DAY_MINUTES) or count >= 2:
        return "red"
    return "amber"


def _sort_runs(runs):
    def key(run):
        at = parse_time(run.get("at"))
        return at or datetime.min.replace(tzinfo=timezone.utc)

    return sorted(runs, key=key, reverse=True)


def _clean_conclusion(value):
    if value in (None, ""):
        return "in_progress"
    if value in CONCLUSIONS:
        return value
    return None


def _clean_event(value):
    if value is None:
        return None
    text = str(value)
    if _EVENT_OK.match(text):
        return text
    return None


def public_run(row):
    """Keep time, conclusion, event, and head_branch. Drop actors, commits, and urls.

    head_branch is the branch name the run used. Slot filling reads it for
    workflow_dispatch and ignores it for schedule. run_attempt is the attempt
    number. Neither is written to health.json. Actors are dropped.
    """
    if not isinstance(row, dict):
        raise ValueError("run is not an object")
    cleaned = {
        "at": row.get("run_started_at") or row.get("created_at") or row.get("at"),
        "conclusion": row.get("conclusion"),
        "event": row.get("event"),
    }
    branch = row.get("head_branch")
    if isinstance(branch, str):
        cleaned["head_branch"] = branch
    attempt = row.get("run_attempt")
    if isinstance(attempt, int) and not isinstance(attempt, bool) and attempt >= 1:
        cleaned["run_attempt"] = attempt
    return cleaned


def _last_success(runs):
    for run in _sort_runs(runs):
        if run.get("conclusion") == "success":
            return parse_time(run.get("at"))
    return None


def _forensics_success_gap_red(runs, now):
    """True when forensics has no counted success within FORENSICS_SUCCESS_GAP.

    A counted success is a successful schedule run, or a successful
    workflow_dispatch whose head_branch is main. A failed dispatch does not
    count, and a dispatch on any other branch does not count. No counted
    success at all is a miss.
    """
    last = None
    for run in _sort_runs(runs):
        at = _filling_run_at(run, races=False)
        if at is not None:
            last = at
            break
    if last is None:
        return True
    return now - last > FORENSICS_SUCCESS_GAP


def _freshness(commit_at, runs, use_success):
    """ua-f1 may skip the commit. A later success still counts as fresh."""
    if not use_success:
        return commit_at
    success = _last_success(runs)
    stamps = [stamp for stamp in (commit_at, success) if stamp is not None]
    if not stamps:
        return None
    return max(stamps)


def _branch_level(age_minutes, interval, grace):
    """ok, amber past interval+grace, red past twice the interval plus grace."""
    if interval is None:
        return "ok"
    if age_minutes is None:
        return "red"
    grace = grace or 0
    if age_minutes > (2 * interval) + grace:
        return "red"
    if age_minutes > interval + grace:
        return "amber"
    return "ok"


def _clean_state(value):
    if value in _STATES:
        return value
    return None


def _expected_off(state, path):
    """Manual disable counts as expected only for a path in EXPECTED_OFF."""
    return state == EXPECTED_OFF_STATE and path in EXPECTED_OFF


def _status(miss, branch_level, failures, disable_red, days, state, waiting, expected_off=False):
    if expected_off:
        return DISABLED_ROW
    if state in DISABLED_STATES or miss == "red" or branch_level == "red" or failures >= 1 or disable_red:
        return "red"
    warn_disable = days is not None and RED_WITHIN_DAYS < days <= AMBER_WITHIN_DAYS
    if miss == "amber" or branch_level == "amber" or warn_disable or waiting:
        return "amber"
    return "green"


# A lane that stopped for these reasons did not screen. Base is requested even
# then. That is not an empty screen.
_LANE_NOT_RUN = frozenset({"not_run_budget", "deadline"})
_FLAG_MAX_AGE = timedelta(hours=6)


def nft_empty_lanes(status):
    """Lanes on an ok snapshot that screened no collections after they ran.

    A lane that was not requested and spent no calls is not a flag. A lane
    whose stop is not_run_budget or deadline is not a flag. A snapshot that
    was not saved as ok is not a flag either.
    """
    if not isinstance(status, dict) or status.get("status") != "ok":
        return []
    by_chain = status.get("by_chain")
    if not isinstance(by_chain, dict):
        return []
    empty = []
    for lane in _NFT_LANES:
        row = by_chain.get(lane)
        if not isinstance(row, dict):
            continue
        if row.get("stop") in _LANE_NOT_RUN:
            continue
        screened = row.get("screened")
        if isinstance(screened, bool) or not isinstance(screened, int) or screened != 0:
            continue
        calls = row.get("calls")
        requested = row.get("requested") is True
        spent = isinstance(calls, int) and not isinstance(calls, bool) and calls > 0
        if requested or spent:
            empty.append(lane)
    return empty


def _recent_enough(doc, now, key):
    """True when the document has no stamp, or the stamp is within six hours.

    A missing stamp is not treated as old. A stamp older than six hours is
    ignored so a stale file cannot keep a flag up.
    """
    if now is None or not isinstance(doc, dict):
        return True
    stamp = parse_time(doc.get(key))
    if stamp is None:
        return True
    return now - stamp <= _FLAG_MAX_AGE


def health_flags(nft_status, prefilter_run, now=None):
    """Report-only flags. They do not change status, misses, or a lane.

    prefilter_run is accepted so callers can keep passing last-run.json.
    The retired webhook path does not raise a flag: no webhook data, a stale
    record, and a leftover consecutive_failures count are all quiet.
    """
    del prefilter_run
    flags = []
    if _recent_enough(nft_status, now, "ran_at"):
        for lane in nft_empty_lanes(nft_status):
            flags.append({"code": "nft_empty_lane", "level": "red", "lane": lane, "screened": 0})
    return flags


def build_health(workflows, runs_by_file, branch_commits, now, main_commit_at=None, nft_status=None, prefilter_run=None):
    now = now.astimezone(timezone.utc)
    # Repo activity is the tip of main. Data-branch commits do not count.
    days = days_until_disable(parse_time(main_commit_at) if not isinstance(main_commit_at, datetime) else main_commit_at, now)
    disable_red = days is not None and days <= RED_WITHIN_DAYS
    rows = []
    ordered = sorted(workflows, key=lambda item: item["file"])
    for spec in ordered:
        runs = _sort_runs(runs_by_file.get(spec["file"]) or [])
        crons = list(spec.get("crons") or [])
        # The file cron stays on the row. races.yml is scored on the 3-hour
        # dispatch cadence, because GitHub usually skips 12,42.
        races = spec.get("file") == RACES_WORKFLOW
        score_crons = [RACES_SCORE_CRON] if races else crons
        interval = interval_minutes(tuple(score_crons))
        # Slot grace is 14 hours for forensics only. The data-branch age
        # check keeps the usual quarter-interval grace for every workflow,
        # including races on the 3-hour cadence.
        grace = grace_minutes(interval, spec.get("file"))
        branch_grace = grace_minutes(interval)
        latest = runs[0] if runs else None
        last_at = parse_time(latest.get("at")) if latest else None
        branch_name = spec.get("data_branch")
        branch = None
        branch_level = "ok"
        if branch_name:
            commit_at = parse_time((branch_commits or {}).get(branch_name))
            fresh_at = _freshness(commit_at, runs, bool(spec.get("noop_commit")))
            if races:
                held = _races_commit_hold(runs, now, commit_at, interval, branch_grace)
                if held is not None and (fresh_at is None or held > fresh_at):
                    fresh_at = held
            age = None if fresh_at is None else (now - fresh_at).total_seconds() / 60.0
            branch_level = _branch_level(age, interval, branch_grace)
            branch = {
                "name": branch_name,
                "last_commit_at": iso(commit_at),
                "stale": branch_level == "red",
            }
        if spec.get("file") == FORENSICS_WORKFLOW:
            failures = consecutive_failures(runs, _forensics_counted_run)
        else:
            failures = consecutive_failures(runs)
        # created_at can be the pull-request branch. Expect slots only from
        # the later of that time and the commit that added the file to main.
        baseline = _slot_baseline(spec.get("created_at"), spec.get("main_added_at"))
        missed = missed_count(
            score_crons, runs, now, baseline, races=races, workflow_file=spec.get("file"),
        )
        level = miss_level(missed, interval, not runs)
        # A races dispatch that already aborted is amber at publish time.
        # The slot grace has not expired yet, and the next publish is hours away.
        if level is None and _open_slot_aborted(score_crons, runs, now, grace, races=races):
            level = "amber"
        # No run yet, and no slot has come due since the baseline.
        waiting = bool(crons) and not runs and baseline is not None and missed == 0
        # A forensics day is missed when the last counted success is older
        # than FORENSICS_SUCCESS_GAP, even if today's 08:30Z slot is still
        # inside the 14 hour grace. Zero counted successes is the same red.
        if spec.get("file") == FORENSICS_WORKFLOW and _forensics_success_gap_red(runs, now):
            level = "red"
            waiting = False
        state = _clean_state(spec.get("state"))
        name = spec.get("name") or spec["file"]
        if not _NAME_OK.match(name):
            name = os.path.splitext(os.path.basename(spec["file"]))[0]
        expected_off = _expected_off(state, spec["file"])
        if expected_off:
            detail = EXPECTED_DETAIL
        elif waiting:
            detail = WAITING_FOR_FIRST
        else:
            detail = None
        rows.append({
            "name": name,
            "file": spec["file"],
            "status": _status(level, branch_level, failures, disable_red, days, state, waiting, expected_off),
            "last_run_at": iso(last_at),
            "last_conclusion": _clean_conclusion(latest.get("conclusion")) if latest else None,
            "last_event": _clean_event(latest.get("event")) if latest else None,
            "crons": crons,
            "interval_minutes": interval,
            "grace_minutes": grace,
            "missed_slot": missed > 0,
            "missed_count": missed,
            "consecutive_failures": failures,
            "days_until_disable": days,
            "disable_red": disable_red,
            "state": state,
            "detail": detail,
            "data_branch": branch,
        })
    rank = {"green": 0, "amber": 1, "red": 2}
    overall = "green"
    enabled = 0
    for row in rows:
        if row["status"] == DISABLED_ROW:
            continue
        enabled += 1
        if rank[row["status"]] > rank[overall]:
            overall = row["status"]
    # Nothing enabled is not a healthy pipeline. Empty config is the same.
    if enabled == 0:
        overall = "red"
    # Flags are an extra field. They do not change this status.
    flags = health_flags(nft_status, prefilter_run, now=now)
    return {
        "generated_at": iso(now),
        "status": overall,
        "disable_after_days": DISABLE_AFTER_DAYS,
        "red_within_days": RED_WITHIN_DAYS,
        "workflows": rows,
        "flags": flags,
    }


def _reject(reason):
    raise ValueError("health.json " + reason)


def _walk_keys(value, where):
    if isinstance(value, dict):
        for key in value:
            if key.lower() in _FORBIDDEN_KEYS:
                _reject("has a forbidden field at %s" % where)
            _walk_keys(value[key], where + "." + key)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            _walk_keys(item, "%s[%d]" % (where, index))
    elif isinstance(value, str):
        if "@" in value or "addr1" in value or "stake1" in value:
            _reject("has an identity-shaped value at %s" % where)
        if re.search(r"0x[0-9a-fA-F]{40}", value):
            _reject("has an identity-shaped value at %s" % where)


def assert_public(doc):
    """health.json may hold workflow names, times, and statuses only."""
    if not isinstance(doc, dict):
        _reject("is not an object")
    if set(doc) != _TOP_KEYS:
        _reject("has unexpected top-level fields")
    if doc["disable_after_days"] != DISABLE_AFTER_DAYS or doc["red_within_days"] != RED_WITHIN_DAYS:
        _reject("changed the disable window")
    if doc["status"] not in ("green", "amber", "red"):
        _reject("has a bad overall status")
    if not _ISO_OK.match(doc["generated_at"] or ""):
        _reject("has a bad generated_at")
    if not isinstance(doc["workflows"], list):
        _reject("workflows is not a list")
    if not isinstance(doc.get("flags"), list):
        _reject("flags is not a list")
    for flag in doc["flags"]:
        if not isinstance(flag, dict) or flag.get("code") not in _FLAG_FIELDS:
            _reject("has a bad flag")
        if set(flag) != _FLAG_FIELDS[flag["code"]] or flag.get("level") != "red":
            _reject("has a bad flag")
        if flag["code"] != "nft_empty_lane":
            _reject("has a bad flag")
        if flag.get("lane") not in _NFT_LANES or flag.get("screened") != 0:
            _reject("has a bad flag")
    _walk_keys(doc, "$")
    for row in doc["workflows"]:
        if not isinstance(row, dict) or set(row) != _WF_KEYS:
            _reject("workflow row has unexpected fields")
        if not _NAME_OK.match(row["name"]) or not _FILE_OK.match(row["file"]):
            _reject("workflow name or file is not public metadata")
        if row["status"] not in ("green", "amber", "red", DISABLED_ROW):
            _reject("has a bad workflow status")
        for key in ("last_run_at",):
            if row[key] is not None and not _ISO_OK.match(row[key]):
                _reject("has a bad time")
        if row["last_conclusion"] is not None and row["last_conclusion"] not in CONCLUSIONS:
            _reject("has a bad conclusion")
        if row["last_event"] is not None and not _EVENT_OK.match(row["last_event"]):
            _reject("has a bad event")
        if not isinstance(row["crons"], list) or any(not _CRON_OK.match(item) for item in row["crons"]):
            _reject("has a bad cron")
        for key in ("interval_minutes", "grace_minutes"):
            if row[key] is not None and (not isinstance(row[key], int) or isinstance(row[key], bool) or row[key] < 0):
                _reject("has a bad interval")
        if not isinstance(row["missed_slot"], bool) or not isinstance(row["disable_red"], bool):
            _reject("has a bad flag")
        if not isinstance(row["missed_count"], int) or isinstance(row["missed_count"], bool) or row["missed_count"] < 0:
            _reject("has a bad miss count")
        if row["state"] is not None and row["state"] not in _STATES:
            _reject("has a bad workflow state")
        if row["status"] == DISABLED_ROW:
            if row["state"] != EXPECTED_OFF_STATE or row["file"] not in EXPECTED_OFF or row["detail"] != EXPECTED_DETAIL:
                _reject("disabled is only for an expected manual disable")
        elif row["detail"] not in (None, WAITING_FOR_FIRST):
            _reject("has a bad detail")
        if not isinstance(row["consecutive_failures"], int) or isinstance(row["consecutive_failures"], bool):
            _reject("has a bad failure count")
        days = row["days_until_disable"]
        if days is not None and (not isinstance(days, int) or isinstance(days, bool) or days < 0):
            _reject("has a bad disable countdown")
        branch = row["data_branch"]
        if branch is None:
            continue
        if not isinstance(branch, dict) or set(branch) != _BRANCH_KEYS:
            _reject("data branch has unexpected fields")
        if branch["name"] not in DATA_BRANCHES:
            _reject("data branch is not a known data branch")
        if branch["last_commit_at"] is not None and not _ISO_OK.match(branch["last_commit_at"]):
            _reject("has a bad commit time")
        if not isinstance(branch["stale"], bool):
            _reject("has a bad stale flag")
    return doc


def _api_get(url, token):
    request = urllib.request.Request(url, headers={
        "Authorization": "Bearer " + token,
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "sightline-heartbeat",
    })
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        host = url.split("?", 1)[0]
        raise SystemExit("GitHub API HTTP %s for %s" % (exc.code, host))


def _workflow_meta(api, repo, token):
    url = api.rstrip("/") + "/repos/" + repo + "/actions/workflows?per_page=100"
    payload = _api_get(url, token)
    if not isinstance(payload, dict):
        raise SystemExit("GitHub API did not return a workflow list")
    found = {}
    for row in payload.get("workflows") or []:
        path = row.get("path")
        if not path:
            continue
        found[str(path)] = {
            "id": row.get("id"),
            "state": _clean_state(row.get("state")),
            "created_at": row.get("created_at"),
        }
    return found


def _runs_for(api, repo, token, workflow_id):
    url = "%s/repos/%s/actions/workflows/%s/runs?per_page=50" % (
        api.rstrip("/"), repo, workflow_id,
    )
    payload = _api_get(url, token)
    if not isinstance(payload, dict):
        return []
    return [public_run(row) for row in payload.get("workflow_runs") or []]


def _commit_stamp(row):
    """Committer time only. Author name, email, and message stay out."""
    if not isinstance(row, dict):
        return None
    commit = row.get("commit") or {}
    stamp = (commit.get("committer") or {}).get("date")
    return iso(parse_time(stamp))


def _commit_time(api, repo, token, branch):
    quoted = urllib.parse.quote(branch)
    url = "%s/repos/%s/commits?sha=%s&per_page=1" % (api.rstrip("/"), repo, quoted)
    payload = _api_get(url, token)
    if not isinstance(payload, list) or not payload:
        return None
    return _commit_stamp(payload[0])


def _main_added_at(api, repo, token, path):
    """When this file first landed on main.

    The oldest commit on main that touches the path. A workflow opened on a
    pull-request branch is not expected to fill slots before that commit.
    """
    quoted = urllib.parse.quote(path)
    oldest = None
    seen = None
    page = 1
    while page <= 20:
        url = "%s/repos/%s/commits?sha=main&path=%s&per_page=100&page=%d" % (
            api.rstrip("/"), repo, quoted, page,
        )
        payload = _api_get(url, token)
        if not isinstance(payload, list) or not payload:
            break
        last = payload[-1]
        sha = last.get("sha") if isinstance(last, dict) else None
        if sha and sha == seen:
            break
        seen = sha
        oldest = last
        if len(payload) < 100:
            break
        page += 1
    return _commit_stamp(oldest)


def collect(workflows, repo, token, api):
    meta = _workflow_meta(api, repo, token)
    runs = {}
    for spec in workflows:
        info = meta.get(spec["file"]) or {}
        spec["state"] = info.get("state")
        spec["created_at"] = info.get("created_at")
        spec["main_added_at"] = _main_added_at(api, repo, token, spec["file"])
        ident = info.get("id")
        runs[spec["file"]] = _runs_for(api, repo, token, ident) if ident else []
    commits = {}
    for name in DATA_BRANCHES:
        if any(spec.get("data_branch") == name for spec in workflows):
            commits[name] = _commit_time(api, repo, token, name)
    # Last commit on main only. Data-branch bot commits are not activity.
    # Hoodscout commits are not in this repository, so they are not read here.
    extras = {
        "nft_status": _json_at(api, repo, token, "nft-data", "nft-pilot/status.json"),
        "prefilter_run": _json_at(api, repo, token, "desk-data", "solada-prefilter/last-run.json"),
    }
    return runs, commits, _commit_time(api, repo, token, "main"), extras


def _json_at(api, repo, token, branch, path):
    """One JSON object from a data branch, or None. The body is not logged."""
    quoted = urllib.parse.quote(path)
    ref = urllib.parse.quote(branch)
    url = "%s/repos/%s/contents/%s?ref=%s" % (api.rstrip("/"), repo, quoted, ref)
    request = urllib.request.Request(url, headers={
        "Authorization": "Bearer " + token,
        "Accept": "application/vnd.github.raw",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "sightline-heartbeat",
    })
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            text = response.read().decode("utf-8")
    except Exception:
        return None
    try:
        doc = json.loads(text)
    except ValueError:
        return None
    return doc if isinstance(doc, dict) else None


def write_health(workflows_dir, dest, now=None, repo=None, token=None, api=None):
    workflows = load_workflow_files(workflows_dir)
    if not token or not repo:
        raise SystemExit("GITHUB_TOKEN and GITHUB_REPOSITORY are required")
    runs, commits, main_at, extras = collect(workflows, repo, token, api or "https://api.github.com")
    doc = build_health(
        workflows, runs, commits, now or datetime.now(timezone.utc), main_commit_at=main_at,
        nft_status=extras.get("nft_status"), prefilter_run=extras.get("prefilter_run"),
    )
    assert_public(doc)
    text = json.dumps(doc, indent=2) + "\n"
    parent = os.path.dirname(dest)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(dest, "w", encoding="utf-8") as handle:
        handle.write(text)
    return doc


def main(argv):
    parser = argparse.ArgumentParser(description="Write or check pipeline health.json")
    parser.add_argument("--workflows-dir")
    parser.add_argument("--out")
    parser.add_argument("--check", help="fail if this health.json is not public metadata")
    parser.add_argument("--publish-branch", help="must be health-data; any other name is refused")
    parser.add_argument("--now", help="UTC timestamp for tests, ISO-8601")
    args = parser.parse_args(argv)
    if args.publish_branch:
        assert_target(args.publish_branch)
    if args.check:
        with open(args.check, encoding="utf-8") as handle:
            doc = json.load(handle)
        try:
            assert_public(doc)
        except ValueError as exc:
            raise SystemExit(str(exc))
        return 0
    if not args.workflows_dir or not args.out:
        parser.error("--workflows-dir and --out are required unless --check is set")
    now = parse_time(args.now) if args.now else None
    if args.now and now is None:
        raise SystemExit("bad --now")
    write_health(
        args.workflows_dir,
        args.out,
        now=now,
        repo=os.environ.get("GITHUB_REPOSITORY"),
        token=os.environ.get("GITHUB_TOKEN"),
        api=os.environ.get("GITHUB_API_URL") or "https://api.github.com",
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
