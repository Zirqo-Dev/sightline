"""Offline history extract on synthetic git fixtures. No live desk-data."""

import inspect
import io
import json
import os
import re
import subprocess
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from tools.replay.extract_history import (
    CUTOFF,
    PREFILTER_UNIVERSE,
    _extract_books,
    _extract_prefilter,
    extract_books,
    extract_prefilter,
    main,
)
from tools.replay.load import ReplayRefused

ROOT = Path(__file__).resolve().parents[3]
BEFORE = datetime(2026, 11, 25, 14, 59, 59, tzinfo=timezone.utc)
CASH = "4.25"
PNL = "98765.4321"
EQUITY = "8.75"
REALIZED = "111.11"


def _run(repo: Path, *args: str) -> None:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise AssertionError(proc.stderr or proc.stdout)


def _init(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _run(repo, "init", "-b", "main")
    _run(repo, "config", "user.name", "synth")
    _run(repo, "config", "user.email", "synth@invalid")
    _run(repo, "config", "commit.gpgsign", "false")


def _commit(repo: Path, message: str) -> None:
    _run(repo, "add", "-A")
    _run(repo, "commit", "-m", message)


def _clock(when: datetime):
    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(
                when.year, when.month, when.day,
                when.hour, when.minute, when.second,
                tzinfo=when.tzinfo,
            )

    return Frozen


def _book_docs(ts: int, f_open: int, f_closed: int, fills: int, generated: str):
    positions = {
        "cfg_version": "v1-v6.5",
        "last_run_ts": ts,
        "books": {
            "F": {
                "cash": 4.25,
                "open": {f"SYNTH-{i}": {"pnl": 98765.4321} for i in range(f_open)},
                "closed": [{"pnl": 98765.4321} for _ in range(f_closed)],
                "fills_today": fills,
                "realized_pnl": 111.11,
            },
            "R": {"cash": 4.25, "open": {}, "closed": [], "fills_today": 0, "realized_pnl": 111.11},
            "S": {"cash": 4.25, "open": {}, "closed": [], "fills_today": 0, "realized_pnl": 111.11},
        },
    }
    paper = {
        "schema_version": 2,
        "desk": "solana-desk",
        "book": "F,R,S",
        "generated_at": generated,
        "cfg_version": "v1-v6.5",
        "open": [{"pnl": 98765.4321} for _ in range(f_open)],
        "closed": [{"pnl": 98765.4321} for _ in range(f_closed)],
        "books": {
            letter: {
                "cash": 4.25,
                "equity": 8.75,
                "realized_pnl": 111.11,
                "open": f_open if letter == "F" else 0,
                "closed": f_closed if letter == "F" else 0,
                "fills_today": fills if letter == "F" else 0,
            }
            for letter in "FRS"
        },
    }
    return positions, paper


def _write_books(repo: Path, ts: int, f_open: int, f_closed: int, fills: int, generated: str) -> None:
    desk = repo / "solana-desk"
    desk.mkdir(parents=True, exist_ok=True)
    positions, paper = _book_docs(ts, f_open, f_closed, fills, generated)
    (desk / "positions.json").write_text(json.dumps(positions), encoding="utf-8")
    (desk / "paper.json").write_text(json.dumps(paper), encoding="utf-8")


def _no_money(text: str) -> None:
    for token in (CASH, PNL, EQUITY, REALIZED, "cash", "realized_pnl", "equity"):
        if token in text:
            raise AssertionError(token)


class Extract(unittest.TestCase):
    def _dir(self) -> Path:
        import tempfile
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return Path(tmp.name)

    def _success_repo(self) -> Path:
        repo = self._dir() / "repo"
        _init(repo)
        _write_books(repo, 1_700_000_000, 1, 0, 1, "2026-11-26T00:00:00Z")
        _commit(repo, "synth run one")
        _write_books(repo, 1_700_003_600, 0, 2, 2, "2026-11-26T01:00:00Z")
        _commit(repo, "synth run two")
        return repo

    def test_cutoff_boundary_and_public_clock(self):
        repo = self._success_repo()
        with self.assertRaises(ReplayRefused) as caught:
            _extract_books(repo, BEFORE)
        self.assertIn("cutoff", str(caught.exception))
        _no_money(str(caught.exception))
        allowed = _extract_books(repo, CUTOFF)
        self.assertEqual(len(allowed["lines"]), 2)
        self.assertEqual(allowed["lines"][0]["positions"]["books"]["F"]["open_n"], 1)
        self.assertEqual(allowed["lines"][1]["positions"]["books"]["F"]["closed_n"], 2)
        _no_money(json.dumps(allowed))
        public = extract_books(repo)
        self.assertEqual(len(public["lines"]), 2)
        _no_money(json.dumps(public))
        with self.assertRaises(TypeError):
            extract_books(repo, now=BEFORE)

    def test_cli_clock_and_no_override(self):
        repo = self._success_repo()
        src = (ROOT / "tools" / "replay" / "extract_history.py").read_text(encoding="utf-8")
        self.assertNotIn("getenv", src)
        self.assertNotIn("FAKETIME", src)
        self.assertIn('env.pop("GIT_DIR", None)', src)
        self.assertIn('env.pop("GIT_WORK_TREE", None)', src)
        self.assertNotIn("--allow", src)
        self.assertNotIn("--clock", src)
        self.assertNotIn("--now", src)
        self.assertEqual(tuple(inspect.signature(extract_books).parameters), ("repo",))
        self.assertEqual(tuple(inspect.signature(extract_prefilter).parameters), ("repo",))
        self.assertIn("now", inspect.signature(_extract_books).parameters)
        replay_main = (ROOT / "tools" / "replay" / "__main__.py").read_text(encoding="utf-8")
        self.assertNotIn("extract_history", replay_main)
        banned = re.compile(r"(?m)^\s*(import|from)\s+(urllib|requests|socket|http\.client)\b|urlopen\(")
        self.assertIsNone(banned.search(src))
        help_proc = subprocess.run(
            [sys.executable, "-m", "tools.replay.extract_history", "-h"],
            cwd=ROOT, capture_output=True, text=True, check=False,
        )
        self.assertEqual(help_proc.returncode, 0, help_proc.stderr)
        for flag in ("--allow", "--clock", "--now"):
            self.assertNotIn(flag, help_proc.stdout)
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                main(["--repo", str(repo), "--kind", "book", "--allow-real"])

        def _cli(when):
            out, err = io.StringIO(), io.StringIO()
            with patch("tools.replay.extract_history.datetime", _clock(when)), \
                    patch("sys.stdout", out), patch("sys.stderr", err):
                code = main(["--repo", str(repo), "--kind", "book"])
            return code, out.getvalue(), err.getvalue()

        early_code, _early_out, early_err = _cli(BEFORE)
        self.assertEqual(early_code, 2)
        self.assertIn("cutoff", early_err)
        _no_money(early_err)
        at_code, at_out, at_err = _cli(CUTOFF)
        self.assertEqual(at_code, 0, at_err)
        body = json.loads(at_out)
        self.assertEqual(len(body["lines"]), 2)
        _no_money(at_out)

    def test_unreadable_clock(self):
        repo = self._success_repo()

        class Boom(datetime):
            @classmethod
            def now(cls, tz=None):
                raise OSError("no-clock")

        class Naive(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime(2026, 11, 25, 15, 0, 0)

        for frozen in (Boom, Naive):
            with patch("tools.replay.extract_history.datetime", frozen):
                with self.assertRaises(ReplayRefused) as caught:
                    extract_books(repo)
                self.assertIn("unreadable", str(caught.exception))
                self.assertNotIn("no-clock", str(caught.exception))
                _no_money(str(caught.exception))
                with self.assertRaises(ReplayRefused) as caught:
                    extract_prefilter(repo)
                self.assertIn("unreadable", str(caught.exception))

    def test_two_commits_rebuild_book_lines(self):
        repo = self._success_repo()
        report = _extract_books(repo, CUTOFF)
        self.assertEqual(report["kind"], "book")
        self.assertEqual(report["cutoff"], "2026-11-25T15:00:00Z")
        first, second = report["lines"]
        self.assertNotEqual(first["commit"], second["commit"])
        self.assertEqual(first["positions"]["last_run_ts"], 1_700_000_000)
        self.assertEqual(second["positions"]["last_run_ts"], 1_700_003_600)
        self.assertEqual(first["positions"]["books"]["F"], {"open_n": 1, "closed_n": 0, "fills_today": 1})
        self.assertEqual(second["positions"]["books"]["F"], {"open_n": 0, "closed_n": 2, "fills_today": 2})
        self.assertEqual(first["paper"]["open_n"], 1)
        self.assertEqual(second["paper"]["closed_n"], 2)
        self.assertEqual(second["paper"]["books"]["F"]["fills_today"], 2)
        self.assertEqual(first["paper"]["generated_at"], "2026-11-26T00:00:00Z")
        self.assertEqual(second["paper"]["generated_at"], "2026-11-26T01:00:00Z")
        self.assertEqual(sorted(first["sources"]), ["solana-desk/paper.json", "solana-desk/positions.json"])
        _no_money(json.dumps(report))

    def test_v2_books_stay_refused_after_the_cutoff(self):
        repo = self._dir() / "repo"
        _init(repo)
        v2 = repo / "solana-desk" / "v2"
        v2.mkdir(parents=True)
        (v2 / "positions.json").write_text(json.dumps({
            "cash": 4.25, "pnl": 98765.4321, "books": {"F": {"open": {"SYNTH": {"pnl": 98765.4321}}}},
        }), encoding="utf-8")
        _commit(repo, "synth v2")
        with self.assertRaises(ReplayRefused) as caught:
            extract_books(repo)
        text = str(caught.exception)
        self.assertIn("v2", text)
        _no_money(text)
        with self.assertRaises(ReplayRefused) as caught:
            _extract_books(repo, CUTOFF)
        _no_money(str(caught.exception))

    def test_symlink_into_v2_is_refused(self):
        root = self._dir()
        outside = root / "outside" / "solana-desk" / "v2"
        outside.mkdir(parents=True)
        (outside / "positions.json").write_text(json.dumps({
            "cash": 4.25, "pnl": 98765.4321,
        }), encoding="utf-8")
        repo = root / "repo"
        _init(repo)
        desk = repo / "solana-desk"
        desk.mkdir()
        (desk / "positions.json").symlink_to(outside / "positions.json")
        _commit(repo, "synth link")
        with self.assertRaises(ReplayRefused) as caught:
            _extract_books(repo, CUTOFF)
        text = str(caught.exception)
        self.assertIn("v2", text)
        _no_money(text)

    def test_locked_book_field_hides_the_value(self):
        repo = self._dir() / "repo"
        _init(repo)
        desk = repo / "solana-desk"
        desk.mkdir()
        (desk / "positions.json").write_text(json.dumps({
            "last_run_ts": 1, "onset": 12.5, "d_bps": 77.7, "pnl": 98765.4321,
        }), encoding="utf-8")
        _commit(repo, "synth locked")
        with self.assertRaises(ReplayRefused) as caught:
            _extract_books(repo, CUTOFF)
        text = str(caught.exception)
        self.assertNotIn("12.5", text)
        self.assertNotIn("77.7", text)
        _no_money(text)

    def test_prefilter_series_drops_wallet_fields(self):
        repo = self._dir() / "repo"
        _init(repo)
        folder = repo / "solada-prefilter"
        folder.mkdir()
        first = {
            "at": "2026-11-20T00:00:00Z",
            "results": [{
                "id": "SYNTH-1",
                "ticker": "SYNTHA",
                "unit": "SYNTHUNITA",
                "price_ada": 1.5,
                "ada_side": 100,
                "mcap_ada": 1000,
                "holders": 3,
                "verdict": "fail",
                "wallet": "SYNTHWALLET",
                "dev": "SYNTHDEV",
                "note": "drop-me",
            }],
        }
        (folder / "last-run.json").write_text(json.dumps(first), encoding="utf-8")
        _commit(repo, "synth prefilter one")
        second = {
            "at": "2026-11-20T01:00:00Z",
            "results": [
                first["results"][0],
                {
                    "id": "SYNTH-2",
                    "ticker": "SYNTHB",
                    "unit": "SYNTHUNITB",
                    "price_ada": 2.5,
                    "ada_side": 200,
                    "mcap_ada": 2000,
                    "holders": None,
                    "verdict": "pass k+y",
                    "dev_tag": "SYNTHDEV",
                },
            ],
        }
        (folder / "last-run.json").write_text(json.dumps(second), encoding="utf-8")
        _commit(repo, "synth prefilter two")
        report = _extract_prefilter(repo, BEFORE)
        self.assertEqual(report["universe"], PREFILTER_UNIVERSE)
        self.assertEqual(len(report["lines"]), 2)
        self.assertEqual(len(report["lines"][0]["rows"]), 1)
        self.assertEqual(len(report["lines"][1]["rows"]), 2)
        self.assertEqual(report["lines"][0]["rows"][0]["ticker"], "SYNTHA")
        self.assertEqual(report["lines"][1]["rows"][1]["verdict"], "pass k+y")
        self.assertEqual(report["lines"][1]["rows"][1]["holders"], None)
        self.assertIn("under 48h", report["lines"][0]["universe"])
        blob = json.dumps(report)
        self.assertNotIn("SYNTHWALLET", blob)
        self.assertNotIn("SYNTHDEV", blob)
        self.assertNotIn("drop-me", blob)
        self.assertNotIn("dev_tag", blob)
        needle_a = "addr" + "1"
        needle_b = "stake" + "1"
        self.assertNotIn(needle_a, blob)
        self.assertNotIn(needle_b, blob)
        fixture = (folder / "last-run.json").read_text(encoding="utf-8")
        self.assertNotIn(needle_a, fixture)
        self.assertNotIn(needle_b, fixture)
        public = extract_prefilter(repo)
        self.assertEqual(len(public["lines"]), 2)
        self.assertNotIn("SYNTHWALLET", json.dumps(public))

    def test_repo_must_be_the_git_top_level(self):
        repo = self._success_repo()
        nested = repo / "notes"
        nested.mkdir()
        with self.assertRaises(ReplayRefused) as caught:
            _extract_books(nested, datetime(2026, 11, 25, 15, 0, 1, tzinfo=timezone.utc))
        self.assertIn("top level", str(caught.exception))
        _no_money(str(caught.exception))

    def test_desk_root_and_history_only_v2_are_refused(self):
        later = datetime(2026, 11, 25, 15, 0, 1, tzinfo=timezone.utc)
        root = self._dir()
        v2_repo = root / "solana-desk" / "v2"
        _init(v2_repo)
        (v2_repo / "positions.json").write_text(json.dumps({
            "last_run_ts": 1, "cash": 4.25, "books": {"F": {"open": {"SYNTH": {"pnl": 98765.4321}}}},
        }), encoding="utf-8")
        _commit(v2_repo, "history only v2")
        with self.assertRaises(ReplayRefused) as caught:
            _extract_books(v2_repo, later)
        self.assertIn("v2", str(caught.exception))
        _no_money(str(caught.exception))

        desk_repo = root / "Solana-Desk"
        _init(desk_repo)
        case_v2 = desk_repo / "V2"
        case_v2.mkdir()
        (case_v2 / "positions.json").write_text(json.dumps({"cash": 4.25, "pnl": 98765.4321}), encoding="utf-8")
        _commit(desk_repo, "case variant desk")
        with self.assertRaises(ReplayRefused) as caught:
            _extract_books(desk_repo, later)
        text = str(caught.exception)
        self.assertTrue("solana-desk" in text or "v2" in text)
        _no_money(text)

        plain = root / "plain"
        _init(plain)
        hidden = plain / "Solana-Desk" / "V2"
        hidden.mkdir(parents=True)
        (hidden / "paper.json").write_text(json.dumps({
            "schema_version": 2, "open": [{"pnl": 98765.4321}], "closed": [], "cash": 4.25,
        }), encoding="utf-8")
        _commit(plain, "case v2 inside")
        (hidden / "paper.json").unlink()
        _commit(plain, "removed from worktree")
        with self.assertRaises(ReplayRefused) as caught:
            _extract_books(plain, later)
        self.assertIn("v2", str(caught.exception))
        _no_money(str(caught.exception))

    def test_only_the_exact_desk_book_paths_are_read(self):
        repo = self._dir() / "repo"
        _init(repo)
        _write_books(repo, 1_700_000_000, 1, 0, 1, "2026-11-26T00:00:00Z")
        other = {
            "schema_version": 2,
            "generated_at": "2099-01-01T00:00:00Z",
            "open": [{} for _ in range(9)],
            "closed": [],
            "books": {"F": {"open": 9, "closed": 9, "fills_today": 9}},
        }
        for rel in ("nft/paper.json", "solada/paper.json", "solada/pumpfun/paper.json", "Solana-Desk/paper.json"):
            path = repo / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(other), encoding="utf-8")
        _commit(repo, "extra books")
        report = _extract_books(repo, datetime(2026, 11, 25, 15, 0, 0, tzinfo=timezone.utc))
        self.assertEqual(len(report["lines"]), 1)
        line = report["lines"][0]
        self.assertEqual(line["sources"], ["solana-desk/paper.json", "solana-desk/positions.json"])
        self.assertEqual(line["paper"]["open_n"], 1)
        self.assertEqual(line["paper"]["generated_at"], "2026-11-26T00:00:00Z")
        self.assertEqual(line["positions"]["books"]["F"]["open_n"], 1)
        blob = json.dumps(report)
        self.assertNotIn("2099-01-01", blob)
        self.assertNotIn("nft/paper.json", blob)
        _no_money(blob)

    def test_literal_cutoff_symlink_and_lst_repo(self):
        repo = self._success_repo()
        before = datetime(2026, 11, 25, 14, 59, 59, tzinfo=timezone.utc)
        at = datetime(2026, 11, 25, 15, 0, 0, tzinfo=timezone.utc)
        after = datetime(2026, 11, 25, 15, 0, 1, tzinfo=timezone.utc)
        with self.assertRaises(ReplayRefused) as caught:
            _extract_books(repo, before)
        self.assertIn("cutoff", str(caught.exception))
        self.assertEqual(len(_extract_books(repo, at)["lines"]), 2)
        self.assertEqual(len(_extract_books(repo, after)["lines"]), 2)
        self.assertEqual(_extract_books(repo, after)["cutoff"], "2026-11-25T15:00:00Z")

        with patch.dict(os.environ, {"GIT_DIR": "/tmp/not-a-git-dir", "GIT_WORK_TREE": "/tmp/not-a-work-tree"}):
            poisoned = _extract_books(repo, after)
        self.assertEqual(len(poisoned["lines"]), 2)

        lst = self._dir() / "lst-count-data"
        _init(lst)
        (lst / "status.json").write_text("{}\n", encoding="utf-8")
        _commit(lst, "lst repo")
        with self.assertRaises(ReplayRefused) as caught:
            _extract_books(lst, after)
        self.assertIn("lst-count-data", str(caught.exception))

        root = self._dir()
        outside = root / "outside" / "solana-desk" / "v2"
        outside.mkdir(parents=True)
        (outside / "paper.json").write_text(json.dumps({"cash": 4.25, "open": []}), encoding="utf-8")
        linked = root / "linked"
        _init(linked)
        desk = linked / "solana-desk"
        desk.mkdir()
        (desk / "paper.json").symlink_to(Path("..") / ".." / "outside" / "solana-desk" / "v2" / "paper.json")
        _commit(linked, "relative symlink")
        with self.assertRaises(ReplayRefused) as caught:
            _extract_books(linked, after)
        text = str(caught.exception)
        self.assertIn("v2", text)
        _no_money(text)


if __name__ == "__main__":
    unittest.main()
