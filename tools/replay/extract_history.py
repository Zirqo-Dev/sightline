"""Offline history extract from a git checkout of synthetic fixtures.

Two reads, one module:

- book: one line per commit from positions.json and paper.json. Counts only.
  Cash, equity, and PnL fields are not copied. The schema of those files is
  the one written by solana-desk/desk/fills.py (empty_book, load, save,
  paper_json) and solana-desk/desk/ledger.py (TRADE_COLS). Trade rows are
  not opened. Real desk-data is an outcome read and is not a target of this
  tool in tests or CI.
- prefilter: one line per commit from solada-prefilter/last-run.json results.
  Kept keys are id, ticker, unit, price_ada, ada_side, mcap_ada, holders,
  and verdict. Other keys are dropped.

The book read uses a fixed UTC cutoff, 2026-11-25T15:00:00Z. The CLI and
extract_books() always take that instant from datetime.now(timezone.utc).
There is no flag and no environment override. If that clock cannot be read,
the tool refuses. solana-desk/v2 book paths are refused after the cutoff
too, including a symlink or realpath into that tree.

Locked fields and lst-count-data use the same refuses as tools.replay.load.
Nothing is written. The network is not used.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from tools.replay.load import ReplayRefused, _LOCKED_FIELD, _realpath, _under_solana_v2

# Book extraction is allowed at this instant and after. No caller can move it.
CUTOFF = datetime(2026, 11, 25, 15, 0, tzinfo=timezone.utc)
CUTOFF_S = "2026-11-25T15:00:00Z"

# Exact v6.5 book paths only. ledger.TRADE_COLS stay unread.
_BOOK_LETTERS = ("F", "R", "S")
_BLOB = re.compile(r"^[0-9a-f]{40}$")
_PREFILTER_KEYS = ("id", "ticker", "unit", "price_ada", "ada_side", "mcap_ada", "holders", "verdict")
PREFILTER_UNIVERSE = "launches under 48h with a pool or curve, plus tracked coins"


def _utc_now() -> datetime:
    try:
        now = datetime.now(timezone.utc)
    except (OSError, OverflowError, ValueError, TypeError):
        raise ReplayRefused("refused: utc clock unreadable") from None
    if not isinstance(now, datetime) or now.tzinfo is None:
        raise ReplayRefused("refused: utc clock unreadable")
    return now


def _git_env() -> dict:
    """Drop caller git overrides so -C is the checkout that was named."""
    env = os.environ.copy()
    env.pop("GIT_DIR", None)
    env.pop("GIT_WORK_TREE", None)
    return env


def _git(repo: Path, args: list[str]) -> subprocess.CompletedProcess:
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo), *args],
            check=False,
            capture_output=True,
            env=_git_env(),
        )
    except OSError as exc:
        raise ReplayRefused("refused: git history cannot be read") from exc
    if proc.returncode != 0:
        raise ReplayRefused("refused: git history cannot be read")
    return proc


def _lower_parts(path: Path) -> list[str]:
    return [part.lower() for part in path.parts]


def _desk_root_refusal(path: Path) -> str | None:
    parts = _lower_parts(path)
    if len(parts) >= 2 and parts[-2] == "solana-desk" and parts[-1] == "v2":
        return "refused: solana-desk/v2 book path"
    if parts and parts[-1] == "solana-desk":
        return "refused: solana-desk is not an extract source"
    return None


def _refuse_repo(repo: Path) -> Path:
    given = Path(repo)
    if "lst-count-data" in given.parts:
        raise ReplayRefused("refused: lst-count-data is not an extract source")
    for label in (_desk_root_refusal(given),):
        if label:
            raise ReplayRefused(label)
    resolved = _realpath(given)
    if "lst-count-data" in resolved.parts:
        raise ReplayRefused("refused: lst-count-data is not an extract source")
    desk = _desk_root_refusal(resolved)
    if desk:
        raise ReplayRefused(desk)
    if not resolved.is_dir():
        raise ReplayRefused("refused: extract source is not a directory")
    top_text = _git(resolved, ["rev-parse", "--show-toplevel"]).stdout.decode("utf-8", "replace").strip()
    if not top_text:
        raise ReplayRefused("refused: git history cannot be read")
    if _realpath(Path(top_text)) != resolved:
        raise ReplayRefused("refused: repo is not the git top level")
    return resolved


def _v2_parts(parts) -> bool:
    lowered = [part.lower() for part in parts]
    for i in range(len(lowered) - 1):
        if lowered[i] == "solana-desk" and lowered[i + 1] == "v2":
            return True
    return False


def _v2(path: Path) -> bool:
    return _v2_parts(path.parts) or _v2_parts(_realpath(path).parts) or _under_solana_v2(path)


def _commits(repo: Path) -> list[str]:
    text = _git(repo, ["rev-list", "--reverse", "HEAD"]).stdout.decode("utf-8", "replace")
    out = []
    for line in text.splitlines():
        sha = line.strip()
        if not sha:
            continue
        if not _BLOB.fullmatch(sha):
            raise ReplayRefused("refused: git object id cannot be read")
        out.append(sha)
    return out


def _tree(repo: Path, rev: str) -> list[tuple[str, str, str]]:
    text = _git(repo, ["ls-tree", "-r", rev]).stdout.decode("utf-8", "replace")
    rows = []
    for line in text.splitlines():
        if "\t" not in line:
            continue
        meta, rel = line.split("\t", 1)
        parts = meta.split()
        if len(parts) != 3:
            raise ReplayRefused("refused: git tree cannot be read")
        mode, _kind, sha = parts
        if not _BLOB.fullmatch(sha):
            raise ReplayRefused("refused: git object id cannot be read")
        rows.append((mode, sha, rel))
    return rows


def _blob(repo: Path, sha: str) -> bytes:
    if not _BLOB.fullmatch(sha):
        raise ReplayRefused("refused: git object id cannot be read")
    return _git(repo, ["cat-file", "-p", sha]).stdout


_EXACT_BOOKS = {
    "solana-desk/positions.json": "positions",
    "solana-desk/paper.json": "paper",
}
_BOOK_FILE_NAMES = frozenset({"positions.json", "paper.json"})


def _posix(rel: str) -> str:
    return rel.replace("\\", "/").strip()


def _under_v2_rel(rel: str) -> bool:
    return _v2_parts(Path(_posix(rel)).parts)


def _is_v2_book(rel: str) -> bool:
    parts = Path(_posix(rel)).parts
    if not parts or parts[-1].lower() not in _BOOK_FILE_NAMES:
        return False
    return _v2_parts(parts)


def _link_is_v2(repo: Path, rel: str, target: str) -> bool:
    raw = Path(target.strip())
    joined = raw if raw.is_absolute() else Path(rel).parent / raw
    if _v2_parts(Path(os.path.normpath(joined)).parts):
        return True
    work = Path(repo) / rel
    if work.exists() or work.is_symlink():
        if _v2(work):
            return True
    return False


def _refuse_v2_entry(repo: Path, mode: str, sha: str, rel: str) -> None:
    if _under_v2_rel(rel):
        raise ReplayRefused("refused: solana-desk/v2 book path")
    work = Path(repo) / rel
    if work.exists() or work.is_symlink():
        if _v2(work):
            raise ReplayRefused("refused: solana-desk/v2 book path")
    if mode == "120000":
        target = _blob(repo, sha).decode("utf-8", "replace")
        if _link_is_v2(repo, rel, target):
            raise ReplayRefused("refused: solana-desk/v2 book path")


def _load_json(name: str, payload: bytes) -> dict:
    try:
        text = payload.decode("utf-8")
    except UnicodeError as exc:
        raise ReplayRefused(f"refused: {name} is not text") from exc
    if _LOCKED_FIELD.search(text):
        raise ReplayRefused(f"refused: {name} contains a locked field")
    try:
        doc = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ReplayRefused(f"refused: {name} is not json") from exc
    if not isinstance(doc, dict):
        raise ReplayRefused(f"refused: {name} is not an object")
    return doc


def _whole(value) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return value if value >= 0 else 0


def _len_rows(value) -> int:
    if isinstance(value, (dict, list)):
        return len(value)
    return 0


def _position_books(doc: dict) -> dict:
    books = doc.get("books") if isinstance(doc.get("books"), dict) else {}
    out = {}
    for letter in _BOOK_LETTERS:
        book = books.get(letter) if isinstance(books.get(letter), dict) else {}
        out[letter] = {
            "open_n": _len_rows(book.get("open")),
            "closed_n": _len_rows(book.get("closed")),
            "fills_today": _whole(book.get("fills_today")),
        }
    return out


def _paper_book_counts(book: dict) -> dict:
    opened = book.get("open")
    closed = book.get("closed")
    open_n = opened if isinstance(opened, int) and not isinstance(opened, bool) else _len_rows(opened)
    closed_n = closed if isinstance(closed, int) and not isinstance(closed, bool) else _len_rows(closed)
    return {"open_n": open_n, "closed_n": closed_n, "fills_today": _whole(book.get("fills_today"))}


def _paper_books(doc: dict) -> dict:
    books = doc.get("books") if isinstance(doc.get("books"), dict) else {}
    out = {}
    for letter in _BOOK_LETTERS:
        book = books.get(letter) if isinstance(books.get(letter), dict) else {}
        out[letter] = _paper_book_counts(book)
    return out


def _text_field(doc: dict, key: str):
    value = doc.get(key)
    if isinstance(value, str):
        return value
    return None


def _book_line(repo: Path, rev: str, entries: list[tuple[str, str, str]]) -> dict | None:
    for _mode, _sha, rel in entries:
        if _is_v2_book(rel):
            raise ReplayRefused("refused: solana-desk/v2 book path")
    picked = [row for row in entries if _posix(row[2]) in _EXACT_BOOKS]
    if not picked:
        return None
    for mode, sha, rel in picked:
        _refuse_v2_entry(repo, mode, sha, rel)
        if "lst-count-data" in Path(rel).parts:
            raise ReplayRefused("refused: lst-count-data is not an extract source")
    line = {"commit": rev, "sources": sorted(_posix(rel) for _mode, _sha, rel in picked)}
    for mode, sha, rel in picked:
        if mode == "120000":
            raise ReplayRefused("refused: book path is a symlink")
        kind = _EXACT_BOOKS[_posix(rel)]
        doc = _load_json(Path(rel).name, _blob(repo, sha))
        if kind == "positions":
            last = doc.get("last_run_ts")
            line["positions"] = {
                "cfg_version": _text_field(doc, "cfg_version"),
                "last_run_ts": last if isinstance(last, int) and not isinstance(last, bool) else None,
                "books": _position_books(doc),
            }
        elif kind == "paper":
            schema = doc.get("schema_version")
            line["paper"] = {
                "cfg_version": _text_field(doc, "cfg_version"),
                "generated_at": _text_field(doc, "generated_at"),
                "schema_version": schema if isinstance(schema, int) and not isinstance(schema, bool) else None,
                "desk": _text_field(doc, "desk"),
                "book": _text_field(doc, "book"),
                "open_n": _len_rows(doc.get("open")),
                "closed_n": _len_rows(doc.get("closed")),
                "books": _paper_books(doc),
            }
    return line


def _require_cutoff(now: datetime) -> None:
    if not isinstance(now, datetime) or now.tzinfo is None:
        raise ReplayRefused("refused: utc clock unreadable")
    if now.astimezone(timezone.utc) < CUTOFF:
        raise ReplayRefused("refused: book extraction is before the cutoff")


def _extract_books(repo, now: datetime) -> dict:
    """Book lines. Tests may pass now. extract_books() does not."""
    _require_cutoff(now)
    root = _refuse_repo(Path(repo))
    lines = []
    for rev in _commits(root):
        line = _book_line(root, rev, _tree(root, rev))
        if line is not None:
            lines.append(line)
    return {"kind": "book", "cutoff": CUTOFF_S, "lines": lines}


def extract_books(repo) -> dict:
    """Public book extract. The clock is datetime.now(timezone.utc)."""
    return _extract_books(repo, _utc_now())


def _scalar(value):
    if value is None or isinstance(value, (str, bool)):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value == value:
        return value
    return None


def _prefilter_row(row: dict) -> dict:
    kept = {}
    for key in _PREFILTER_KEYS:
        if key not in row:
            continue
        value = _scalar(row.get(key))
        if value is None and row.get(key) is not None:
            continue
        kept[key] = value
    return kept


def _is_prefilter(rel: str) -> bool:
    parts = Path(rel).parts
    return len(parts) >= 2 and parts[-2] == "solada-prefilter" and parts[-1] == "last-run.json"


def _prefilter_line(repo: Path, rev: str, entries: list[tuple[str, str, str]]) -> dict | None:
    picked = [row for row in entries if _is_prefilter(row[2])]
    if not picked:
        return None
    if len(picked) != 1:
        raise ReplayRefused("refused: more than one prefilter snapshot")
    mode, sha, rel = picked[0]
    if _under_v2_rel(rel) or "lst-count-data" in Path(rel).parts:
        raise ReplayRefused("refused: prefilter path is not an extract source")
    if mode == "120000":
        raise ReplayRefused("refused: prefilter path is not an extract source")
    doc = _load_json("last-run.json", _blob(repo, sha))
    results = doc.get("results")
    if not isinstance(results, list):
        raise ReplayRefused("refused: last-run.json has no results list")
    rows = []
    for row in results:
        if not isinstance(row, dict):
            raise ReplayRefused("refused: results row is not an object")
        rows.append(_prefilter_row(row))
    return {
        "commit": rev,
        "at": _text_field(doc, "at"),
        "universe": PREFILTER_UNIVERSE,
        "source": rel,
        "rows": rows,
    }


def _extract_prefilter(repo, now: datetime) -> dict:
    """Prefilter lines. The clock must be readable. The book cutoff is not this gate."""
    if not isinstance(now, datetime) or now.tzinfo is None:
        raise ReplayRefused("refused: utc clock unreadable")
    root = _refuse_repo(Path(repo))
    lines = []
    for rev in _commits(root):
        line = _prefilter_line(root, rev, _tree(root, rev))
        if line is not None:
            lines.append(line)
    return {"kind": "prefilter", "universe": PREFILTER_UNIVERSE, "lines": lines}


def extract_prefilter(repo) -> dict:
    """Public prefilter extract. The clock is datetime.now(timezone.utc)."""
    return _extract_prefilter(repo, _utc_now())


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="tools.replay.extract_history",
        description="Offline git extract of synthetic book counts or prefilter rows.",
    )
    parser.add_argument("--repo", required=True, help="git checkout to read")
    parser.add_argument("--kind", required=True, choices=("book", "prefilter"))
    args = parser.parse_args(argv)
    try:
        if args.kind == "book":
            report = extract_books(args.repo)
        else:
            report = extract_prefilter(args.repo)
    except (ReplayRefused, OSError) as exc:
        print(f"extract: {exc}", file=sys.stderr)
        return 2
    json.dump(report, sys.stdout, indent=1, sort_keys=True)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
