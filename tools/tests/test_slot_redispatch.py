"""48-slot coverage and same-slot re-dispatch. Synthetic files only. No network."""

import json
import subprocess
import unittest
from datetime import datetime, timezone
from io import StringIO
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from tools.collector_audit import clean_day, coverage_for_path, main, slot_coverage
from tools.replay.load import ReplayRefused
from tools.slot_redispatch import (
    EXPECTED_SLOT_IDS,
    SLOT_DENOMINATOR,
    _exit_for,
    attempt_message,
    conclusion_allowed,
    decide,
    execute,
    guard_command,
    main as redispatch_main,
    push_desk_data,
    scan_env,
    scan_message,
    slot_from_epoch,
    slot_start,
)

ROOT = Path(__file__).resolve().parents[2]
DAY = "20261210"
START = int(datetime(2026, 12, 10, 7, 30, tzinfo=timezone.utc).timestamp())


def _line(row: dict) -> str:
    return json.dumps(row)


class Coverage(unittest.TestCase):
    def _dir(self) -> Path:
        import tempfile
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return Path(tmp.name)

    def test_denominator_is_48_when_slots_and_ext_rows_disagree(self):
        self.assertEqual(len(EXPECTED_SLOT_IDS), 48)
        self.assertEqual(SLOT_DENOMINATOR, 48)
        self.assertEqual(EXPECTED_SLOT_IDS[0], "0000")
        self.assertEqual(EXPECTED_SLOT_IDS[-1], "2330")
        self.assertNotIn("0015", EXPECTED_SLOT_IDS)
        root = self._dir()
        desk = root / "solana-desk"
        desk.mkdir()
        rows = []
        for hhmm in list(EXPECTED_SLOT_IDS[:46]) * 3:
            rows.append({
                "scheduled_utc": f"2026-12-10T{hhmm[:2]}:{hhmm[2:]}:00Z",
                "started_utc": f"2026-12-10T{hhmm[:2]}:{hhmm[2:]}:05Z",
                "delay_s": 5,
                "run_id": f"{DAY}T{hhmm}",
                "mode": "scan",
            })
        (desk / "scan_timing.jsonl").write_text("\n".join(_line(row) for row in rows) + "\n", encoding="utf-8")
        ext = root / "solana-desk" / "v2"
        ext.mkdir()
        ext_rows = [
            {"type": "ext_run", "scan_id": f"ext{n}", "t_s": START, "b2_read": 1, "b3_read": 1, "cap_left": 1}
            for n in range(3)
        ]
        (ext / f"ext-run-{DAY}.jsonl").write_text("\n".join(_line(row) for row in ext_rows) + "\n", encoding="utf-8")
        report = coverage_for_path(root, DAY)
        self.assertEqual(report["denominator"], 48)
        self.assertEqual(report["expected"], 48)
        self.assertEqual(len(report["slots"]), 48)
        self.assertEqual(report["present"], 46)
        self.assertEqual(report["missing"], 2)
        self.assertEqual(report["redispatched"], 0)
        self.assertEqual(
            report["present"] + report["missing"] + report["redispatched"] + report["v2_dropped"],
            48,
        )
        self.assertEqual(report["recovered_cap"], 2)
        self.assertIs(report["recovered_cap_counting_only"], True)
        missing = [item["id"] for item in report["slots"] if item["status"] == "missing"]
        self.assertEqual(missing, ["2300", "2330"])
        self.assertNotEqual(report["denominator"], 3)
        self.assertNotEqual(report["denominator"], len(rows))
        bare = slot_coverage(DAY, rows[:10])
        self.assertEqual(bare["denominator"], 48)
        self.assertEqual(bare["missing"], 48 - len({row["run_id"][-4:] for row in rows[:10]}))

    def test_clean_day_line_uses_48_and_does_not_change_the_verdict(self):
        root = self._dir()
        report = clean_day(root, DAY)
        self.assertEqual(report["coverage"]["denominator"], 48)
        self.assertEqual(report["coverage"]["missing"], 48)
        self.assertIn("48", report["coverage"]["line"])
        self.assertNotIn("coverage", report["items"])
        self.assertNotEqual(report["verdict"], "FAIL")
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["coverage", "--date", "2026-12-10", "--data-root", str(root)])
        self.assertEqual(code, 0, err.getvalue())
        body = json.loads(out.getvalue())
        self.assertEqual(body["denominator"], 48)
        self.assertEqual([item["id"] for item in body["slots"]], list(EXPECTED_SLOT_IDS))

    def test_redispatch_is_flagged_and_a_bare_attempt_stays_missing(self):
        root = self._dir()
        desk = root / "solana-desk"
        desk.mkdir()
        (desk / "scan_timing.jsonl").write_text(_line({
            "scheduled_utc": "2026-12-10T07:30:00Z",
            "started_utc": "2026-12-10T07:31:00Z",
            "delay_s": 60,
            "run_id": f"{DAY}T0730",
            "mode": "scan",
            "redispatch": True,
        }) + "\n" + _line({
            "scheduled_utc": "2026-12-10T08:00:00Z",
            "started_utc": "2026-12-10T08:00:04Z",
            "delay_s": 4,
            "run_id": f"{DAY}T0800",
            "mode": "fill",
        }) + "\n", encoding="utf-8")
        (desk / "slot_redispatch.json").write_text(json.dumps({
            "attempts": [f"{DAY}T0730", f"{DAY}T1900"],
            "redispatches": [f"{DAY}T0730"],
        }), encoding="utf-8")
        report = coverage_for_path(root, DAY)
        by_id = {item["id"]: item["status"] for item in report["slots"]}
        self.assertEqual(by_id["0730"], "re-dispatched")
        self.assertEqual(by_id["0800"], "present")
        self.assertEqual(by_id["1900"], "missing")
        self.assertEqual(report["redispatched"], 1)
        self.assertEqual(report["present"], 1)
        self.assertEqual(report["missing"], 46)
        self.assertEqual(report["denominator"], 48)
        self.assertIn("re-dispatched", report["line"])

    def test_does_not_open_lst_captures(self):
        root = self._dir()
        nested = root / "lst-count-data"
        nested.mkdir()
        (nested / "captures.jsonl").write_text(_line({"onset": 12.5, "d_bps": 77.7}) + "\n", encoding="utf-8")
        desk = root / "solana-desk"
        desk.mkdir()
        (desk / "captures.jsonl").write_text(_line({"onset": 12.5, "d_bps": 77.7}) + "\n", encoding="utf-8")
        (desk / "state.json").write_text(json.dumps({
            "day": "2026-12-10",
            "slots": [f"{DAY}T0000"],
            "onset": 12.5,
        }), encoding="utf-8")
        report = coverage_for_path(root, DAY)
        blob = json.dumps(report)
        self.assertNotIn("12.5", blob)
        self.assertNotIn("77.7", blob)
        self.assertEqual(report["denominator"], 48)
        self.assertEqual(report["present"], 0)
        with self.assertRaises(ReplayRefused) as caught:
            coverage_for_path(nested, DAY)
        self.assertNotIn("12.5", str(caught.exception))
        self.assertNotIn("77.7", str(caught.exception))


class Redispatch(unittest.TestCase):
    def _repo(self) -> Path:
        import tempfile
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        subprocess.check_call(["git", "init", "-q"], cwd=root)
        subprocess.check_call(["git", "config", "user.email", "desk@example.com"], cwd=root)
        subprocess.check_call(["git", "config", "user.name", "desk"], cwd=root)
        return root

    def _write_slot(self, root: Path, start: int) -> str:
        day, hhmm, _slot = slot_from_epoch(start)
        run_id = f"{day}T{hhmm}"
        desk = root / "solana-desk"
        desk.mkdir(parents=True, exist_ok=True)
        state_path = desk / "state.json"
        if state_path.is_file():
            state = json.loads(state_path.read_text(encoding="utf-8"))
        else:
            state = {"day": "2026-12-10", "slots": []}
        if run_id not in state["slots"]:
            state["slots"].append(run_id)
        state_path.write_text(json.dumps(state), encoding="utf-8")
        line = {
            "scheduled_utc": f"2026-12-10T{hhmm[:2]}:{hhmm[2:]}:00Z",
            "started_utc": f"2026-12-10T{hhmm[:2]}:{hhmm[2:]}:30Z",
            "delay_s": 30,
            "run_id": run_id,
            "mode": "scan",
        }
        with (desk / "scan_timing.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(line) + "\n")
        v2 = desk / "v2"
        v2.mkdir(exist_ok=True)
        manifest = v2 / f"manifest-{day}.jsonl"
        with manifest.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"type": "scan", "t_s": int(start), "run_id": run_id}) + "\n")
        return run_id

    def test_late_original_is_not_written_twice(self):
        root = self._dir_plain()
        run_id = self._write_slot(root, START)
        calls = []

        def scan(_root, _epoch):
            calls.append("scan")
            return 0

        action = execute(
            data_root=root, now=START + 90, day=DAY, hhmm="0730", event_name="workflow_dispatch",
            guard_fn=lambda: True, scan_fn=scan, push=False,
        )
        self.assertEqual(action, "skip-present")
        self.assertEqual(calls, [])
        state = json.loads((root / "solana-desk" / "state.json").read_text(encoding="utf-8"))
        self.assertEqual(state["slots"], [run_id])
        self.assertEqual((root / "solana-desk" / "scan_timing.jsonl").read_text(encoding="utf-8").count("\n"), 1)
        self.assertNotIn("redispatch", (root / "solana-desk" / "scan_timing.jsonl").read_text(encoding="utf-8"))

    def test_late_original_during_the_follow_up_is_not_marked(self):
        root = self._repo()
        calls = []

        def scan(data, epoch):
            calls.append("scan")
            self._write_slot(data, epoch)
            subprocess.check_call(["git", "add", "-A"], cwd=data)
            subprocess.check_call(
                ["git", "commit", "-q", "-m", scan_message(DAY, "0730")],
                cwd=data,
            )
            return 0

        action = execute(
            data_root=root, now=START + 90, day=DAY, hhmm="0730", event_name="workflow_dispatch",
            guard_fn=lambda: True, scan_fn=scan, push=False,
        )
        self.assertEqual(calls, ["scan"])
        self.assertNotEqual(action, "committed")
        timing = (root / "solana-desk" / "scan_timing.jsonl").read_text(encoding="utf-8")
        self.assertEqual(timing.count("\n"), 1)
        self.assertNotIn("redispatch", timing)
        report = coverage_for_path(root, DAY)
        by_id = {item["id"]: item["status"] for item in report["slots"]}
        self.assertEqual(by_id["0730"], "present")
        self.assertEqual(report["redispatched"], 0)
        self.assertEqual(report["denominator"], 48)

    def test_window_end_does_not_run_or_record_an_attempt(self):
        root = self._dir_plain()
        calls = []
        action = execute(
            data_root=root, now=START + 1800, day=DAY, hhmm="0730", event_name="workflow_dispatch",
            guard_fn=lambda: calls.append("guard") or True,
            scan_fn=lambda *_args: calls.append("scan") or 0,
            push=False,
        )
        self.assertEqual(action, "skip-window")
        self.assertEqual(decide(
            day=DAY, hhmm="0730", now=START + 1800, present=False, attempted=False, event_name="workflow_dispatch",
        ), "skip-window")
        self.assertEqual(calls, [])
        self.assertFalse((root / "solana-desk" / "slot_redispatch.json").exists())
        self.assertIsNone(slot_start(DAY, "0731"))
        self.assertTrue(START <= START + 1799 < START + 1800)

    def test_guard_failure_stays_missing_and_is_not_retried(self):
        root = self._repo()
        calls = {"guard": 0, "scan": 0, "push": 0}
        import tools.slot_redispatch as mod
        original = mod.push_desk_data

        def push(repo, **_kwargs):
            calls["push"] += 1
            return "pushed"

        mod.push_desk_data = push
        self.addCleanup(setattr, mod, "push_desk_data", original)

        def guard():
            calls["guard"] += 1
            return calls["guard"] == 1

        def scan(data, epoch):
            calls["scan"] += 1
            self._write_slot(data, epoch)
            return 0

        action = execute(
            data_root=root, now=START + 90, day=DAY, hhmm="0730", event_name="workflow_dispatch",
            guard_fn=guard, scan_fn=scan, push=True,
        )
        self.assertEqual(action, "abort-guard")
        self.assertEqual(calls["scan"], 1)
        self.assertGreaterEqual(calls["guard"], 2)
        self.assertEqual(calls["push"], 1)
        subjects = subprocess.check_output(["git", "log", "--format=%s"], cwd=root, text=True)
        self.assertIn(attempt_message(DAY, "0730"), subjects)
        self.assertNotIn("desk scan", subjects)
        self.assertFalse(attempt_message(DAY, "0730").startswith("desk scan"))
        report = coverage_for_path(root, DAY)
        self.assertEqual(report["denominator"], 48)
        self.assertEqual(report["missing"], 48)
        self.assertEqual(report["redispatched"], 0)
        by_id = {item["id"]: item["status"] for item in report["slots"]}
        self.assertEqual(by_id["0730"], "missing")
        again = execute(
            data_root=root, now=START + 120, day=DAY, hhmm="0730", event_name="workflow_dispatch",
            guard_fn=guard, scan_fn=scan, push=True,
        )
        self.assertEqual(again, "skip-once")
        self.assertEqual(calls["scan"], 1)
        self.assertEqual(calls["push"], 1)

    def test_a_committed_redispatch_is_flagged_once(self):
        root = self._repo()
        calls = {"scan": 0}

        def scan(data, epoch):
            calls["scan"] += 1
            self._write_slot(data, epoch)
            return 0

        action = execute(
            data_root=root, now=START + 90, day=DAY, hhmm="0730", event_name="workflow_dispatch",
            guard_fn=lambda: True, scan_fn=scan, push=False,
        )
        self.assertEqual(action, "committed")
        report = coverage_for_path(root, DAY)
        by_id = {item["id"]: item["status"] for item in report["slots"]}
        self.assertEqual(by_id["0730"], "re-dispatched")
        self.assertEqual(report["redispatched"], 1)
        self.assertEqual(report["present"], 0)
        self.assertEqual(report["missing"], 47)
        self.assertEqual(report["denominator"], 48)
        self.assertIn("re-dispatched", report["line"])
        timing = (root / "solana-desk" / "scan_timing.jsonl").read_text(encoding="utf-8")
        self.assertEqual(timing.count("\n"), 1)
        self.assertIs(json.loads(timing)["redispatch"], True)
        again = execute(
            data_root=root, now=START + 120, day=DAY, hhmm="0730", event_name="workflow_dispatch",
            guard_fn=lambda: True, scan_fn=scan, push=False,
        )
        self.assertEqual(again, "skip-present")
        self.assertEqual(calls["scan"], 1)
        self.assertEqual(
            (root / "solana-desk" / "scan_timing.jsonl").read_text(encoding="utf-8").count("\n"),
            1,
        )

    def _dir_plain(self) -> Path:
        import tempfile
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return Path(tmp.name)

    def test_guard_command_matches_the_scan_job_and_the_workflow_has_no_cron(self):
        self.assertEqual(
            guard_command("/work/scripts/privacy-guard.sh", "/work/data"),
            ["bash", "/work/scripts/privacy-guard.sh", "--root", "/work/data"],
        )
        scan = (ROOT / ".github" / "workflows" / "solana-desk-scan.yml").read_text(encoding="utf-8")
        follow = (ROOT / ".github" / "workflows" / "solana-desk-redispatch.yml").read_text(encoding="utf-8")
        needle = "SOLANA_DESK_COLLECT_EXT: ${{ vars.SOLANA_DESK_COLLECT_EXT || '0' }}"
        self.assertEqual(scan.count(needle), 1)
        self.assertIn('cron: "*/30 * * * *"', scan)
        self.assertIn(needle, follow)
        self.assertNotIn("cron:", follow)
        self.assertIn("workflow_run:", follow)
        self.assertIn("solana-desk-scan.yml", follow)
        self.assertIn("privacy-guard.sh", follow)
        self.assertNotIn("|| true", follow)
        self.assertIn("--push", follow)
        self.assertNotIn("schedule:", follow.split("on:", 1)[1].split("permissions:", 1)[0])
        self.assertIn('workflows: ["Solana desk scan"]', follow)
        self.assertNotIn('workflows: ["solana-desk-scan.yml"]', follow)
        run_script = follow.split("run: |", 1)[1]
        self.assertNotIn("${{", run_script)
        self.assertIn("REDISPATCH_STARTED:", follow)
        self.assertIn("REDISPATCH_EVENT:", follow)
        job_if = follow.split("if: >-", 1)[1].split("runs-on:", 1)[0]
        for event in ("schedule", "workflow_dispatch", "repository_dispatch"):
            self.assertIn(event, job_if)
        for conclusion in ("failure", "timed_out", "startup_failure"):
            self.assertIn(conclusion, job_if)
        self.assertNotIn("cancelled", job_if)
        self.assertIn("cancelled is excluded", follow)
        self.assertIn("actions/cache/restore@v4", follow)
        self.assertNotIn("actions/cache/save", follow)
        self.assertIn("does not run the rugger", follow)
        self.assertIn("data health alert", follow)
        self.assertIn("counting-only", follow)

    def test_dispatch_events_and_startup_failure_are_accepted(self):
        for event in ("schedule", "workflow_dispatch", "repository_dispatch"):
            self.assertEqual(decide(
                day=DAY, hhmm="0730", now=START + 90, present=False, attempted=False, event_name=event,
            ), "run")
        self.assertEqual(decide(
            day=DAY, hhmm="0730", now=START + 90, present=False, attempted=False, event_name="pull_request",
        ), "skip-event")
        self.assertTrue(conclusion_allowed("failure"))
        self.assertTrue(conclusion_allowed("timed_out"))
        self.assertTrue(conclusion_allowed("startup_failure"))
        self.assertFalse(conclusion_allowed("cancelled"))
        self.assertFalse(conclusion_allowed("success"))
        err = StringIO()
        with redirect_stderr(err):
            action = decide(
                day=DAY, hhmm="0730", now=START + 20 * 60, present=False, attempted=False,
                event_name="workflow_dispatch",
            )
        self.assertEqual(action, "skip-late")
        self.assertEqual(err.getvalue(), "")
        root = self._dir_plain()
        calls = []
        err = StringIO()
        with redirect_stderr(err):
            late = execute(
                data_root=root, now=START + 20 * 60, day=DAY, hhmm="0730",
                event_name="workflow_dispatch",
                guard_fn=lambda: calls.append("guard") or True,
                scan_fn=lambda *_a: calls.append("scan") or 0,
                push=False,
            )
        self.assertEqual(late, "skip-late")
        self.assertEqual(calls, [])
        self.assertIn("::warning::", err.getvalue())

    def test_skip_emits_a_warning(self):
        root = self._dir_plain()
        err = StringIO()
        with redirect_stderr(err):
            action = execute(
                data_root=root, now=START + 1800, day=DAY, hhmm="0730",
                event_name="workflow_dispatch", guard_fn=lambda: True,
                scan_fn=lambda *_a: 0, push=False,
            )
        self.assertEqual(action, "skip-window")
        self.assertIn("::warning::", err.getvalue())

    def test_deadline_blocks_the_commit_and_the_push(self):
        root = self._repo()
        clock = {"t": START + 90}
        pushes = []

        def now_fn():
            return clock["t"]

        def push(repo, **kwargs):
            pushes.append(kwargs.get("rebase"))
            return "pushed"

        def scan(data, epoch):
            clock["t"] = START + 29 * 60
            self._write_slot(data, epoch)
            return 0

        import tools.slot_redispatch as mod
        original = mod.push_desk_data
        mod.push_desk_data = push
        self.addCleanup(setattr, mod, "push_desk_data", original)
        err = StringIO()
        with redirect_stderr(err):
            action = execute(
                data_root=root, now=START + 90, now_fn=now_fn, day=DAY, hhmm="0730",
                event_name="workflow_dispatch", guard_fn=lambda: True, scan_fn=scan, push=True,
            )
        self.assertEqual(action, "abort-deadline")
        self.assertEqual(_exit_for(action), 1)
        self.assertEqual(pushes, [True])
        subjects = subprocess.check_output(["git", "log", "--format=%s"], cwd=root, text=True)
        self.assertNotIn("desk scan", subjects)
        self.assertIn("::warning::", err.getvalue())
        self.assertIn("no push", err.getvalue())

    def test_v2_drop_exits_and_is_not_recovered(self):
        root = self._repo()
        calls = {"guard": 0}

        def guard():
            calls["guard"] += 1
            # 1 is the attempt. 2 is the v2 guard, before the v6.5 commit.
            return calls["guard"] != 2

        def scan(data, epoch):
            self._write_slot(data, epoch)
            return 0

        err = StringIO()
        with redirect_stderr(err):
            action = execute(
                data_root=root, now=START + 90, day=DAY, hhmm="0730",
                event_name="workflow_dispatch", guard_fn=guard, scan_fn=scan, push=False,
            )
        self.assertEqual(action, "v2-dropped")
        self.assertEqual(_exit_for(action), 1)
        self.assertIn("::warning::", err.getvalue())
        report = coverage_for_path(root, DAY)
        by_id = {item["id"]: item["status"] for item in report["slots"]}
        self.assertEqual(by_id["0730"], "v2_dropped")
        self.assertEqual(report["v2_dropped"], 1)
        self.assertEqual(report["redispatched"], 0)
        self.assertEqual(report["recovered"], 0)
        self.assertEqual(
            report["present"] + report["missing"] + report["redispatched"] + report["v2_dropped"],
            48,
        )
        note = json.loads((root / "solana-desk" / "slot_redispatch.json").read_text(encoding="utf-8"))
        self.assertIn(f"{DAY}T0730", note["v2_dropped"])
        subjects = subprocess.check_output(["git", "log", "--format=%s"], cwd=root, text=True).splitlines()
        scan_subjects = [line for line in subjects if line.startswith("desk scan ")]
        self.assertEqual(scan_subjects, [scan_message(DAY, "0730")])
        committed = subprocess.check_output(
            ["git", "show", "HEAD:solana-desk/slot_redispatch.json"], cwd=root, text=True,
        )
        self.assertIn(f"{DAY}T0730", json.loads(committed)["v2_dropped"])

    def test_moved_desk_data_aborts_without_a_push(self):
        root = self._repo()
        tip = {"sha": "aaa"}
        pushes = []

        def fake_sha(_repo):
            return tip["sha"]

        def push(repo, **kwargs):
            pushes.append(kwargs.get("rebase"))
            return "pushed"

        def scan(data, epoch):
            tip["sha"] = "bbb"
            self._write_slot(data, epoch)
            return 0

        import tools.slot_redispatch as mod
        originals = (mod.origin_sha, mod.push_desk_data)
        mod.origin_sha = fake_sha
        mod.push_desk_data = push
        self.addCleanup(setattr, mod, "origin_sha", originals[0])
        self.addCleanup(setattr, mod, "push_desk_data", originals[1])
        err = StringIO()
        with redirect_stderr(err):
            action = execute(
                data_root=root, now=START + 90, day=DAY, hhmm="0730",
                event_name="repository_dispatch", guard_fn=lambda: True, scan_fn=scan, push=True,
            )
        self.assertEqual(action, "abort-moved")
        self.assertEqual(_exit_for(action), 1)
        self.assertEqual(pushes, [True])
        subjects = subprocess.check_output(["git", "log", "--format=%s"], cwd=root, text=True)
        self.assertNotIn("desk scan", subjects)
        self.assertIn("no push", err.getvalue())
        self.assertIn("::warning::", err.getvalue())

    def test_pre_scan_push_backs_off_and_a_later_push_does_not(self):
        import tools.slot_redispatch as mod
        sleeps = []
        calls = []

        def fake_git(_repo, *args):
            calls.append(args)
            class Result:
                returncode = 0
                stdout = ""
                stderr = ""
            if args and args[0] == "push":
                Result.returncode = 0 if sum(1 for item in calls if item and item[0] == "push") >= 2 else 1
            return Result()

        original = mod._git
        mod._git = fake_git
        self.addCleanup(setattr, mod, "_git", original)
        self.assertEqual(
            push_desk_data(Path("."), rebase=True, sleep_fn=sleeps.append, guard_fn=lambda: True),
            "pushed",
        )
        self.assertEqual(sleeps, [2])
        calls.clear()
        sleeps.clear()
        self.assertEqual(
            push_desk_data(Path("."), rebase=False, sleep_fn=sleeps.append, guard_fn=lambda: True),
            "failed",
        )
        self.assertEqual(sleeps, [])
        self.assertFalse(any(item and item[0] == "pull" for item in calls))

    def test_retry_reruns_the_guard_and_a_failed_guard_does_not_push(self):
        import tools.slot_redispatch as mod
        calls = []
        guards = []

        def fake_git(_repo, *args):
            calls.append(args)
            class Result:
                returncode = 0
                stdout = ""
                stderr = ""
            if args and args[0] == "push":
                Result.returncode = 1
            return Result()

        def guard():
            guards.append(len(calls))
            return len(guards) == 1

        original = mod._git
        mod._git = fake_git
        self.addCleanup(setattr, mod, "_git", original)
        self.assertEqual(
            push_desk_data(Path("."), rebase=True, sleep_fn=lambda _s: None, guard_fn=guard),
            "abort-guard",
        )
        self.assertEqual(len(guards), 2)
        self.assertEqual(sum(1 for item in calls if item and item[0] == "push"), 1)
        self.assertTrue(any(item and item[0] == "pull" for item in calls))

    def test_scan_env_strips_guard_secrets_and_cap_is_a_count(self):
        env = scan_env({
            "SIGHTLINE_PRIVATE_TOKEN": "secret-token",
            "PRIVACY_IDENTITY_HASHES": "secret-hash",
            "PRIVACY_GUARD_PATTERNS": "keep",
            "JUPITER_API_KEY": "keep-key",
        }, START)
        self.assertNotIn("SIGHTLINE_PRIVATE_TOKEN", env)
        self.assertNotIn("PRIVACY_IDENTITY_HASHES", env)
        self.assertEqual(env["PRIVACY_GUARD_PATTERNS"], "keep")
        self.assertEqual(env["SOLANA_DESK_SLOT_EPOCH"], str(START))
        self.assertNotIn("secret-token", json.dumps(env))
        rows = []
        for hhmm in ("0000", "0030", "0100"):
            rows.append({
                "run_id": f"{DAY}T{hhmm}",
                "redispatch": True,
                "scheduled_utc": f"2026-12-10T{hhmm[:2]}:{hhmm[2:]}:00Z",
            })
        report = slot_coverage(DAY, rows, v2_dropped=[f"{DAY}T0730"])
        self.assertEqual(report["recovered"], 3)
        self.assertEqual(report["recovered_cap"], 2)
        self.assertIs(report["recovered_cap_counting_only"], True)
        self.assertIs(report["recovered_over_cap"], True)
        self.assertEqual(report["v2_dropped"], 0)
        marked = slot_coverage(
            DAY,
            [{"run_id": f"{DAY}T0730", "redispatch": True}],
            marked=[f"{DAY}T0730"],
            v2_dropped=[f"{DAY}T0730"],
        )
        by_id = {item["id"]: item["status"] for item in marked["slots"]}
        self.assertEqual(by_id["0730"], "v2_dropped")
        self.assertEqual(marked["recovered"], 0)
        self.assertEqual(marked["redispatched"], 0)
        text = (ROOT / "tools" / "collector_dictionary.md").read_text(encoding="utf-8")
        self.assertIn("counting-only", text)
        self.assertIn("does not stop at 2", text)

    def test_failed_v2_mark_push_does_not_leave_a_redispatch(self):
        root = self._repo()
        calls = {"guard": 0, "push": 0}

        def guard():
            calls["guard"] += 1
            return calls["guard"] != 2

        def push(repo, **_kwargs):
            calls["push"] += 1
            if calls["push"] == 1:
                return "pushed"
            return "failed"

        def scan(data, epoch):
            self._write_slot(data, epoch)
            return 0

        import tools.slot_redispatch as mod
        original = mod.push_desk_data
        mod.push_desk_data = push
        self.addCleanup(setattr, mod, "push_desk_data", original)
        err = StringIO()
        with redirect_stderr(err):
            action = execute(
                data_root=root, now=START + 90, day=DAY, hhmm="0730",
                event_name="workflow_dispatch", guard_fn=guard, scan_fn=scan, push=True,
            )
        self.assertEqual(action, "abort-moved")
        self.assertEqual(_exit_for(action), 1)
        report = coverage_for_path(root, DAY)
        by_id = {item["id"]: item["status"] for item in report["slots"]}
        self.assertEqual(by_id["0730"], "missing")
        self.assertNotEqual(by_id["0730"], "re-dispatched")
        self.assertEqual(report["recovered"], 0)
        subjects = subprocess.check_output(["git", "log", "--format=%s"], cwd=root, text=True)
        self.assertNotIn("desk scan", subjects)
        self.assertIn("::warning::", err.getvalue())

    def test_main_deadline_pushes_nothing_to_a_bare_origin(self):
        import os
        import tempfile
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        bare = base / "origin.git"
        data = base / "data"
        code = base / "code"
        subprocess.check_call(["git", "init", "--bare", "-q", str(bare)])
        subprocess.check_call(["git", "init", "-q", str(data)])
        subprocess.check_call(["git", "config", "user.email", "desk@example.com"], cwd=data)
        subprocess.check_call(["git", "config", "user.name", "desk"], cwd=data)
        (data / "solana-desk").mkdir()
        (data / "solana-desk" / "keep.txt").write_text("slot\n", encoding="utf-8")
        subprocess.check_call(["git", "add", "-A"], cwd=data)
        subprocess.check_call(["git", "commit", "-q", "-m", "init"], cwd=data)
        subprocess.check_call(["git", "branch", "-M", "desk-data"], cwd=data)
        subprocess.check_call(["git", "remote", "add", "origin", str(bare)], cwd=data)
        subprocess.check_call(["git", "push", "-q", "origin", "HEAD:desk-data"], cwd=data)
        before = subprocess.check_output(
            ["git", "--git-dir", str(bare), "rev-parse", "desk-data"], text=True,
        ).strip()
        guard = base / "guard.sh"
        guard.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        os.chmod(guard, 0o755)
        code.mkdir()
        clock = {"t": START + 90}
        scanned = {"n": 0}

        def now_fn():
            return clock["t"]

        def fake_scan(_code_root, data_root, _mode, slot_epoch):
            scanned["n"] += 1
            clock["t"] = START + 29 * 60
            self._write_slot(Path(data_root), slot_epoch)
            return 0

        import tools.slot_redispatch as mod
        original = mod.invoke_scan
        mod.invoke_scan = fake_scan
        self.addCleanup(setattr, mod, "invoke_scan", original)
        err, out = StringIO(), StringIO()
        with redirect_stderr(err), redirect_stdout(out):
            code_rc = redispatch_main(
                [
                    "run",
                    "--data-root", str(data),
                    "--code-root", str(code),
                    "--started", "2026-12-10T07:30:00Z",
                    "--event-name", "workflow_dispatch",
                    "--guard-script", str(guard),
                    "--mode", "scan",
                    "--push",
                ],
                now_fn=now_fn,
            )
        self.assertEqual(code_rc, 1, err.getvalue())
        self.assertIn("abort-deadline", out.getvalue())
        self.assertEqual(scanned["n"], 1)
        self.assertIn("::warning::", err.getvalue())
        bare_log = subprocess.check_output(
            ["git", "--git-dir", str(bare), "log", "desk-data", "--format=%s"],
            text=True,
        )
        self.assertNotIn("desk scan", bare_log)
        timing = subprocess.run(
            ["git", "--git-dir", str(bare), "cat-file", "-e", "desk-data:solana-desk/scan_timing.jsonl"],
            capture_output=True, text=True,
        )
        self.assertNotEqual(timing.returncode, 0)
        after = subprocess.check_output(
            ["git", "--git-dir", str(bare), "rev-parse", "desk-data"], text=True,
        ).strip()
        # The in-window attempt may be recorded. The deadline must not push the scan.
        if after != before:
            tip = subprocess.check_output(
                ["git", "--git-dir", str(bare), "log", "-1", "--format=%s", "desk-data"],
                text=True,
            )
            self.assertNotIn("desk scan", tip)
            self.assertIn("slot redispatch attempt", tip)


if __name__ == "__main__":
    unittest.main()
