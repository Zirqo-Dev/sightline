"""Same-slot re-dispatch for one failed Solana desk scan.

The desk scan already runs every 30 minutes. This module does not add a slot
and it does not change that cadence. A follow-up may write the same slot only
inside that slot's window, which is [slot start, slot start + 30 min). The
scan itself does not start at or after slot start + 20 min. A commit or a
push at or after slot start + 29 min is aborted and not pushed.

Accepted workflow events are schedule, workflow_dispatch, and
repository_dispatch. startup_failure is an accepted conclusion in the
workflow: zero jobs means no partial desk data. cancelled is not accepted,
because that run may still be going or was stopped on purpose.

A v2 log that does not commit is v2_dropped. That slot is not recovered.
The cap of 2 recovered slots in a UTC day is counting-only in the coverage
audit. This module does not enforce it.

The privacy guard is the same script the scan job runs. A failed guard does
not commit. Each slot id is attempted at most once. After the scan starts,
a moved desk-data tip is not rebased; the follow-up aborts without pushing.

Nothing here is a research rule, a qualifying rule, or a flag value.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

SLOT_SECONDS = 1800
SCAN_START_LIMIT_S = 20 * 60
COMMIT_DEADLINE_S = 29 * 60
SLOT_DENOMINATOR = 48
# schedule is the GitHub cron. Real slots are workflow_dispatch from the
# external cron, and repository_dispatch is the other scan trigger.
ACCEPTED_EVENTS = frozenset({"schedule", "workflow_dispatch", "repository_dispatch"})
# cancelled is excluded: the run may still be in progress, or it was stopped
# on purpose. startup_failure is included: zero jobs wrote no partial data.
ACCEPTED_CONCLUSIONS = frozenset({"failure", "timed_out", "startup_failure"})
_PRE_SCAN_BACKOFF_S = (2, 4, 8)
EXPECTED_SLOT_IDS = tuple(
    f"{hour:02d}{minute:02d}" for hour in range(24) for minute in (0, 30)
)
ANNOTATION = "solana-desk/slot_redispatch.json"
_RUN_ID = re.compile(r"^(\d{8})T(\d{4})$")
# Key names only. A hit blocks a write and is not printed.
_LOCKED = re.compile(r'"(?:onset|d_bps)"\s*:')
_SLOT_FILES = ("solana-desk/state.json", "solana-desk/scan_timing.jsonl")

if len(EXPECTED_SLOT_IDS) != SLOT_DENOMINATOR:
    raise RuntimeError("a UTC day has 48 desk slots")


def slot_start(day: str, hhmm: str):
    """Epoch of YYYYMMDD + HHMM, or None when that pair is not a real slot."""
    if not isinstance(day, str) or not isinstance(hhmm, str):
        return None
    if hhmm not in EXPECTED_SLOT_IDS or len(day) != 8 or not day.isdigit():
        return None
    try:
        when = datetime(
            int(day[0:4]), int(day[4:6]), int(day[6:8]),
            int(hhmm[0:2]), int(hhmm[2:4]),
            tzinfo=timezone.utc,
        )
    except ValueError:
        return None
    if when.strftime("%Y%m%d") != day:
        return None
    return int(when.timestamp())


def slot_from_epoch(epoch: int):
    """(YYYYMMDD, HHMM, slot start) for the 30-minute slot that contains epoch."""
    start = int(epoch) // SLOT_SECONDS * SLOT_SECONDS
    when = datetime.fromtimestamp(start, timezone.utc)
    return when.strftime("%Y%m%d"), when.strftime("%H%M"), start


def slot_label(day: str, hhmm: str) -> str:
    return f"{day[0:4]}-{day[4:6]}-{day[6:8]}T{hhmm[0:2]}:{hhmm[2:4]}Z"


def attempt_message(day: str, hhmm: str) -> str:
    """Not a scan commit. commit_counts ignores this subject."""
    return f"slot redispatch attempt {slot_label(day, hhmm)}"


def scan_message(day: str, hhmm: str) -> str:
    return f"desk scan {slot_label(day, hhmm)}"


def v2_message(day: str, hhmm: str) -> str:
    return f"desk scan v2 log {slot_label(day, hhmm)}"


def run_id_of(day: str, hhmm: str) -> str:
    return f"{day}T{hhmm}"


def parse_started(text: str):
    """Workflow run start, as an epoch. None when the text is not a time."""
    if not isinstance(text, str) or not text.strip():
        return None
    raw = text.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        when = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return int(when.timestamp())


def in_window(day: str, hhmm: str, now: float) -> bool:
    """True on [slot start, slot start + 30 min)."""
    start = slot_start(day, hhmm)
    if start is None:
        return False
    return start <= float(now) < start + SLOT_SECONDS


def past_scan_start(start: int, now: float) -> bool:
    """True at and after slot start + 20 min. The scan must not start then."""
    return float(now) >= start + SCAN_START_LIMIT_S


def past_commit_deadline(start: int, now: float) -> bool:
    """True at and after slot start + 29 min. Do not commit or push."""
    return float(now) >= start + COMMIT_DEADLINE_S


def conclusion_allowed(name: str) -> bool:
    """startup_failure is allowed. cancelled is not."""
    return name in ACCEPTED_CONCLUSIONS


def decide(*, day, hhmm, now, present, attempted, event_name) -> str:
    """What a follow-up may do. `run` is the only action that writes."""
    if event_name not in ACCEPTED_EVENTS:
        return "skip-event"
    start = slot_start(day, hhmm)
    if start is None:
        return "skip-bad-slot"
    if not in_window(day, hhmm, now):
        return "skip-window"
    if present:
        return "skip-present"
    if past_scan_start(start, now):
        return "skip-late"
    if attempted:
        return "skip-once"
    return "run"


def warn(action: str, detail: str = "") -> None:
    """GitHub warning. No tokens and no remote URLs."""
    extra = f" {detail}" if detail else ""
    print(f"::warning::redispatch {action}{extra}", file=sys.stderr)


def guard_command(script: str, root: str) -> list:
    """The scan job's guard argv. No extra flag, no skip."""
    return ["bash", script, "--root", str(root)]


def run_guard(script: str, root: str) -> bool:
    proc = subprocess.run(guard_command(script, root), capture_output=True, text=True)
    if proc.returncode != 0:
        if proc.stderr:
            sys.stderr.write(proc.stderr)
        return False
    return True


def _git(repo: Path, *args):
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
    )


def _read(path: Path):
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return None


def _locked_or_has(path: Path, run_id: str) -> bool:
    """True when the slot id is in the file, or the file cannot be trusted.

    A locked field is not printed. The caller then skips the write.
    """
    if not path.is_file():
        return False
    text = _read(path)
    if text is None or _LOCKED.search(text):
        return True
    return f'"{run_id}"' in text


def slot_present(root: Path, run_id: str) -> bool:
    """True when this slot's scan data is already in the checkout."""
    return any(_locked_or_has(root / rel, run_id) for rel in _SLOT_FILES)


def _annotation(root: Path) -> Path:
    return root / ANNOTATION


def _empty_annotation() -> dict:
    return {"attempts": [], "redispatches": [], "v2_dropped": []}


def _load_annotation(path: Path) -> dict:
    if not path.is_file():
        return _empty_annotation()
    text = _read(path)
    if text is None or _LOCKED.search(text):
        raise ValueError("slot redispatch file cannot be read")
    doc = json.loads(text)
    if not isinstance(doc, dict):
        raise ValueError("slot redispatch file is not an object")
    attempts = doc.get("attempts")
    marked = doc.get("redispatches")
    dropped = doc.get("v2_dropped", [])
    if not isinstance(attempts, list) or not isinstance(marked, list) or not isinstance(dropped, list):
        raise ValueError("slot redispatch file is missing its lists")
    if any(not isinstance(item, str) for item in attempts + marked + dropped):
        raise ValueError("slot redispatch file has a non-text id")
    return {"attempts": list(attempts), "redispatches": list(marked), "v2_dropped": list(dropped)}


def _save_annotation(path: Path, doc: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    body = {
        "attempts": list(doc["attempts"]),
        "redispatches": list(doc["redispatches"]),
        "v2_dropped": list(doc.get("v2_dropped") or []),
    }
    path.write_text(json.dumps(body, indent=1) + "\n", encoding="utf-8")


def slot_attempted(root: Path, run_id: str) -> bool:
    """True when this slot id already used its one try, or the record is unreadable."""
    path = _annotation(root)
    if not path.is_file():
        return False
    try:
        doc = _load_annotation(path)
    except (ValueError, json.JSONDecodeError):
        return True
    return run_id in doc["attempts"]


def _add_attempt(root: Path, run_id: str) -> None:
    path = _annotation(root)
    doc = _load_annotation(path)
    if run_id not in doc["attempts"]:
        doc["attempts"].append(run_id)
    _save_annotation(path, doc)


def _flag_timing(path: Path, run_id: str) -> None:
    if not path.is_file():
        return
    text = _read(path)
    if text is None:
        return
    lines = []
    for line in text.splitlines():
        if not line.strip():
            lines.append(line)
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            lines.append(line)
            continue
        if isinstance(row, dict) and row.get("run_id") == run_id:
            row["redispatch"] = True
            lines.append(json.dumps(row, separators=(",", ":")))
        else:
            lines.append(line)
    path.write_text("\n".join(lines) + ("\n" if text.endswith("\n") or lines else ""), encoding="utf-8")


def mark_redispatch(root: Path, run_id: str) -> None:
    """Record a committed re-dispatch. The coverage check reads this."""
    path = _annotation(root)
    doc = _load_annotation(path)
    if run_id not in doc["attempts"]:
        doc["attempts"].append(run_id)
    if run_id not in doc["redispatches"]:
        doc["redispatches"].append(run_id)
    _save_annotation(path, doc)
    _flag_timing(root / "solana-desk" / "scan_timing.jsonl", run_id)


def mark_v2_dropped(root: Path, run_id: str) -> None:
    """The v6.5 scan committed and the v2 log did not. Not a recovery."""
    path = _annotation(root)
    doc = _load_annotation(path)
    if run_id not in doc["attempts"]:
        doc["attempts"].append(run_id)
    if run_id not in doc["v2_dropped"]:
        doc["v2_dropped"].append(run_id)
    _save_annotation(path, doc)


def _head_exists(repo: Path) -> bool:
    return _git(repo, "rev-parse", "--verify", "HEAD").returncode == 0


def _rev_has_slot(repo: Path, rev: str, run_id: str) -> bool:
    for rel in _SLOT_FILES:
        proc = _git(repo, "show", f"{rev}:{rel}")
        if proc.returncode != 0:
            continue
        if _LOCKED.search(proc.stdout) or f'"{run_id}"' in proc.stdout:
            return True
    return False


def head_has_slot(repo: Path, run_id: str) -> bool:
    if not _head_exists(repo):
        return False
    return _rev_has_slot(repo, "HEAD", run_id)


def remote_has_slot(repo: Path, run_id: str) -> bool:
    """True when origin/desk-data already has this slot. Fetch errors are not printed."""
    if origin_sha(repo) is None:
        return False
    return _rev_has_slot(repo, "origin/desk-data", run_id)


def origin_sha(repo: Path):
    """Current origin/desk-data tip, or None when it cannot be read. The URL is not printed."""
    fetched = _git(repo, "fetch", "origin", "desk-data")
    if fetched.returncode != 0:
        return None
    proc = _git(repo, "rev-parse", "origin/desk-data")
    if proc.returncode != 0:
        return None
    text = proc.stdout.strip()
    return text or None


def discard_uncommitted(repo: Path) -> None:
    """Drop uncommitted desk files. Does not push."""
    _git(repo, "reset", "-q")
    _git(repo, "checkout", "-q", "--", "solana-desk")
    _git(repo, "clean", "-fdq", "--", "solana-desk")


def _staged(repo: Path) -> str:
    proc = _git(repo, "diff", "--cached", "--quiet")
    if proc.returncode == 0:
        return "empty"
    if proc.returncode == 1:
        return "dirty"
    return "error"


def _commit(repo: Path, message: str) -> bool:
    return _git(repo, "commit", "-q", "-m", message).returncode == 0


def push_desk_data(repo: Path, *, rebase=False, deadline_fn=None, sleep_fn=None, guard_fn=None) -> str:
    """Push HEAD to desk-data. Git stderr is not printed (it can carry a remote URL).

    Rebase and the bounded back-off run only before the scan. After the scan
    has started, one push is tried and a failure is not rebased.
    The privacy guard runs before every push attempt, including a retry after
    a rebase. A failed or missing guard does not push.
    """
    sleep = time.sleep if sleep_fn is None else sleep_fn
    attempts = 1 + (len(_PRE_SCAN_BACKOFF_S) if rebase else 0)
    for i in range(attempts):
        if deadline_fn and deadline_fn():
            return "abort-deadline"
        if guard_fn is None or not guard_fn():
            return "abort-guard"
        proc = _git(repo, "push", "origin", "HEAD:desk-data")
        if proc.returncode == 0:
            return "pushed"
        if not rebase or i == attempts - 1:
            return "failed"
        sleep(_PRE_SCAN_BACKOFF_S[i])
        pull = _git(repo, "pull", "--rebase", "origin", "desk-data")
        if pull.returncode != 0:
            _git(repo, "rebase", "--abort")
            return "failed"
    return "failed"


def commit_files(repo: Path, paths, message: str, guard_fn, push: bool, *, rebase=False, deadline_fn=None, sleep_fn=None) -> str:
    """Stage paths, run the guard, then commit. A failed guard leaves HEAD unchanged.

    The clock is checked before the commit and again before the push.
    """
    if deadline_fn and deadline_fn():
        discard_uncommitted(repo)
        return "abort-deadline"
    if _git(repo, "add", "--", *paths).returncode != 0:
        return "commit-failed"
    if _staged(repo) != "dirty":
        return "empty"
    if deadline_fn and deadline_fn():
        discard_uncommitted(repo)
        return "abort-deadline"
    if not guard_fn():
        discard_uncommitted(repo)
        return "abort-guard"
    if deadline_fn and deadline_fn():
        discard_uncommitted(repo)
        return "abort-deadline"
    if not _commit(repo, message):
        discard_uncommitted(repo)
        return "commit-failed"
    if not push:
        return "committed"
    if deadline_fn and deadline_fn():
        return "abort-deadline"
    pushed = push_desk_data(
        repo, rebase=rebase, deadline_fn=deadline_fn, sleep_fn=sleep_fn, guard_fn=guard_fn,
    )
    if pushed == "pushed":
        return "committed"
    if pushed == "abort-deadline":
        return "abort-deadline"
    if pushed == "abort-guard":
        return "abort-guard"
    return "push-failed" if rebase else "abort-moved"


def _rewind(repo: Path, n: int) -> None:
    """Drop n local commits. Does not push."""
    if n <= 0:
        return
    _git(repo, "reset", "--hard", f"HEAD~{n}")


def _probe_v2(repo: Path, guard_fn, deadline_fn) -> str:
    """Run the v2 guard before the v6.5 commit. Leaves the index clean.

    'ready' means the v2 files passed the guard. 'drop' means there is no v2
    commit to make. 'abort-deadline' means the clock is past the push line.
    """
    if deadline_fn and deadline_fn():
        return "abort-deadline"
    added = _git(repo, "add", "-A", "--", "solana-desk/v2")
    if added.returncode != 0 or _staged(repo) != "dirty":
        _git(repo, "reset", "-q")
        return "drop"
    if deadline_fn and deadline_fn():
        _git(repo, "reset", "-q")
        return "abort-deadline"
    passed = bool(guard_fn())
    _git(repo, "reset", "-q")
    return "ready" if passed else "drop"


def _push_scan(repo: Path, n_local: int, push: bool, deadline_fn, sleep_fn, guard_fn=None) -> str:
    """Push the local scan commits once. A failure rewinds them and does not retry."""
    if n_local <= 0:
        return "commit-failed"
    if not push:
        return "committed"
    if deadline_fn and deadline_fn():
        _rewind(repo, n_local)
        return "abort-deadline"
    pushed = push_desk_data(
        repo, rebase=False, deadline_fn=deadline_fn, sleep_fn=sleep_fn, guard_fn=guard_fn,
    )
    if pushed == "pushed":
        return "committed"
    _rewind(repo, n_local)
    if pushed == "abort-deadline":
        return "abort-deadline"
    if pushed == "abort-guard":
        return "abort-guard"
    return "abort-moved"


def commit_scan(repo: Path, guard_fn, scan_subject: str, v2_subject: str, push: bool, run_id: str, *, deadline_fn=None, sleep_fn=None) -> str:
    """Guard v2 first. A drop mark is inside the v6.5 commit, then one push.

    No rebase. The clock is checked before each commit and each push.
    """
    if deadline_fn and deadline_fn():
        discard_uncommitted(repo)
        return "abort-deadline"
    v2_status = _probe_v2(repo, guard_fn, deadline_fn)
    if v2_status == "abort-deadline":
        discard_uncommitted(repo)
        return "abort-deadline"
    if v2_status == "drop":
        try:
            mark_v2_dropped(repo, run_id)
        except (OSError, ValueError, json.JSONDecodeError):
            discard_uncommitted(repo)
            return "v2-dropped"
    if deadline_fn and deadline_fn():
        discard_uncommitted(repo)
        return "abort-deadline"
    if _git(repo, "add", "-A", "--", "solana-desk").returncode != 0:
        return "commit-failed"
    _git(repo, "reset", "-q", "--", "solana-desk/v2")
    if _staged(repo) != "dirty":
        discard_uncommitted(repo)
        return "v2-dropped" if v2_status == "drop" else "commit-failed"
    if deadline_fn and deadline_fn():
        discard_uncommitted(repo)
        return "abort-deadline"
    if not guard_fn():
        discard_uncommitted(repo)
        return "abort-guard"
    if deadline_fn and deadline_fn():
        discard_uncommitted(repo)
        return "abort-deadline"
    if not _commit(repo, scan_subject):
        discard_uncommitted(repo)
        return "commit-failed"
    n_local = 1
    if v2_status == "ready":
        if deadline_fn and deadline_fn():
            _rewind(repo, n_local)
            return "abort-deadline"
        added = _git(repo, "add", "-A", "--", "solana-desk/v2")
        if added.returncode != 0 or _staged(repo) != "dirty" or not _commit(repo, v2_subject):
            _git(repo, "reset", "-q")
            _rewind(repo, n_local)
            return "v2-dropped"
        n_local = 2
    pushed = _push_scan(repo, n_local, push, deadline_fn, sleep_fn, guard_fn)
    if pushed != "committed":
        return pushed
    return "v2-dropped" if v2_status == "drop" else "committed"


def _finish(action: str, hhmm: str) -> str:
    if action != "committed":
        detail = hhmm
        if action == "abort-moved":
            detail = f"{hhmm}; desk-data moved after the scan started; no push"
        elif action == "abort-deadline":
            detail = f"{hhmm}; no push"
        elif action == "v2-dropped":
            detail = f"{hhmm}; v2 log was not committed"
        warn(action, detail)
    return action


def execute(*, data_root, now, day, hhmm, event_name, guard_fn, scan_fn, push=False, now_fn=None, sleep_fn=None) -> str:
    """Apply one re-dispatch decision. `scan_fn(root, slot_epoch)` performs the scan.

    `committed` is the only result that recovered the slot, and only when the
    v2 log committed too. `now_fn` is re-read before the scan, each commit,
    and each push.
    """
    root = Path(data_root)
    clock = now_fn if now_fn is not None else (lambda: now)
    run_id = run_id_of(day, hhmm)
    start = slot_start(day, hhmm)

    def deadline_fn():
        return start is not None and past_commit_deadline(start, clock())

    action = decide(
        day=day,
        hhmm=hhmm,
        now=clock(),
        present=slot_present(root, run_id),
        attempted=slot_attempted(root, run_id),
        event_name=event_name,
    )
    if action != "run":
        return _finish(action, hhmm)
    try:
        _add_attempt(root, run_id)
    except (OSError, ValueError, json.JSONDecodeError):
        return _finish("skip-unreadable", hhmm)
    status = commit_files(
        root, [ANNOTATION], attempt_message(day, hhmm), guard_fn, push,
        rebase=True, deadline_fn=deadline_fn, sleep_fn=sleep_fn,
    )
    if status != "committed":
        return _finish(status, hhmm)
    if slot_present(root, run_id) or (push and remote_has_slot(root, run_id)):
        return _finish("skip-present", hhmm)
    if start is None or past_scan_start(start, clock()):
        return _finish("skip-late", hhmm)
    baseline = origin_sha(root)
    try:
        rc = scan_fn(root, start)
    except Exception:
        discard_uncommitted(root)
        return _finish("scan-failed", hhmm)
    if not isinstance(rc, int):
        rc = 0
    moved = origin_sha(root)
    if baseline is not None and moved is not None and baseline != moved:
        discard_uncommitted(root)
        return _finish("abort-moved", hhmm)
    if push and remote_has_slot(root, run_id):
        discard_uncommitted(root)
        return _finish("skip-present", hhmm)
    if slot_present(root, run_id) and not head_has_slot(root, run_id):
        try:
            mark_redispatch(root, run_id)
        except (OSError, ValueError, json.JSONDecodeError):
            discard_uncommitted(root)
            return _finish("skip-unreadable", hhmm)
        status = commit_scan(
            root, guard_fn, scan_message(day, hhmm), v2_message(day, hhmm), push, run_id,
            deadline_fn=deadline_fn, sleep_fn=sleep_fn,
        )
        if status != "committed":
            return _finish(status, hhmm)
        return status
    discard_uncommitted(root)
    if rc != 0:
        return _finish("scan-failed", hhmm)
    return _finish("scan-empty", hhmm)


def scan_env(base: dict, slot_epoch: int) -> dict:
    """Environment for desk.run. The guard's private secrets stay off this copy.

    The privacy guard still sees them in the parent process. desk.run does not.
    There is no rugger sync and no data-health alert in this follow-up.
    """
    env = dict(base)
    env.pop("SIGHTLINE_PRIVATE_TOKEN", None)
    env.pop("PRIVACY_IDENTITY_HASHES", None)
    env["SOLANA_DESK_SLOT_EPOCH"] = str(int(slot_epoch))
    return env


def invoke_scan(code_root, data_root: Path, mode: str, slot_epoch: int) -> int:
    """Run the desk scanner pinned to slot_epoch. The pin is ignored outside its window.

    Uses SOLANA_DESK_CACHE_DIR when the workflow restored the rugger cache.
    A missing directory is created. This does not save the cache.
    """
    env = scan_env(os.environ, slot_epoch)
    cache = env.get("SOLANA_DESK_CACHE_DIR") or tempfile.mkdtemp(prefix="solana-desk-cache-")
    env["SOLANA_DESK_CACHE_DIR"] = cache
    os.makedirs(cache, exist_ok=True)
    cmd = [
        "python3", "-m", "desk.run",
        "--mode", mode,
        "--data-dir", str(Path(data_root) / "solana-desk"),
        "--cache-dir", cache,
    ]
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(Path(code_root) / "solana-desk"),
            env=env,
            timeout=420,
        )
    except subprocess.TimeoutExpired:
        return 1
    return proc.returncode


def _exit_for(action: str) -> int:
    if action in (
        "abort-guard", "push-failed", "commit-failed", "scan-failed",
        "abort-deadline", "abort-moved", "v2-dropped",
    ):
        return 1
    return 0


def main(argv=None, now_fn=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tools.slot_redispatch")
    sub = parser.add_subparsers(dest="cmd", required=True)
    run_p = sub.add_parser("run", help="re-dispatch one failed desk slot, or do nothing")
    run_p.add_argument("--data-root", required=True)
    run_p.add_argument("--code-root", required=True)
    run_p.add_argument("--started", default="", help="failed run start, UTC; or REDISPATCH_STARTED")
    run_p.add_argument("--event-name", default="", help="or REDISPATCH_EVENT")
    run_p.add_argument("--guard-script", required=True)
    run_p.add_argument("--mode", default="auto")
    run_p.add_argument("--push", action="store_true")
    args = parser.parse_args(argv)
    started_text = os.environ.get("REDISPATCH_STARTED", "") or args.started
    event_name = os.environ.get("REDISPATCH_EVENT", "") or args.event_name
    started = parse_started(started_text)
    if started is None:
        warn("skip-bad-slot", "no slot time")
        print("redispatch: no slot time; nothing to do")
        return 0
    day, hhmm, _start = slot_from_epoch(started)
    # Live clock. A single time.time() at process start would freeze the
    # +20 start gate and the +29 commit and push checks.
    clock = time.time if now_fn is None else now_fn
    action = execute(
        data_root=args.data_root,
        now=clock(),
        now_fn=clock,
        day=day,
        hhmm=hhmm,
        event_name=event_name,
        guard_fn=lambda: run_guard(args.guard_script, args.data_root),
        scan_fn=lambda root, slot_epoch: invoke_scan(args.code_root, root, args.mode, slot_epoch),
        push=args.push,
    )
    print(f"redispatch: {action} {hhmm}")
    return _exit_for(action)


if __name__ == "__main__":
    sys.exit(main())
