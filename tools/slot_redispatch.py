"""Same-slot re-dispatch for one failed Solana desk scan.

The scheduled scan already runs every 30 minutes. This module does not add a
slot and it does not change that cadence. A follow-up may write the same slot
only while the clock is still inside that slot's window. After the window
ends it does nothing. A slot id that is already on disk is not written again.
The privacy guard is the same script the scan job runs. A failed guard does
not commit. Each slot id is attempted at most once.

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
SLOT_DENOMINATOR = 48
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
    start = slot_start(day, hhmm)
    if start is None:
        return False
    return start <= float(now) < start + SLOT_SECONDS


def decide(*, day, hhmm, now, present, attempted, scheduled) -> str:
    """What a follow-up may do. `run` is the only action that writes."""
    if not scheduled:
        return "skip-unscheduled"
    if slot_start(day, hhmm) is None:
        return "skip-bad-slot"
    if not in_window(day, hhmm, now):
        return "skip-window"
    if present:
        return "skip-present"
    if attempted:
        return "skip-once"
    return "run"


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


def _load_annotation(path: Path) -> dict:
    if not path.is_file():
        return {"attempts": [], "redispatches": []}
    text = _read(path)
    if text is None or _LOCKED.search(text):
        raise ValueError("slot redispatch file cannot be read")
    doc = json.loads(text)
    if not isinstance(doc, dict):
        raise ValueError("slot redispatch file is not an object")
    attempts = doc.get("attempts")
    marked = doc.get("redispatches")
    if not isinstance(attempts, list) or not isinstance(marked, list):
        raise ValueError("slot redispatch file is missing its lists")
    if any(not isinstance(item, str) for item in attempts + marked):
        raise ValueError("slot redispatch file has a non-text id")
    return {"attempts": list(attempts), "redispatches": list(marked)}


def _save_annotation(path: Path, doc: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    body = {"attempts": list(doc["attempts"]), "redispatches": list(doc["redispatches"])}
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
    fetched = _git(repo, "fetch", "origin", "desk-data")
    if fetched.returncode != 0:
        return False
    return _rev_has_slot(repo, "origin/desk-data", run_id)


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


def push_desk_data(repo: Path) -> bool:
    """Push HEAD to desk-data. Git stderr is not printed (it can carry a remote URL)."""
    for i in range(1, 6):
        proc = _git(repo, "push", "origin", "HEAD:desk-data")
        if proc.returncode == 0:
            return True
        print(f"push conflict, retry {i}")
        pull = _git(repo, "pull", "--rebase", "origin", "desk-data")
        if pull.returncode != 0:
            _git(repo, "rebase", "--abort")
            return False
    return False


def commit_files(repo: Path, paths, message: str, guard_fn, push: bool) -> str:
    """Stage paths, run the guard, then commit. A failed guard leaves HEAD unchanged."""
    if _git(repo, "add", "--", *paths).returncode != 0:
        return "commit-failed"
    if _staged(repo) != "dirty":
        return "empty"
    if not guard_fn():
        discard_uncommitted(repo)
        return "abort-guard"
    if not _commit(repo, message):
        discard_uncommitted(repo)
        return "commit-failed"
    if push and not push_desk_data(repo):
        return "push-failed"
    return "committed"


def commit_scan(repo: Path, guard_fn, scan_subject: str, v2_subject: str, push: bool) -> str:
    """v6.5 files first, then v2, matching the scan job. The guard runs on each."""
    if _git(repo, "add", "-A", "--", "solana-desk").returncode != 0:
        return "commit-failed"
    _git(repo, "reset", "-q", "--", "solana-desk/v2")
    if _staged(repo) == "error":
        return "commit-failed"
    if _staged(repo) == "dirty":
        if not guard_fn():
            discard_uncommitted(repo)
            return "abort-guard"
        if not _commit(repo, scan_subject):
            discard_uncommitted(repo)
            return "commit-failed"
        if push and not push_desk_data(repo):
            return "push-failed"
    if _git(repo, "add", "-A", "--", "solana-desk/v2").returncode != 0:
        return "committed" if _staged(repo) == "empty" else "commit-failed"
    if _staged(repo) != "dirty":
        return "committed"
    if not guard_fn():
        _git(repo, "reset", "-q")
        print("privacy guard failed on v2 logs; the scan commit is already pushed")
        return "committed"
    if not _commit(repo, v2_subject):
        _git(repo, "reset", "-q")
        print("v2 log commit did not finish")
        return "committed"
    if push and not push_desk_data(repo):
        print("v2 log push did not finish")
        return "committed"
    return "committed"


def execute(*, data_root, now, day, hhmm, scheduled, guard_fn, scan_fn, push=False) -> str:
    """Apply one re-dispatch decision. `scan_fn(root, slot_epoch)` performs the scan.

    Returns an action word. `committed` is the only success that wrote the slot.
    `abort-guard` wrote nothing for the scan. The attempt, once committed, blocks
    a second try.
    """
    root = Path(data_root)
    run_id = run_id_of(day, hhmm)
    action = decide(
        day=day,
        hhmm=hhmm,
        now=now,
        present=slot_present(root, run_id),
        attempted=slot_attempted(root, run_id),
        scheduled=scheduled,
    )
    if action != "run":
        return action
    try:
        _add_attempt(root, run_id)
    except (OSError, ValueError, json.JSONDecodeError):
        return "skip-unreadable"
    status = commit_files(root, [ANNOTATION], attempt_message(day, hhmm), guard_fn, push)
    if status != "committed":
        return status
    if slot_present(root, run_id) or (push and remote_has_slot(root, run_id)):
        return "skip-present"
    start = slot_start(day, hhmm)
    try:
        rc = scan_fn(root, start)
    except Exception:
        discard_uncommitted(root)
        return "scan-failed"
    if not isinstance(rc, int):
        rc = 0
    if push and remote_has_slot(root, run_id):
        discard_uncommitted(root)
        return "skip-present"
    if slot_present(root, run_id) and not head_has_slot(root, run_id):
        try:
            mark_redispatch(root, run_id)
        except (OSError, ValueError, json.JSONDecodeError):
            discard_uncommitted(root)
            return "skip-unreadable"
        status = commit_scan(root, guard_fn, scan_message(day, hhmm), v2_message(day, hhmm), push)
        return status
    discard_uncommitted(root)
    if rc != 0:
        return "scan-failed"
    return "scan-empty"


def invoke_scan(code_root, data_root: Path, mode: str, slot_epoch: int) -> int:
    """Run the desk scanner pinned to slot_epoch. The pin is ignored outside its window."""
    env = os.environ.copy()
    env["SOLANA_DESK_SLOT_EPOCH"] = str(int(slot_epoch))
    cache = tempfile.mkdtemp(prefix="solana-desk-cache-")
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
    if action in ("abort-guard", "push-failed", "commit-failed", "scan-failed"):
        return 1
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tools.slot_redispatch")
    sub = parser.add_subparsers(dest="cmd", required=True)
    run_p = sub.add_parser("run", help="re-dispatch one failed scheduled slot, or do nothing")
    run_p.add_argument("--data-root", required=True)
    run_p.add_argument("--code-root", required=True)
    run_p.add_argument("--started", required=True, help="failed run start, UTC")
    run_p.add_argument("--event-name", required=True)
    run_p.add_argument("--guard-script", required=True)
    run_p.add_argument("--mode", default="auto")
    run_p.add_argument("--push", action="store_true")
    args = parser.parse_args(argv)
    started = parse_started(args.started)
    if started is None:
        print("redispatch: no slot time; nothing to do")
        return 0
    day, hhmm, _start = slot_from_epoch(started)
    action = execute(
        data_root=args.data_root,
        now=time.time(),
        day=day,
        hhmm=hhmm,
        scheduled=args.event_name == "schedule",
        guard_fn=lambda: run_guard(args.guard_script, args.data_root),
        scan_fn=lambda root, slot_epoch: invoke_scan(args.code_root, root, args.mode, slot_epoch),
        push=args.push,
    )
    print(f"redispatch: {action} {hhmm}")
    return _exit_for(action)


if __name__ == "__main__":
    sys.exit(main())
