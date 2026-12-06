"""Heartbeat rules. Fake run histories only. No network."""

import json
import os
import re
import subprocess
import sys
import unittest
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import heartbeat

NOW = datetime(2026, 11, 11, 12, 0, tzinfo=timezone.utc)
DESK = ".github/workflows/solana-desk-scan.yml"
RACES = ".github/workflows/races.yml"
UA = ".github/workflows/ua-f1.yml"


def at(delta):
    return (NOW + delta).strftime("%Y-%m-%dT%H:%M:%SZ")


def run(minutes, conclusion="success", event="schedule", head_branch=None, attempt=None):
    row = {"at": at(timedelta(minutes=minutes)), "conclusion": conclusion, "event": event}
    if head_branch is not None:
        row["head_branch"] = head_branch
    if attempt is not None:
        row["run_attempt"] = attempt
    return row


def spec(path, name, crons, branch=None):
    return {"file": path, "name": name, "crons": list(crons), "data_branch": branch}


def health(workflows, runs, commits=None, main_age=timedelta(hours=-1), **extra):
    return heartbeat.build_health(
        workflows, runs, commits or {}, NOW, main_commit_at=NOW + main_age, **extra,
    )


class Cron(unittest.TestCase):
    def test_half_hour_and_three_hour_slots(self):
        half = heartbeat.recent_slots(["*/30 * * * *"], NOW, 2)
        self.assertEqual(half[0], datetime(2026, 11, 11, 12, 0, tzinfo=timezone.utc))
        self.assertEqual(half[1], datetime(2026, 11, 11, 11, 30, tzinfo=timezone.utc))
        three = heartbeat.recent_slots(["7 */3 * * *"], NOW, 1)
        self.assertEqual(three[0], datetime(2026, 11, 11, 9, 7, tzinfo=timezone.utc))

    def test_expected_interval_is_the_longest_quiet_stretch(self):
        self.assertEqual(heartbeat.interval_minutes(("*/30 * * * *",)), 30)
        self.assertEqual(heartbeat.interval_minutes(("12,42 * * * *",)), 30)
        self.assertEqual(heartbeat.interval_minutes(("7 */3 * * *",)), 180)
        self.assertEqual(heartbeat.interval_minutes(("40 0 * * *",)), 24 * 60)
        weekly = ("0 1 * * 1", "0 0 1 * *", "23 0 1 * *", "23 3 1 * *")
        self.assertEqual(heartbeat.interval_minutes(weekly), 7 * 24 * 60)

    def test_grace_grows_with_the_interval(self):
        self.assertEqual(heartbeat.grace_minutes(30), 15)
        self.assertEqual(heartbeat.grace_minutes(180), 45)
        self.assertEqual(heartbeat.grace_minutes(24 * 60), 6 * 60)
        self.assertEqual(heartbeat.grace_minutes(7 * 24 * 60), 42 * 60)


class Cases(unittest.TestCase):
    def test_ok(self):
        doc = health(
            [spec(DESK, "Solana desk scan", ["*/30 * * * *"], "desk-data")],
            {DESK: [run(-5), run(-35)]},
            {"desk-data": at(timedelta(minutes=-4))},
        )
        row = doc["workflows"][0]
        self.assertEqual(doc["status"], "green")
        self.assertEqual(row["status"], "green")
        self.assertFalse(row["missed_slot"])
        self.assertEqual(row["consecutive_failures"], 0)
        self.assertEqual(row["last_conclusion"], "success")
        self.assertEqual(row["last_event"], "schedule")
        self.assertFalse(row["data_branch"]["stale"])
        self.assertGreaterEqual(row["days_until_disable"], 59)
        self.assertFalse(row["disable_red"])
        heartbeat.assert_public(doc)

    def test_missed_slot(self):
        # No schedule run and no workflow_dispatch run. A push does not fill a slot.
        doc = health(
            [spec(DESK, "Solana desk scan", ["*/30 * * * *"], "desk-data")],
            {DESK: [
                run(-10, "success", "push"),
                run(-40, "success", "pull_request"),
            ]},
            {"desk-data": at(timedelta(minutes=-4))},
        )
        row = doc["workflows"][0]
        self.assertEqual(row["last_event"], "push")
        self.assertTrue(row["missed_slot"])
        self.assertGreaterEqual(row["missed_count"], 2)
        self.assertEqual(row["consecutive_failures"], 0)
        self.assertEqual(row["status"], "red")
        self.assertEqual(doc["status"], "red")
        self.assertFalse(row["disable_red"])

    def test_workflow_dispatch_runs_fill_slots(self):
        # Every recent due slot is a successful workflow_dispatch on main. No schedule run.
        doc = health(
            [spec(DESK, "Solana desk scan", ["*/30 * * * *"], "desk-data")],
            {DESK: [
                run(-10, "success", "workflow_dispatch", "main"),
                run(-40, "success", "workflow_dispatch", "main"),
                run(-70, "success", "workflow_dispatch", "main"),
            ]},
            {"desk-data": at(timedelta(minutes=-4))},
        )
        row = doc["workflows"][0]
        self.assertEqual(row["last_event"], "workflow_dispatch")
        self.assertEqual(row["last_conclusion"], "success")
        self.assertFalse(row["missed_slot"])
        self.assertEqual(row["missed_count"], 0)
        self.assertEqual(row["status"], "green")
        self.assertEqual(doc["status"], "green")

    def test_workflow_dispatch_off_main_does_not_fill_slots(self):
        # A successful workflow_dispatch on a non-main branch does not fill a slot.
        doc = health(
            [spec(DESK, "Solana desk scan", ["*/30 * * * *"], "desk-data")],
            {DESK: [
                run(-10, "success", "workflow_dispatch", "feature"),
                run(-40, "success", "workflow_dispatch", "feature"),
                run(-70, "success", "workflow_dispatch", "feature"),
            ]},
            {"desk-data": at(timedelta(minutes=-4))},
        )
        row = doc["workflows"][0]
        self.assertEqual(row["last_event"], "workflow_dispatch")
        self.assertEqual(row["last_conclusion"], "success")
        self.assertTrue(row["missed_slot"])
        self.assertGreaterEqual(row["missed_count"], 2)
        self.assertEqual(row["consecutive_failures"], 0)
        self.assertEqual(row["status"], "red")
        self.assertEqual(doc["status"], "red")

    def test_pr_add_before_main_is_not_red_until_two_slots(self):
        # Hourly at :17. At noon the due slots are 11:17 and 10:17 (15 min grace).
        # The workflow object existed on a PR two days ago. A pull_request run
        # does not fill a cron slot, so the old created_at clock is red.
        item = spec(".github/workflows/lst-count.yml", "lst count", ["17 * * * *"])
        item["created_at"] = at(timedelta(days=-2))
        pr_run = run(-30, "success", "pull_request")
        runs = {item["file"]: [pr_run]}
        early = health([item], runs)
        self.assertGreaterEqual(early["workflows"][0]["missed_count"], 2)
        self.assertEqual(early["workflows"][0]["status"], "red")

        # Added to main at 11:00, after 10:17 and before 11:17. One due slot.
        item["main_added_at"] = at(timedelta(hours=-1))
        one = health([item], runs)
        self.assertEqual(one["workflows"][0]["missed_count"], 1)
        self.assertEqual(one["workflows"][0]["status"], "amber")

        # Added to main at 10:00, so 10:17 and 11:17 are both due.
        item["main_added_at"] = at(timedelta(hours=-2))
        two = health([item], runs)
        self.assertGreaterEqual(two["workflows"][0]["missed_count"], 2)
        self.assertEqual(two["workflows"][0]["status"], "red")

        # A later created_at still wins over an earlier main add.
        item["created_at"] = at(timedelta(minutes=-30))
        item["main_added_at"] = at(timedelta(hours=-2))
        later = health([item], runs)
        self.assertEqual(later["workflows"][0]["missed_count"], 0)
        self.assertEqual(later["workflows"][0]["status"], "green")

    def test_failed(self):
        doc = health(
            [spec(DESK, "Solana desk scan", ["*/30 * * * *"], "desk-data")],
            {DESK: [run(-5, "failure"), run(-35, "failure"), run(-65, "success")]},
            {"desk-data": at(timedelta(minutes=-4))},
        )
        row = doc["workflows"][0]
        self.assertEqual(row["consecutive_failures"], 2)
        self.assertEqual(row["last_conclusion"], "failure")
        # A failed run does not fill its slot. The row is still red from the streak.
        self.assertTrue(row["missed_slot"])
        self.assertGreaterEqual(row["missed_count"], 2)
        self.assertEqual(row["status"], "red")

    def test_stale_data_branch(self):
        doc = health(
            [spec(DESK, "Solana desk scan", ["*/30 * * * *"], "desk-data")],
            {DESK: [run(-5), run(-35)]},
            {"desk-data": at(timedelta(hours=-3))},
        )
        row = doc["workflows"][0]
        self.assertTrue(row["data_branch"]["stale"])
        self.assertEqual(row["data_branch"]["name"], "desk-data")
        self.assertEqual(row["data_branch"]["last_commit_at"], at(timedelta(hours=-3)))
        self.assertFalse(row["missed_slot"])
        self.assertEqual(row["status"], "red")

    def test_hourly_runs_do_not_reset_disable_when_main_is_quiet(self):
        hourly = spec(".github/workflows/desk-data-guard.yml", "desk-data-guard", ["17 * * * *"])
        doc = health(
            [hourly],
            {hourly["file"]: [run(-30), run(-90), run(-150)]},
            main_age=timedelta(days=-52),
        )
        row = doc["workflows"][0]
        self.assertFalse(row["missed_slot"])
        self.assertEqual(row["days_until_disable"], 8)
        self.assertTrue(row["disable_red"])
        self.assertEqual(row["status"], "red")
        self.assertEqual(doc["status"], "red")

    def test_inactivity_disable_stays_red(self):
        item = spec(DESK, "Solana desk scan", ["*/30 * * * *"], "desk-data")
        item["state"] = "disabled_inactivity"
        doc = health(
            [item],
            {DESK: [run(-5), run(-35)]},
            {"desk-data": at(timedelta(minutes=-4))},
        )
        row = doc["workflows"][0]
        self.assertEqual(row["state"], "disabled_inactivity")
        self.assertEqual(row["status"], "red")
        self.assertEqual(doc["status"], "red")
        self.assertIsNone(row["detail"])

    def test_manual_disable_is_expected_and_not_overall_red(self):
        # The enabled job is on time. The other job was switched off and its
        # missed slots keep climbing. That row stays disabled, not green.
        desk = spec(DESK, "Solana desk scan", ["*/30 * * * *"], "desk-data")
        desk["state"] = "active"
        off = spec(".github/workflows/lst-count.yml", "lst count", ["17 * * * *"])
        off["state"] = "disabled_manually"
        doc = health(
            [desk, off],
            {
                DESK: [run(-5), run(-35)],
                off["file"]: [run(-60 * 30)],
            },
            {"desk-data": at(timedelta(minutes=-4))},
        )
        rows = {row["file"]: row for row in doc["workflows"]}
        disabled = rows[off["file"]]
        self.assertEqual(disabled["state"], "disabled_manually")
        self.assertEqual(disabled["status"], "disabled")
        self.assertEqual(disabled["detail"], "expected")
        self.assertNotEqual(disabled["status"], "green")
        self.assertGreaterEqual(disabled["missed_count"], 2)
        self.assertTrue(disabled["missed_slot"])
        self.assertEqual(rows[DESK]["status"], "green")
        self.assertNotEqual(doc["status"], "red")
        self.assertEqual(doc["status"], "green")
        heartbeat.assert_public(doc)
        self.assertEqual(heartbeat.EXPECTED_OFF, frozenset({".github/workflows/lst-count.yml"}))

    def test_no_enabled_row_is_red(self):
        # A lone expected-off row, and an empty workflow list, are not green.
        off = spec(".github/workflows/lst-count.yml", "lst count", ["17 * * * *"])
        off["state"] = "disabled_manually"
        covered = health(
            [off],
            {off["file"]: [run(-5 - 60 * i) for i in range(6)]},
        )
        self.assertEqual(covered["workflows"][0]["missed_count"], 0)
        self.assertEqual(covered["workflows"][0]["status"], "disabled")
        self.assertEqual(covered["workflows"][0]["detail"], "expected")
        self.assertEqual(covered["status"], "red")
        heartbeat.assert_public(covered)
        empty = health([], {})
        self.assertEqual(empty["workflows"], [])
        self.assertEqual(empty["status"], "red")
        heartbeat.assert_public(empty)

    def test_other_manual_disable_stays_red_beside_a_healthy_job(self):
        # races.yml and the desk scan are not in the expected-off set.
        # A failed run and a stale races-data branch stay on those rows.
        healthy = spec(".github/workflows/pages.yml", "pages", [])
        healthy["state"] = "active"
        races = spec(RACES, "wallet races", ["12,42 * * * *"], "races-data")
        races["state"] = "disabled_manually"
        desk = spec(DESK, "Solana desk scan", ["*/30 * * * *"], "desk-data")
        desk["state"] = "disabled_manually"
        doc = health(
            [healthy, races, desk],
            {
                healthy["file"]: [run(-30, "success", "push")],
                RACES: [run(-30, "failure"), run(-240, "failure")],
                DESK: [run(-5, "failure"), run(-35, "failure")],
            },
            {
                "races-data": at(timedelta(hours=-12)),
                "desk-data": at(timedelta(minutes=-4)),
            },
        )
        rows = {row["file"]: row for row in doc["workflows"]}
        self.assertEqual(rows[healthy["file"]]["status"], "green")
        for path in (RACES, DESK):
            row = rows[path]
            self.assertEqual(row["state"], "disabled_manually")
            self.assertEqual(row["status"], "red")
            self.assertNotEqual(row["status"], "disabled")
            self.assertIsNone(row["detail"])
            self.assertGreaterEqual(row["consecutive_failures"], 1)
            self.assertIsInstance(row["days_until_disable"], int)
            self.assertFalse(row["disable_red"])
        self.assertTrue(rows[RACES]["data_branch"]["stale"])
        self.assertEqual(rows[RACES]["data_branch"]["name"], "races-data")
        self.assertNotEqual(doc["status"], "green")
        self.assertEqual(doc["status"], "red")

    def test_manual_disable_outside_expected_set_stays_red(self):
        item = spec(".github/workflows/other-count.yml", "other count", ["17 * * * *"])
        item["state"] = "disabled_manually"
        doc = health(
            [item],
            {item["file"]: [run(-5), run(-65), run(-125), run(-185), run(-245), run(-305)]},
        )
        row = doc["workflows"][0]
        self.assertNotIn(item["file"], heartbeat.EXPECTED_OFF)
        self.assertEqual(row["status"], "red")
        self.assertNotEqual(row["status"], "disabled")
        self.assertIsNone(row["detail"])
        self.assertEqual(row["consecutive_failures"], 0)
        self.assertEqual(doc["status"], "red")

    def test_late_or_missing_enabled_job_stays_red_beside_a_manual_disable(self):
        off = spec(".github/workflows/lst-count.yml", "lst count", ["17 * * * *"])
        off["state"] = "disabled_manually"
        missing = spec(DESK, "Solana desk scan", ["*/30 * * * *"], "desk-data")
        missing["state"] = "active"
        late = spec(".github/workflows/daily-status.yml", "Daily status", ["40 0 * * *"])
        late["state"] = "active"
        doc = health(
            [missing, off],
            {DESK: [], off["file"]: [run(-60 * 30)]},
            {"desk-data": at(timedelta(minutes=-4))},
        )
        rows = {row["file"]: row for row in doc["workflows"]}
        self.assertEqual(rows[off["file"]]["status"], "disabled")
        self.assertGreaterEqual(rows[off["file"]]["missed_count"], 1)
        self.assertEqual(rows[DESK]["status"], "red")
        self.assertGreaterEqual(rows[DESK]["missed_count"], 1)
        self.assertEqual(doc["status"], "red")
        late_doc = health(
            [late, off],
            {
                late["file"]: [{"at": at(timedelta(days=-1, minutes=50)), "conclusion": "success", "event": "schedule"}],
                off["file"]: [run(-60 * 30)],
            },
        )
        late_rows = {row["file"]: row for row in late_doc["workflows"]}
        self.assertEqual(late_rows[late["file"]]["status"], "red")
        self.assertGreaterEqual(late_rows[late["file"]]["missed_count"], 1)
        self.assertEqual(late_rows[off["file"]]["status"], "disabled")
        self.assertEqual(late_doc["status"], "red")

    def test_missing_state_is_not_treated_as_disabled(self):
        # No Actions state, and a file that is not in the workflow list.
        # Neither is expected off. A late enabled job is still red.
        unnamed = spec(".github/workflows/lst-count.yml", "lst count", ["17 * * * *"])
        self.assertNotIn("state", unnamed)
        active = spec(DESK, "Solana desk scan", ["*/30 * * * *"])
        active["state"] = "active"
        doc = health(
            [unnamed, active],
            {unnamed["file"]: [], DESK: [run(-75)]},
        )
        rows = {row["file"]: row for row in doc["workflows"]}
        self.assertIsNone(rows[unnamed["file"]]["state"])
        self.assertNotEqual(rows[unnamed["file"]]["status"], "disabled")
        self.assertEqual(rows[unnamed["file"]]["status"], "red")
        self.assertIsNone(rows[unnamed["file"]]["detail"])
        self.assertEqual(rows[DESK]["status"], "red")
        self.assertEqual(doc["status"], "red")
        ghost = ".github/workflows/not-in-config.yml"
        present = spec(DESK, "Solana desk scan", ["*/30 * * * *"], "desk-data")
        quiet = health(
            [present],
            {DESK: [run(-5), run(-35)], ghost: []},
            {"desk-data": at(timedelta(minutes=-4))},
        )
        self.assertEqual([row["file"] for row in quiet["workflows"]], [DESK])
        self.assertEqual(quiet["workflows"][0]["status"], "green")
        self.assertNotEqual(quiet["status"], "red")
        forged = json.loads(json.dumps(doc))
        forged["workflows"][0]["status"] = "disabled"
        forged["workflows"][0]["detail"] = "expected"
        with self.assertRaises(ValueError):
            heartbeat.assert_public(forged)

    def test_disable_warning_is_amber_before_the_red_window(self):
        quiet = spec(".github/workflows/pages.yml", "pages", [])
        doc = health(
            [quiet],
            {quiet["file"]: [run(-30, "success", "push")]},
            main_age=timedelta(days=-45),
        )
        row = doc["workflows"][0]
        self.assertEqual(row["days_until_disable"], 15)
        self.assertFalse(row["disable_red"])
        self.assertEqual(row["status"], "amber")
        self.assertEqual(doc["status"], "amber")

    def test_data_branch_is_amber_past_interval_plus_grace(self):
        doc = health(
            [spec(DESK, "Solana desk scan", ["*/30 * * * *"], "desk-data")],
            {DESK: [run(-5), run(-35)]},
            {"desk-data": at(timedelta(minutes=-50))},
        )
        row = doc["workflows"][0]
        self.assertFalse(row["data_branch"]["stale"])
        self.assertEqual(row["status"], "amber")

    def test_one_short_miss_is_amber_and_two_are_red(self):
        self.assertEqual(heartbeat.miss_level(1, 30, False), "amber")
        self.assertEqual(heartbeat.miss_level(2, 30, False), "red")
        self.assertEqual(heartbeat.miss_level(1, 24 * 60, False), "red")
        self.assertEqual(heartbeat.miss_level(1, 30, True), "red")
        one = health(
            [spec(DESK, "Solana desk scan", ["*/30 * * * *"], "desk-data")],
            {DESK: [run(-45)]},
            {"desk-data": at(timedelta(minutes=-4))},
        )
        # 12:00 is still inside its 15-minute grace, so the due slot is 11:30.
        # A run at 11:15 covers 11:00 and leaves 11:30 missed once.
        self.assertEqual(one["workflows"][0]["missed_count"], 1)
        self.assertEqual(one["workflows"][0]["status"], "amber")
        two = health(
            [spec(DESK, "Solana desk scan", ["*/30 * * * *"], "desk-data")],
            {DESK: [run(-75)]},
            {"desk-data": at(timedelta(minutes=-4))},
        )
        self.assertGreaterEqual(two["workflows"][0]["missed_count"], 2)
        self.assertEqual(two["workflows"][0]["status"], "red")

    def test_one_daily_miss_stays_red(self):
        daily = spec(".github/workflows/daily-status.yml", "Daily status", ["40 0 * * *"])
        doc = health(
            [daily],
            {daily["file"]: [{"at": at(timedelta(days=-1, minutes=50)), "conclusion": "success", "event": "schedule"}]},
        )
        row = doc["workflows"][0]
        self.assertEqual(row["missed_count"], 1)
        self.assertEqual(row["status"], "red")

    def test_zero_runs_is_red_after_grace(self):
        doc = health(
            [spec(DESK, "Solana desk scan", ["*/30 * * * *"])],
            {DESK: []},
        )
        row = doc["workflows"][0]
        self.assertGreaterEqual(row["missed_count"], 1)
        self.assertTrue(row["missed_slot"])
        self.assertEqual(row["status"], "red")

    def test_created_after_last_slot_is_not_a_miss(self):
        ua = spec(UA, "UA-F1", ["0 1 * * 1", "0 0 1 * *", "23 0 1 * *", "23 3 1 * *"], "ua-f1-data")
        ua["noop_commit"] = True
        # Monday Nov 9 01:00 is the last slot before noon. Created at 11:00, no run yet.
        ua["created_at"] = "2026-11-11T11:00:00Z"
        doc = health([ua], {UA: []}, {"ua-f1-data": at(timedelta(minutes=-4))})
        row = doc["workflows"][0]
        self.assertEqual(row["missed_count"], 0)
        self.assertFalse(row["missed_slot"])
        self.assertNotEqual(row["status"], "red")
        self.assertEqual(row["status"], "amber")
        self.assertEqual(row["detail"], "waiting for first scheduled run")
        self.assertEqual(doc["status"], "amber")

    def test_races_slots_after_creation_stay_red(self):
        # Noon. The 11:30 dispatch slot is still inside its 45-minute grace.
        # Created six hours ago, so 08:30 is due and 05:30 is not. No run is red.
        races = spec(RACES, "wallet races", ["12,42 * * * *"], "races-data")
        races["created_at"] = at(timedelta(hours=-6))
        doc = health([races], {RACES: []}, {"races-data": at(timedelta(minutes=-4))})
        row = doc["workflows"][0]
        self.assertEqual(row["crons"], ["12,42 * * * *"])
        self.assertEqual(row["interval_minutes"], 180)
        self.assertEqual(row["grace_minutes"], 45)
        self.assertGreaterEqual(row["missed_count"], 1)
        self.assertTrue(row["missed_slot"])
        self.assertIsNone(row["detail"])
        self.assertEqual(row["status"], "red")

    def test_shared_branch_uses_each_workflow_interval(self):
        daily = spec(".github/workflows/daily-status.yml", "Daily status", ["40 0 * * *"], "desk-data")
        scan = spec(DESK, "Solana desk scan", ["*/30 * * * *"], "desk-data")
        commit = at(timedelta(hours=-2))
        doc = health(
            [daily, scan],
            {
                daily["file"]: [run(-30)],
                scan["file"]: [run(-5), run(-35)],
            },
            {"desk-data": commit},
        )
        by_file = {row["file"]: row for row in doc["workflows"]}
        self.assertFalse(by_file[daily["file"]]["data_branch"]["stale"])
        self.assertTrue(by_file[scan["file"]]["data_branch"]["stale"])
        self.assertEqual(doc["status"], "red")

    def test_in_progress_does_not_count_as_a_failure(self):
        doc = health(
            [spec(DESK, "Solana desk scan", ["*/30 * * * *"])],
            {DESK: [
                {"at": at(timedelta(minutes=-1)), "conclusion": None, "event": "schedule"},
                run(-5, "success"),
            ]},
        )
        row = doc["workflows"][0]
        self.assertEqual(row["consecutive_failures"], 0)
        self.assertEqual(row["last_conclusion"], "in_progress")
        self.assertEqual(row["status"], "green")


class Privacy(unittest.TestCase):
    def test_api_rows_keep_only_time_conclusion_and_event(self):
        cleaned = heartbeat.public_run({
            "run_started_at": "2026-11-11T11:00:00Z",
            "conclusion": "success",
            "event": "schedule",
            "head_branch": "main",
            "head_sha": "abc123",
            "actor": {"login": "octocat"},
            "triggering_actor": {"login": "octocat"},
            "head_commit": {"message": "hello", "author": {"email": "person@example.com", "name": "Pat"}},
            "html_url": "https://github.com/example/example/actions/runs/1",
        })
        self.assertEqual(set(cleaned), {"at", "conclusion", "event", "head_branch"})
        self.assertEqual(cleaned["head_branch"], "main")
        blob = json.dumps(cleaned)
        self.assertNotIn("octocat", blob)
        self.assertNotIn("example.com", blob)
        self.assertNotIn("Pat", blob)

    def test_public_document_rejects_identities(self):
        doc = health(
            [spec(DESK, "Solana desk scan", ["*/30 * * * *"], "desk-data")],
            {DESK: [run(-5)]},
            {"desk-data": at(timedelta(minutes=-4))},
        )
        heartbeat.assert_public(doc)
        leaked = json.loads(json.dumps(doc))
        leaked["workflows"][0]["actor"] = "octocat"
        with self.assertRaises(ValueError):
            heartbeat.assert_public(leaked)
        named = json.loads(json.dumps(doc))
        named["workflows"][0]["name"] = "person@example.com"
        with self.assertRaises(ValueError):
            heartbeat.assert_public(named)
        handled = json.loads(json.dumps(doc))
        handled["workflows"][0]["name"] = "scan @someone"
        with self.assertRaises(ValueError):
            heartbeat.assert_public(handled)
        wallet = json.loads(json.dumps(doc))
        wallet["workflows"][0]["name"] = "addr1notawallet"
        with self.assertRaises(ValueError):
            heartbeat.assert_public(wallet)

    def test_refuses_every_branch_except_health_data(self):
        heartbeat.assert_target("health-data")
        for name in ("main", "master", "desk-data", "races-data", "ua-f1-data", "nft-data"):
            with self.assertRaises(SystemExit):
                heartbeat.assert_target(name)


class LiveFiles(unittest.TestCase):
    def test_workflow_files_map_crons_and_data_branches(self):
        specs = heartbeat.load_workflow_files(os.path.join(ROOT, ".github", "workflows"))
        by = {item["file"]: item for item in specs}
        self.assertEqual(by[DESK]["crons"], ["*/30 * * * *"])
        self.assertEqual(by[DESK]["data_branch"], "desk-data")
        self.assertEqual(by[RACES]["crons"], ["12,42 * * * *"])
        self.assertEqual(by[RACES]["data_branch"], "races-data")
        self.assertEqual(by[UA]["data_branch"], "ua-f1-data")
        self.assertTrue(by[UA]["noop_commit"])
        self.assertFalse(by[DESK]["noop_commit"])
        self.assertEqual(by[UA]["crons"], ["0 1 * * 1", "0 0 1 * *", "23 0 1 * *", "23 3 1 * *"])
        self.assertIsNone(by[".github/workflows/desk-data-guard.yml"]["data_branch"])
        self.assertEqual(by[".github/workflows/desk-data-guard.yml"]["crons"], ["17 * * * *"])
        self.assertEqual(by[".github/workflows/solada-prefilter.yml"]["data_branch"], "desk-data")
        self.assertEqual(by[".github/workflows/solada-prefilter.yml"]["crons"], [])
        self.assertEqual(by[".github/workflows/run-forensics.yml"]["data_branch"], "desk-data")
        for item in specs:
            self.assertIn(item["data_branch"], (None, "desk-data", "races-data", "ua-f1-data"))

    def test_ua_f1_noop_commit_follows_the_last_success(self):
        ua = heartbeat.load_workflow_files(os.path.join(ROOT, ".github", "workflows"))
        ua = [item for item in ua if item["file"] == UA][0]
        self.assertTrue(ua["noop_commit"])
        # A successful run with nothing new skips the commit. The branch can sit still.
        quiet = health(
            [ua],
            {UA: [run(-60)]},
            {"ua-f1-data": at(timedelta(days=-20))},
        )
        self.assertFalse(quiet["workflows"][0]["data_branch"]["stale"])
        self.assertEqual(quiet["workflows"][0]["status"], "green")
        # No later success: the old branch and the old run are both past 2x interval + grace.
        old_run = {"at": at(timedelta(days=-20)), "conclusion": "success", "event": "schedule"}
        stale = health([ua], {UA: [old_run]}, {"ua-f1-data": at(timedelta(days=-20))})
        self.assertTrue(stale["workflows"][0]["data_branch"]["stale"])
        self.assertEqual(stale["workflows"][0]["status"], "red")

    def test_publish_workflow_writes_only_health_data(self):
        with open(os.path.join(ROOT, ".github", "workflows", "heartbeat.yml"), encoding="utf-8") as handle:
            text = handle.read()
        self.assertIn('cron: "7 */3 * * *"', text)
        self.assertIn("workflow_dispatch:", text)
        self.assertIn("actions: read", text)
        self.assertIn("ubuntu-24.04", text)
        self.assertNotIn("ubuntu-latest", text)
        self.assertIn("git push origin HEAD:health-data", text)
        for forbidden in ("HEAD:main", "HEAD:desk-data", "HEAD:races-data", "HEAD:ua-f1-data"):
            self.assertNotIn("git push origin " + forbidden, text)
        for name in ("main", "desk-data", "races-data", "ua-f1-data"):
            self.assertIn(name, text)

    def test_live_dispatch_sits_on_top_of_the_frozen_races_cron(self):
        with open(os.path.join(ROOT, ".github", "workflows", "races.yml"), encoding="utf-8") as handle:
            races_text = handle.read()
        with open(os.path.join(ROOT, ".github", "workflows", "heartbeat.yml"), encoding="utf-8") as handle:
            heart_text = handle.read()
        self.assertIn('cron: "12,42 * * * *"', races_text)
        self.assertNotIn("19 */3 * * * *", races_text)
        specs = heartbeat.load_workflow_files(os.path.join(ROOT, ".github", "workflows"))
        races = [item for item in specs if item["file"] == RACES][0]
        self.assertEqual(races["crons"], ["12,42 * * * *"])
        self.assertEqual(heartbeat.interval_minutes(tuple(races["crons"])), 30)
        dispatch = _job(heart_text, "dispatch-races")
        publish = _job(heart_text, "publish")
        self.assertIn("actions: write", dispatch)
        self.assertIn("contents: none", dispatch)
        self.assertNotIn("contents: write", dispatch)
        self.assertIn("github.ref == 'refs/heads/main'", dispatch)
        self.assertIn("github.run_attempt == 1", dispatch)
        self.assertIn("github.event_name == 'schedule'", dispatch)
        self.assertNotIn("github.actor", dispatch)
        self.assertIn("hour % 3 == 2", dispatch)
        self.assertIn("30 <= stamp.minute <= 44", dispatch)
        self.assertIn("run_started_at", dispatch)
        self.assertIn("actions/workflows/races.yml/dispatches", dispatch)
        self.assertIn('"mode":"live"', dispatch)
        self.assertIn("30-minute", dispatch)
        self.assertIn("3-hour dispatch", dispatch)
        self.assertNotIn("may show red", dispatch)
        self.assertEqual(heartbeat.interval_minutes((heartbeat.RACES_SCORE_CRON,)), 180)
        self.assertIn("actions: read", publish)
        self.assertNotIn("actions: write", publish)
        self.assertNotIn("races.yml/dispatches", publish)
        self.assertIn("git push origin HEAD:health-data", publish)
        code = _window_check(dispatch)
        for stamp, allowed in _WINDOW_CASES:
            proc = subprocess.run(
                [sys.executable, "-c", code, stamp],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(proc.returncode == 0, allowed, stamp)
            self.assertEqual(heartbeat.in_dispatch_window(stamp), allowed, stamp)


def _job(text, name):
    lines = text.splitlines()
    start = None
    for index, line in enumerate(lines):
        if line == "  %s:" % name:
            start = index
            break
    if start is None:
        raise AssertionError("missing job %s" % name)
    end = len(lines)
    for index in range(start + 1, len(lines)):
        if len(lines[index]) >= 2 and not lines[index].startswith(" ") and lines[index].endswith(":"):
            end = index
            break
        if lines[index].startswith("  ") and not lines[index].startswith("   ") and lines[index].rstrip().endswith(":"):
            end = index
            break
    return "\n".join(lines[start:end])


_WINDOW_CASES = (
    ("2026-11-11T02:30:00Z", True),
    ("2026-11-11T02:44:00Z", True),
    ("2026-11-11T02:29:00Z", False),
    ("2026-11-11T02:45:00Z", False),
    ("2026-11-11T11:42:00Z", True),
    ("2026-11-11T11:50:00Z", False),
    ("2026-11-11T12:37:00Z", False),
    ("2026-11-11T14:37:00Z", True),
    ("2026-11-11T23:44:00Z", True),
    ("2026-11-11T23:45:00Z", False),
)


def _window_check(dispatch):
    match = re.search(r"python3 -c '([^']*hour % 3 == 2[^']*)'", dispatch)
    if match is None:
        raise AssertionError("dispatch window check is missing")
    return match.group(1)


class RacesCounter(unittest.TestCase):
    def _races(self, runs):
        item = spec(RACES, "wallet races", ["12,42 * * * *"], "races-data")
        return health([item], {RACES: runs}, {"races-data": at(timedelta(minutes=-4))})["workflows"][0]

    def _user_dispatch(self, minutes, attempt, branch="main", event="workflow_dispatch"):
        stamp = at(timedelta(minutes=minutes))
        return heartbeat.public_run({
            "run_started_at": stamp,
            "conclusion": "success",
            "event": event,
            "head_branch": branch,
            "run_attempt": attempt,
            "actor": {"login": "octocat", "type": "User"},
            "triggering_actor": {"login": "octocat", "type": "User"},
            "html_url": "https://github.com/example/example/actions/runs/9",
        })

    def test_a_user_dispatch_counts_only_inside_the_window_and_only_once(self):
        # Noon. 11:30 is not due until 12:15. The due slot is 08:30.
        # 08:40 is inside the window and covers it. One cycle does not
        # require a run on the frozen 12,42 grid.
        inside = self._user_dispatch(-200, 1)
        self.assertEqual(inside["at"], "2026-11-11T08:40:00Z")
        self.assertTrue(heartbeat.in_dispatch_window(inside["at"]))
        self.assertNotIn("octocat", json.dumps(inside))
        self.assertEqual(inside["run_attempt"], 1)
        counted = self._races([inside])
        self.assertEqual(counted["interval_minutes"], 180)
        self.assertEqual(counted["crons"], ["12,42 * * * *"])
        self.assertEqual(counted["missed_count"], 0)
        self.assertEqual(counted["status"], "green")
        # 11:42 is inside the window but it covers 11:30, which is not due yet.
        # 08:30 and 05:30 are still open. A current-cycle dispatch does not
        # erase an older missed cycle.
        current_only = self._races([self._user_dispatch(-18, 1)])
        self.assertGreaterEqual(current_only["missed_count"], 2)
        self.assertEqual(current_only["status"], "red")
        # The same User actor ten minutes later is outside the window.
        outside = self._races([self._user_dispatch(-10, 1)])
        self.assertGreaterEqual(outside["missed_count"], 2)
        self.assertEqual(outside["status"], "red")
        # A re-run keeps the event. Attempt 2 does not count, inside or as a schedule.
        rerun = self._races([self._user_dispatch(-200, 2)])
        self.assertGreaterEqual(rerun["missed_count"], 2)
        self.assertEqual(rerun["status"], "red")
        scheduled_rerun = self._races([self._user_dispatch(-200, 2, event="schedule")])
        self.assertGreaterEqual(scheduled_rerun["missed_count"], 2)
        # A scheduled first attempt counts even outside the window.
        # 09:00 is hour % 3 == 0, so it is not a dispatch window, and it
        # still covers the 08:30 slot.
        scheduled_run = self._user_dispatch(-180, 1, event="schedule")
        self.assertEqual(scheduled_run["at"], "2026-11-11T09:00:00Z")
        self.assertFalse(heartbeat.in_dispatch_window(scheduled_run["at"]))
        scheduled = self._races([scheduled_run])
        self.assertEqual(scheduled["missed_count"], 0)
        self.assertEqual(scheduled["status"], "green")
        off_main = self._races([self._user_dispatch(-200, 1, branch="feature")])
        self.assertGreaterEqual(off_main["missed_count"], 2)
        # Other workflows still count a workflow_dispatch on main from anyone.
        desk = health(
            [spec(DESK, "Solana desk scan", ["*/30 * * * *"], "desk-data")],
            {DESK: [run(-10, "success", "workflow_dispatch", "main")]},
            {"desk-data": at(timedelta(minutes=-4))},
        )["workflows"][0]
        self.assertEqual(desk["missed_count"], 0)
        self.assertEqual(desk["status"], "green")
        doc = health(
            [spec(RACES, "wallet races", ["12,42 * * * *"], "races-data")],
            {RACES: [inside]},
            {"races-data": at(timedelta(minutes=-4))},
        )
        heartbeat.assert_public(doc)
        self.assertNotIn("octocat", json.dumps(doc))


def _nft(status="ok", **lanes):
    by_chain = {
        "ethereum": {"screened": 4, "calls": 10, "requested": True},
        "base": {"screened": 2, "calls": 8, "requested": True},
    }
    for name, row in lanes.items():
        by_chain[name] = row
    return {"status": status, "by_chain": by_chain}


class Flags(unittest.TestCase):
    def test_an_ok_snapshot_that_screened_nothing_is_flagged(self):
        plain = health(
            [spec(DESK, "Solana desk scan", ["*/30 * * * *"])],
            {DESK: [run(-5), run(-35)]},
        )
        doc = health(
            [spec(DESK, "Solana desk scan", ["*/30 * * * *"])],
            {DESK: [run(-5), run(-35)]},
            nft_status=_nft(ethereum={"screened": 0, "calls": 280, "requested": True}),
        )
        self.assertEqual(doc["flags"], [{"code": "nft_empty_lane", "level": "red", "lane": "ethereum", "screened": 0}])
        self.assertEqual(doc["status"], plain["status"])
        self.assertEqual(doc["workflows"][0]["missed_count"], plain["workflows"][0]["missed_count"])
        self.assertEqual(doc["workflows"][0]["status"], plain["workflows"][0]["status"])
        heartbeat.assert_public(doc)

    def test_a_lane_that_did_not_run_is_not_an_empty_screen(self):
        doc = health(
            [spec(DESK, "Solana desk scan", ["*/30 * * * *"])],
            {DESK: [run(-5)]},
            nft_status=_nft(
                ethereum={"screened": 3, "calls": 12, "requested": True},
                base={"screened": 0, "calls": 0, "requested": False},
            ),
        )
        self.assertEqual(doc["flags"], [])
        self.assertEqual(doc["status"], "green")

    def test_a_budget_or_deadline_stop_is_not_an_empty_screen(self):
        for stop in ("not_run_budget", "deadline"):
            doc = health(
                [spec(DESK, "Solana desk scan", ["*/30 * * * *"])],
                {DESK: [run(-5)]},
                nft_status=_nft(
                    ethereum={"screened": 4, "calls": 12, "requested": True, "stop": "call_cap"},
                    base={"screened": 0, "calls": 0, "requested": True, "stop": stop},
                ),
            )
            self.assertEqual(doc["flags"], [], stop)
            self.assertEqual(doc["status"], "green")

    def test_an_ethereum_lane_with_calls_and_no_screen_is_flagged(self):
        plain = health(
            [spec(DESK, "Solana desk scan", ["*/30 * * * *"])],
            {DESK: [run(-5), run(-35)]},
        )
        doc = health(
            [spec(DESK, "Solana desk scan", ["*/30 * * * *"])],
            {DESK: [run(-5), run(-35)]},
            nft_status=_nft(
                ethereum={"screened": 0, "calls": 280, "requested": True, "passing": 0, "pages": 1, "stop": "call_cap"},
                base={"screened": 0, "calls": 0, "requested": True, "passing": 0, "pages": 0, "stop": "not_run_budget"},
            ),
        )
        self.assertEqual(doc["flags"], [{"code": "nft_empty_lane", "level": "red", "lane": "ethereum", "screened": 0}])
        self.assertEqual(doc["status"], plain["status"])
        self.assertEqual(doc["workflows"][0]["status"], plain["workflows"][0]["status"])

    def test_a_snapshot_that_is_not_ok_is_not_flagged(self):
        doc = health(
            [spec(DESK, "Solana desk scan", ["*/30 * * * *"])],
            {DESK: [run(-5)]},
            nft_status=_nft("partial", ethereum={"screened": 0, "calls": 280, "requested": True}),
        )
        self.assertEqual(doc["flags"], [])

    def test_retired_webhook_data_does_not_raise_the_webhook_flag(self):
        workflows = [spec(DESK, "Solana desk scan", ["*/30 * * * *"])]
        runs = {DESK: [run(-5)]}
        none = health(workflows, runs)
        absent = health(workflows, runs, prefilter_run={"at": "2026-11-20T12:00:00Z"})
        broken = health(workflows, runs, prefilter_run={"webhook": {"consecutive_failures": "3"}})
        fresh = health(
            workflows, runs,
            prefilter_run={"at": at(timedelta(hours=-1)), "webhook": {"consecutive_failures": 47, "status": 401, "queued": 13}},
        )
        stale = health(
            workflows, runs,
            nft_status={"status": "ok", "ran_at": at(timedelta(hours=-7)), "by_chain": {
                "ethereum": {"screened": 0, "calls": 280, "requested": True, "stop": "call_cap"},
            }},
            prefilter_run={"at": at(timedelta(hours=-7)), "webhook": {"consecutive_failures": 9}},
        )
        for doc in (none, absent, broken, fresh, stale):
            self.assertFalse(any(flag["code"] == "webhook_consecutive_failures" for flag in doc["flags"]))
        self.assertEqual(absent["flags"], [])
        self.assertEqual(fresh["flags"], [])
        self.assertEqual(stale["flags"], [])
        self.assertEqual(fresh["workflows"][0]["missed_count"], none["workflows"][0]["missed_count"])
        self.assertEqual(fresh["status"], none["status"])
        heartbeat.assert_public(fresh)

    def test_zero_runs_created_today_and_manual_runs_do_not_change_the_miss_count(self):
        # No run yet. The due slots are still missed. The flag is separate from that red.
        item = spec(DESK, "Solana desk scan", ["*/30 * * * *"])
        nft = _nft(
            ethereum={"screened": 0, "calls": 280, "requested": True, "stop": "call_cap"},
            base={"screened": 0, "calls": 0, "requested": True, "stop": "not_run_budget"},
        )
        none = health([item], {DESK: []})
        flagged = health([item], {DESK: []}, nft_status=nft)
        self.assertGreaterEqual(none["workflows"][0]["missed_count"], 1)
        self.assertEqual(flagged["workflows"][0]["missed_count"], none["workflows"][0]["missed_count"])
        self.assertEqual(flagged["workflows"][0]["status"], none["workflows"][0]["status"])
        self.assertEqual(none["status"], "red")
        self.assertEqual(flagged["status"], none["status"])
        self.assertEqual(none["flags"], [])
        self.assertEqual(flagged["flags"], [{"code": "nft_empty_lane", "level": "red", "lane": "ethereum", "screened": 0}])

        # Created at 11:20. 11:00 is before that, 12:00 is still inside grace, so only 11:30 is due.
        partial = spec(DESK, "Solana desk scan", ["*/30 * * * *"])
        partial["created_at"] = "2026-11-11T11:20:00Z"
        partial["main_added_at"] = "2026-11-11T11:20:00Z"
        plain_window = health([partial], {DESK: []})
        window = health([partial], {DESK: []}, nft_status=nft)
        # Only 11:30 is due. 11:00 is before the file existed, and 12:00 is still inside grace.
        # Zero runs makes that single miss red. The flag does not add a miss.
        self.assertEqual(window["workflows"][0]["missed_count"], 1)
        self.assertEqual(window["workflows"][0]["missed_count"], plain_window["workflows"][0]["missed_count"])
        self.assertEqual(window["workflows"][0]["status"], plain_window["workflows"][0]["status"])
        self.assertEqual(window["status"], plain_window["status"])
        self.assertTrue(window["flags"])

        # Manual runs, including a dispatch from a branch other than main, do not fill that slot.
        runs = {DESK: [
            run(-20, "success", "workflow_dispatch", "feature"),
            run(-25, "success", "workflow_dispatch"),
            run(-15, "success", "push", "main"),
        ]}
        plain_manual = health([partial], runs)
        manual = health([partial], runs, nft_status=nft, prefilter_run={"webhook": {"consecutive_failures": 4}})
        self.assertEqual(manual["workflows"][0]["missed_count"], 1)
        self.assertEqual(manual["workflows"][0]["missed_count"], plain_manual["workflows"][0]["missed_count"])
        self.assertEqual(manual["status"], plain_manual["status"])
        self.assertEqual(manual["workflows"][0]["status"], plain_manual["workflows"][0]["status"])
        self.assertTrue(any(flag["code"] == "nft_empty_lane" for flag in manual["flags"]))
        self.assertFalse(any(flag["code"] == "webhook_consecutive_failures" for flag in manual["flags"]))
        filled_runs = {DESK: [run(-20, "success", "workflow_dispatch", "main")]}
        plain_filled = health([partial], filled_runs)
        filled = health([partial], filled_runs, nft_status=nft)
        self.assertEqual(filled["workflows"][0]["missed_count"], 0)
        self.assertEqual(filled["workflows"][0]["missed_count"], plain_filled["workflows"][0]["missed_count"])
        self.assertEqual(filled["status"], plain_filled["status"])


FORE = ".github/workflows/run-forensics.yml"
FORE_CRON = "30 8 * * *"


def _iso(moment):
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _fore_run(moment, conclusion="success", event="schedule", head_branch="main"):
    return {
        "at": _iso(moment),
        "conclusion": conclusion,
        "event": event,
        "head_branch": head_branch,
    }


def _fore_doc(runs, now, commits_age=timedelta(minutes=-4), created_at=None):
    item = spec(FORE, "Solana forensics", [FORE_CRON], "desk-data")
    if created_at is not None:
        item["created_at"] = _iso(created_at)
        item["main_added_at"] = _iso(created_at)
    return heartbeat.build_health(
        [item],
        {FORE: runs},
        {"desk-data": _iso(now + commits_age)},
        now,
        main_commit_at=now,
    )


class ForensicsGrace(unittest.TestCase):
    def test_a_run_twelve_hours_late_is_green(self):
        # Cron is 08:30Z. Yesterday's success was also 12h late. Today's
        # success at 20:30 is 12h late. At 22:40 the 14h grace has passed,
        # so today's slot is due, and that success still covers it.
        slot = datetime(2026, 11, 11, 8, 30, tzinfo=timezone.utc)
        run_at = slot + timedelta(hours=12)
        previous = run_at - timedelta(hours=24)
        runs = [_fore_run(run_at), _fore_run(previous)]
        now = slot + timedelta(hours=14, minutes=10)
        doc = _fore_doc(runs, now)
        row = doc["workflows"][0]
        self.assertEqual(row["grace_minutes"], 14 * 60)
        self.assertEqual(row["interval_minutes"], 24 * 60)
        self.assertEqual(row["missed_count"], 0)
        self.assertFalse(row["missed_slot"])
        self.assertEqual(row["status"], "green")
        self.assertEqual(doc["status"], "green")
        self.assertFalse(row["data_branch"]["stale"])
        heartbeat.assert_public(doc)

        # Still green while the 14h grace is open, five minutes after the late run.
        early = _fore_doc(runs, run_at + timedelta(minutes=5))
        self.assertEqual(early["workflows"][0]["status"], "green")
        self.assertEqual(early["workflows"][0]["missed_count"], 0)

    def test_failed_schedule_then_pr_success_stays_red(self):
        # Inside the 14h grace, with yesterday covered, so a green row would
        # mean the newer success ended the failure streak.
        slot = datetime(2026, 11, 11, 8, 30, tzinfo=timezone.utc)
        now = slot + timedelta(hours=10)
        previous = _fore_run(datetime(2026, 11, 10, 20, 30, tzinfo=timezone.utc))
        failed = _fore_run(slot + timedelta(hours=2), conclusion="failure", event="schedule")
        pr = _fore_run(
            slot + timedelta(hours=4), conclusion="success", event="pull_request", head_branch="feature",
        )
        doc = _fore_doc([pr, failed, previous], now)
        row = doc["workflows"][0]
        self.assertEqual(row["last_event"], "pull_request")
        self.assertEqual(row["last_conclusion"], "success")
        self.assertEqual(row["missed_count"], 0)
        self.assertEqual(row["consecutive_failures"], 1)
        self.assertEqual(row["status"], "red")

        off = _fore_run(
            slot + timedelta(hours=4), conclusion="success", event="workflow_dispatch", head_branch="feature",
        )
        off_doc = _fore_doc([off, failed, previous], now)
        self.assertEqual(off_doc["workflows"][0]["consecutive_failures"], 1)
        self.assertEqual(off_doc["workflows"][0]["status"], "red")

        # A later dispatch that succeeded on main does end the streak.
        main = _fore_run(slot + timedelta(hours=4), event="workflow_dispatch", head_branch="main")
        cleared = _fore_doc([main, failed, previous], now)
        self.assertEqual(cleared["workflows"][0]["consecutive_failures"], 0)
        self.assertEqual(cleared["workflows"][0]["status"], "green")

    def test_2231z_with_no_run_is_red(self):
        # 08:30Z plus 14h is 22:30Z. One minute later the slot is due.
        now = datetime(2026, 11, 11, 22, 31, tzinfo=timezone.utc)
        doc = _fore_doc([], now, created_at=datetime(2026, 11, 11, 8, 0, tzinfo=timezone.utc))
        row = doc["workflows"][0]
        self.assertEqual(row["missed_count"], 1)
        self.assertTrue(row["missed_slot"])
        self.assertEqual(row["status"], "red")

    def test_in_progress_at_2230z_is_not_a_miss(self):
        # Exactly 22:30Z is still inside the grace (due when now is later).
        # An unfinished scheduled run is not a failure. Yesterday's success
        # is 26h old, inside the 38h backstop.
        now = datetime(2026, 11, 11, 22, 30, tzinfo=timezone.utc)
        previous = _fore_run(datetime(2026, 11, 10, 20, 30, tzinfo=timezone.utc))
        running = _fore_run(now, conclusion=None, event="schedule")
        doc = _fore_doc([running, previous], now)
        row = doc["workflows"][0]
        self.assertEqual(row["last_conclusion"], "in_progress")
        self.assertEqual(row["consecutive_failures"], 0)
        self.assertEqual(row["missed_count"], 0)
        self.assertEqual(row["status"], "green")

    def test_cancelled_does_not_count_as_success_or_failure(self):
        slot = datetime(2026, 11, 11, 8, 30, tzinfo=timezone.utc)
        now = slot + timedelta(hours=10)
        previous = _fore_run(datetime(2026, 11, 10, 20, 30, tzinfo=timezone.utc))
        failed = _fore_run(slot + timedelta(hours=2), conclusion="failure", event="schedule")
        cancelled = _fore_run(slot + timedelta(hours=3), conclusion="cancelled", event="schedule")
        pr = _fore_run(
            slot + timedelta(hours=4), conclusion="success", event="pull_request", head_branch="feature",
        )
        doc = _fore_doc([pr, cancelled, failed, previous], now)
        row = doc["workflows"][0]
        self.assertEqual(row["consecutive_failures"], 1)
        self.assertEqual(row["missed_count"], 0)
        self.assertEqual(row["status"], "red")

        later = datetime(2026, 11, 11, 22, 40, tzinfo=timezone.utc)
        only = _fore_doc([
            _fore_run(slot + timedelta(hours=12), conclusion="cancelled", event="schedule"),
            previous,
        ], later)
        self.assertEqual(only["workflows"][0]["consecutive_failures"], 0)
        self.assertGreaterEqual(only["workflows"][0]["missed_count"], 1)
        self.assertEqual(only["workflows"][0]["status"], "red")

    def test_gap_of_38h_plus_one_minute_is_red(self):
        # One minute before the Nov 10 08:30Z slot still covers it. 38h1m
        # later is Nov 11 22:30Z, and that slot is not due until later than
        # now. The red is FORENSICS_SUCCESS_GAP, not a due slot.
        self.assertEqual(heartbeat.FORENSICS_SUCCESS_GAP, timedelta(hours=38))
        last = datetime(2026, 11, 10, 8, 29, tzinfo=timezone.utc)
        now = last + heartbeat.FORENSICS_SUCCESS_GAP + timedelta(minutes=1)
        self.assertEqual(now, datetime(2026, 11, 11, 22, 30, tzinfo=timezone.utc))
        doc = _fore_doc([_fore_run(last)], now)
        row = doc["workflows"][0]
        self.assertEqual(row["missed_count"], 0)
        self.assertFalse(row["missed_slot"])
        self.assertEqual(row["consecutive_failures"], 0)
        self.assertFalse(row["data_branch"]["stale"])
        self.assertEqual(row["status"], "red")
        self.assertEqual(doc["status"], "red")

    def test_37h59m_inside_the_14h_grace_is_green(self):
        last = datetime(2026, 11, 10, 8, 29, tzinfo=timezone.utc)
        now = last + timedelta(hours=37, minutes=59)
        self.assertEqual(now, datetime(2026, 11, 11, 22, 28, tzinfo=timezone.utc))
        doc = _fore_doc([_fore_run(last)], now)
        row = doc["workflows"][0]
        self.assertLess(now, datetime(2026, 11, 11, 22, 30, tzinfo=timezone.utc))
        self.assertEqual(row["missed_count"], 0)
        self.assertEqual(row["status"], "green")
        # Exactly 38h is still inside the backstop. 22:29Z is before 22:30Z.
        exact = _fore_doc([_fore_run(last)], last + heartbeat.FORENSICS_SUCCESS_GAP)
        self.assertEqual(exact["workflows"][0]["missed_count"], 0)
        self.assertEqual(exact["workflows"][0]["status"], "green")

    def test_run_at_2200z_day_1_then_nothing(self):
        # 22:00Z is 13h30m after 08:30Z, so it covers that day. The next day
        # with no run is red once 22:30Z has passed.
        run_at = datetime(2026, 11, 11, 22, 0, tzinfo=timezone.utc)
        covered = _fore_doc([_fore_run(run_at)], datetime(2026, 11, 11, 22, 40, tzinfo=timezone.utc))
        self.assertEqual(covered["workflows"][0]["missed_count"], 0)
        self.assertEqual(covered["workflows"][0]["status"], "green")
        missed = _fore_doc([_fore_run(run_at)], datetime(2026, 11, 12, 22, 31, tzinfo=timezone.utc))
        self.assertGreaterEqual(missed["workflows"][0]["missed_count"], 1)
        self.assertEqual(missed["workflows"][0]["status"], "red")

    def test_two_day_miss_is_red(self):
        last = datetime(2026, 11, 10, 12, 0, tzinfo=timezone.utc)
        now = datetime(2026, 11, 12, 23, 0, tzinfo=timezone.utc)
        doc = _fore_doc([_fore_run(last)], now)
        row = doc["workflows"][0]
        self.assertGreaterEqual(row["missed_count"], 2)
        self.assertEqual(row["status"], "red")

    def test_midnight_utc_rollover_is_not_a_new_slot(self):
        # 00:00Z is not the forensics slot. A 20:30Z success still covers
        # that day's 08:30Z slot after the date changes.
        run_at = datetime(2026, 11, 11, 20, 30, tzinfo=timezone.utc)
        now = datetime(2026, 11, 12, 0, 0, tzinfo=timezone.utc)
        doc = _fore_doc([_fore_run(run_at)], now)
        row = doc["workflows"][0]
        self.assertEqual(row["crons"], ["30 8 * * *"])
        self.assertEqual(row["missed_count"], 0)
        self.assertEqual(row["status"], "green")

    def test_lag_variance_stays_green_under_the_38h_backstop(self):
        # Nov 23-style swing. The previous counted success is on the 08:30Z
        # slot. The next day has not started by 20:25Z, 11h55m after that
        # day's slot. The gap is 35h55m, inside FORENSICS_SUCCESS_GAP (38h).
        # The 14h grace is still open until 22:30Z.
        previous = datetime(2026, 11, 22, 8, 30, tzinfo=timezone.utc)
        now = datetime(2026, 11, 23, 20, 25, tzinfo=timezone.utc)
        self.assertEqual(now - previous, timedelta(hours=35, minutes=55))
        self.assertLess(now - previous, heartbeat.FORENSICS_SUCCESS_GAP)
        doc = _fore_doc([_fore_run(previous)], now)
        self.assertEqual(doc["workflows"][0]["missed_count"], 0)
        self.assertEqual(doc["workflows"][0]["status"], "green")

        # Wide swing from the verified delays: 7h59m late, then still waiting
        # 11h55m after the next slot. The gap is 27h56m, inside 38h.
        early = datetime(2026, 11, 22, 16, 29, tzinfo=timezone.utc)
        swing = datetime(2026, 11, 23, 20, 25, tzinfo=timezone.utc)
        self.assertEqual(swing - early, timedelta(hours=27, minutes=56))
        wide = _fore_doc([_fore_run(early)], swing)
        self.assertEqual(wide["workflows"][0]["missed_count"], 0)
        self.assertEqual(wide["workflows"][0]["status"], "green")

    def test_zero_runs_ever_is_red(self):
        # Added at 11:00Z, after the 08:30Z slot, so no slot is due at noon.
        # An ordinary workflow would be waiting. Forensics with no success is red.
        now = datetime(2026, 11, 11, 12, 0, tzinfo=timezone.utc)
        doc = _fore_doc([], now, created_at=datetime(2026, 11, 11, 11, 0, tzinfo=timezone.utc))
        row = doc["workflows"][0]
        self.assertEqual(row["missed_count"], 0)
        self.assertIsNone(row["last_run_at"])
        self.assertIsNone(row["detail"])
        self.assertEqual(row["status"], "red")
        self.assertEqual(doc["status"], "red")

        # A long-standing empty history is red once a slot is past the 14h grace.
        later = _fore_doc([], datetime(2026, 11, 11, 23, 0, tzinfo=timezone.utc))
        self.assertGreaterEqual(later["workflows"][0]["missed_count"], 1)
        self.assertEqual(later["workflows"][0]["status"], "red")

    def test_workflow_dispatch_counts_only_if_it_succeeded_on_main(self):
        slot = datetime(2026, 11, 11, 8, 30, tzinfo=timezone.utc)
        run_at = slot + timedelta(hours=12)
        now = slot + timedelta(hours=14, minutes=10)
        ok = _fore_doc([_fore_run(run_at, event="workflow_dispatch", head_branch="main")], now)
        self.assertEqual(ok["workflows"][0]["last_event"], "workflow_dispatch")
        self.assertEqual(ok["workflows"][0]["last_conclusion"], "success")
        self.assertEqual(ok["workflows"][0]["missed_count"], 0)
        self.assertEqual(ok["workflows"][0]["status"], "green")

        off = _fore_doc([_fore_run(run_at, event="workflow_dispatch", head_branch="feature")], now)
        self.assertEqual(off["workflows"][0]["last_conclusion"], "success")
        self.assertGreaterEqual(off["workflows"][0]["missed_count"], 1)
        self.assertEqual(off["workflows"][0]["consecutive_failures"], 0)
        self.assertEqual(off["workflows"][0]["status"], "red")

        failed = _fore_doc([
            _fore_run(run_at, conclusion="failure", event="workflow_dispatch", head_branch="main"),
        ], now)
        self.assertEqual(failed["workflows"][0]["last_conclusion"], "failure")
        self.assertGreaterEqual(failed["workflows"][0]["missed_count"], 1)
        self.assertEqual(failed["workflows"][0]["status"], "red")

    def test_other_grace_windows_stay_put(self):
        now = datetime(2026, 11, 11, 12, 0, tzinfo=timezone.utc)
        scan = spec(DESK, "Solana desk scan", ["*/30 * * * *"], "desk-data")
        daily = spec(".github/workflows/daily-status.yml", "Daily status", ["40 0 * * *"])
        fore = spec(FORE, "Solana forensics", [FORE_CRON], "desk-data")
        fore["created_at"] = "2026-11-11T08:00:00Z"
        fore["main_added_at"] = "2026-11-11T08:00:00Z"
        doc = heartbeat.build_health(
            [scan, daily, fore],
            {
                DESK: [{"at": _iso(now - timedelta(minutes=5)), "conclusion": "success", "event": "schedule"}],
                daily["file"]: [{"at": _iso(now - timedelta(hours=2)), "conclusion": "success", "event": "schedule"}],
                FORE: [_fore_run(now - timedelta(hours=2))],
            },
            {"desk-data": _iso(now - timedelta(minutes=4))},
            now,
            main_commit_at=now,
        )
        by = {row["file"]: row for row in doc["workflows"]}
        self.assertEqual(by[DESK]["grace_minutes"], 15)
        self.assertEqual(by[DESK]["status"], "green")
        self.assertEqual(by[daily["file"]]["grace_minutes"], 6 * 60)
        self.assertEqual(by[daily["file"]]["status"], "green")
        self.assertEqual(by[daily["file"]]["missed_count"], 0)
        self.assertEqual(by[FORE]["grace_minutes"], 14 * 60)
        self.assertEqual(by[FORE]["status"], "green")
        self.assertEqual(heartbeat.grace_minutes(24 * 60), 6 * 60)
        self.assertEqual(heartbeat.grace_minutes(30), 15)
        self.assertEqual(heartbeat.grace_minutes(24 * 60, FORE), 14 * 60)

        # desk-data 31h old is past a day plus the usual 6h grace, and short
        # of twice the interval plus that grace. The 14h slot grace must not
        # move this branch window. The forensics success is 2h old.
        stale_branch = _fore_doc(
            [_fore_run(now - timedelta(hours=2))],
            now,
            commits_age=timedelta(hours=-31),
            created_at=datetime(2026, 11, 11, 8, 0, tzinfo=timezone.utc),
        )
        branch_row = stale_branch["workflows"][0]
        self.assertEqual(branch_row["missed_count"], 0)
        self.assertFalse(branch_row["data_branch"]["stale"])
        self.assertEqual(branch_row["status"], "amber")


HEART = ".github/workflows/heartbeat.yml"
GUARD = ".github/workflows/desk-data-guard.yml"
SNAP = datetime(2026, 12, 5, 17, 37, 36, tzinfo=timezone.utc)


def _disp(moment, conclusion="success", event="workflow_dispatch", attempt=1, branch="main"):
    return {
        "at": _iso(moment),
        "conclusion": conclusion,
        "event": event,
        "head_branch": branch,
        "run_attempt": attempt,
    }


def _at_now(workflows, runs, commits, now):
    return heartbeat.build_health(workflows, runs, commits, now, main_commit_at=now)


class DispatchCadence(unittest.TestCase):
    def test_score_cron_is_the_dispatch_hours(self):
        self.assertEqual(heartbeat.RACES_COMMIT_LAG, timedelta(minutes=15))
        self.assertEqual(heartbeat.interval_minutes((heartbeat.RACES_SCORE_CRON,)), 180)
        self.assertEqual(heartbeat.grace_minutes(180), 45)
        slots = heartbeat.recent_slots(
            [heartbeat.RACES_SCORE_CRON],
            datetime(2026, 12, 6, 0, 0, tzinfo=timezone.utc),
            8,
        )
        self.assertEqual([slot.hour for slot in slots], [23, 20, 17, 14, 11, 8, 5, 2])
        for slot in slots:
            self.assertEqual(slot.minute, 30)
            self.assertTrue(heartbeat.in_dispatch_window(slot))

    def test_snapshot_before_the_commit_is_green(self):
        # Health is written at 17:37:36Z. The race that will commit is in
        # progress. The visible races-data commit is the 14:38Z cycle, about
        # three hours old, inside the 3-hour interval plus 45-minute grace.
        races = spec(RACES, "wallet races", ["12,42 * * * *"], "races-data")
        runs = [
            _disp(datetime(2026, 12, 5, 17, 37, 10, tzinfo=timezone.utc), conclusion=None),
            _disp(datetime(2026, 12, 5, 14, 37, 11, tzinfo=timezone.utc)),
            _disp(datetime(2026, 12, 5, 11, 37, 11, tzinfo=timezone.utc)),
            _disp(datetime(2026, 12, 5, 8, 37, 10, tzinfo=timezone.utc)),
        ]
        doc = _at_now([races], {RACES: runs}, {"races-data": "2026-12-05T14:38:52Z"}, SNAP)
        row = doc["workflows"][0]
        age_min = (SNAP - datetime(2026, 12, 5, 14, 38, 52, tzinfo=timezone.utc)).total_seconds() / 60.0
        # Older than twice the frozen 30-minute interval plus its grace, so
        # the old score called this commit stale. Inside the 3-hour grace.
        self.assertGreater(age_min, (2 * 30) + 15)
        self.assertLess(age_min, 180 + 45)
        self.assertEqual(row["crons"], ["12,42 * * * *"])
        self.assertEqual(row["interval_minutes"], 180)
        self.assertEqual(row["grace_minutes"], 45)
        self.assertEqual(row["last_conclusion"], "in_progress")
        self.assertEqual(row["data_branch"]["last_commit_at"], "2026-12-05T14:38:52Z")
        self.assertEqual(row["missed_count"], 0)
        self.assertFalse(row["missed_slot"])
        self.assertFalse(row["data_branch"]["stale"])
        self.assertEqual(row["consecutive_failures"], 0)
        self.assertEqual(row["status"], "green")
        self.assertEqual(doc["status"], "green")
        heartbeat.assert_public(doc)

    def test_a_commit_landing_after_a_late_snapshot_is_not_stale(self):
        # 14:38Z plus 3h45m is 18:23Z. At 18:24Z the previous commit is just
        # past interval + grace. A counted run that started a minute ago
        # stands in for the commit that has not landed. The stored commit
        # time does not change. A dispatch outside the window does not.
        now = datetime(2026, 12, 5, 18, 24, 0, tzinfo=timezone.utc)
        races = spec(RACES, "wallet races", ["12,42 * * * *"], "races-data")
        previous = _disp(datetime(2026, 12, 5, 14, 37, 11, tzinfo=timezone.utc))
        early = _disp(datetime(2026, 12, 5, 11, 37, 11, tzinfo=timezone.utc))
        inflight = _disp(
            datetime(2026, 12, 5, 18, 23, 0, tzinfo=timezone.utc),
            conclusion=None,
            event="schedule",
        )
        held = _at_now(
            [races],
            {RACES: [inflight, previous, early]},
            {"races-data": "2026-12-05T14:38:52Z"},
            now,
        )["workflows"][0]
        self.assertEqual(held["data_branch"]["last_commit_at"], "2026-12-05T14:38:52Z")
        self.assertFalse(held["data_branch"]["stale"])
        self.assertEqual(held["missed_count"], 0)
        self.assertEqual(held["status"], "green")

        bare = _at_now(
            [races],
            {RACES: [previous, early]},
            {"races-data": "2026-12-05T14:38:52Z"},
            now,
        )["workflows"][0]
        self.assertGreaterEqual(bare["missed_count"], 1)
        self.assertEqual(bare["status"], "amber")

        outside = _disp(datetime(2026, 12, 5, 18, 23, 0, tzinfo=timezone.utc), conclusion=None)
        self.assertFalse(heartbeat.in_dispatch_window(outside["at"]))
        skipped = _at_now(
            [races],
            {RACES: [outside, previous, early]},
            {"races-data": "2026-12-05T14:38:52Z"},
            now,
        )["workflows"][0]
        self.assertGreaterEqual(skipped["missed_count"], 1)
        self.assertEqual(skipped["status"], "amber")

    def test_one_missed_cycle_is_amber_and_two_are_red(self):
        races = spec(RACES, "wallet races", ["12,42 * * * *"], "races-data")
        one = _at_now(
            [races],
            {RACES: [
                _disp(datetime(2026, 12, 5, 11, 37, 11, tzinfo=timezone.utc)),
                _disp(datetime(2026, 12, 5, 8, 37, 10, tzinfo=timezone.utc)),
            ]},
            {"races-data": "2026-12-05T11:38:54Z"},
            SNAP,
        )["workflows"][0]
        self.assertEqual(one["missed_count"], 1)
        self.assertFalse(one["data_branch"]["stale"])
        self.assertEqual(one["consecutive_failures"], 0)
        self.assertEqual(one["status"], "amber")

        two = _at_now(
            [races],
            {RACES: [_disp(datetime(2026, 12, 5, 11, 37, 11, tzinfo=timezone.utc))]},
            {"races-data": "2026-12-05T11:38:54Z"},
            datetime(2026, 12, 5, 20, 37, 36, tzinfo=timezone.utc),
        )["workflows"][0]
        self.assertGreaterEqual(two["missed_count"], 2)
        self.assertTrue(two["data_branch"]["stale"])
        self.assertEqual(two["status"], "red")

    def test_a_failed_race_is_red(self):
        races = spec(RACES, "wallet races", ["12,42 * * * *"], "races-data")
        row = _at_now(
            [races],
            {RACES: [
                _disp(datetime(2026, 12, 5, 17, 37, 10, tzinfo=timezone.utc), conclusion="failure"),
                _disp(datetime(2026, 12, 5, 14, 37, 11, tzinfo=timezone.utc)),
            ]},
            {"races-data": "2026-12-05T14:38:52Z"},
            SNAP,
        )["workflows"][0]
        self.assertEqual(row["consecutive_failures"], 1)
        self.assertEqual(row["last_conclusion"], "failure")
        self.assertEqual(row["missed_count"], 0)
        self.assertEqual(row["status"], "red")
        # A later in-progress attempt does not clear that failure.
        retry = _at_now(
            [races],
            {RACES: [
                _disp(datetime(2026, 12, 5, 17, 40, 0, tzinfo=timezone.utc), conclusion=None),
                _disp(datetime(2026, 12, 5, 17, 37, 10, tzinfo=timezone.utc), conclusion="failure"),
                _disp(datetime(2026, 12, 5, 14, 37, 11, tzinfo=timezone.utc)),
            ]},
            {"races-data": "2026-12-05T14:38:52Z"},
            datetime(2026, 12, 5, 17, 41, 0, tzinfo=timezone.utc),
        )["workflows"][0]
        self.assertEqual(retry["last_conclusion"], "in_progress")
        self.assertEqual(retry["consecutive_failures"], 1)
        self.assertEqual(retry["status"], "red")

    def test_a_stuck_race_does_not_hold_the_branch(self):
        now = datetime(2026, 12, 5, 21, 0, 0, tzinfo=timezone.utc)
        started = datetime(2026, 12, 5, 20, 40, 0, tzinfo=timezone.utc)
        self.assertGreater(now - started, heartbeat.RACES_COMMIT_LAG)
        self.assertTrue(heartbeat.in_dispatch_window(started))
        races = spec(RACES, "wallet races", ["12,42 * * * *"], "races-data")
        row = _at_now(
            [races],
            {RACES: [
                _disp(started, conclusion=None),
                _disp(datetime(2026, 12, 5, 11, 37, 11, tzinfo=timezone.utc)),
            ]},
            {"races-data": "2026-12-05T11:38:54Z"},
            now,
        )["workflows"][0]
        self.assertEqual(row["last_conclusion"], "in_progress")
        self.assertTrue(row["data_branch"]["stale"])
        self.assertGreaterEqual(row["missed_count"], 2)
        self.assertEqual(row["status"], "red")

    def test_in_progress_dispatch_is_not_a_miss_for_guard_or_heartbeat(self):
        guard = spec(GUARD, "desk-data-guard", ["17 * * * *"])
        heart = spec(HEART, "Pipeline heartbeat", ["7 */3 * * *"])
        runs = {
            GUARD: [
                _disp(datetime(2026, 12, 5, 17, 37, 4, tzinfo=timezone.utc), conclusion=None),
                _disp(datetime(2026, 12, 5, 16, 37, 4, tzinfo=timezone.utc)),
            ],
            HEART: [
                _disp(datetime(2026, 12, 5, 17, 37, 3, tzinfo=timezone.utc), conclusion=None),
                _disp(datetime(2026, 12, 5, 14, 37, 3, tzinfo=timezone.utc)),
            ],
        }
        doc = _at_now([guard, heart], runs, {}, SNAP)
        by = {item["file"]: item for item in doc["workflows"]}
        self.assertEqual(by[GUARD]["last_conclusion"], "in_progress")
        self.assertEqual(by[GUARD]["missed_count"], 0)
        self.assertEqual(by[GUARD]["status"], "green")
        self.assertEqual(by[HEART]["last_conclusion"], "in_progress")
        self.assertEqual(by[HEART]["missed_count"], 0)
        self.assertEqual(by[HEART]["interval_minutes"], 180)
        self.assertEqual(by[HEART]["status"], "green")
        self.assertEqual(doc["status"], "green")

        # That same in-progress guard run does not cover the next hour's slot.
        aged = _at_now(
            [guard],
            {GUARD: runs[GUARD]},
            {},
            datetime(2026, 12, 5, 18, 40, tzinfo=timezone.utc),
        )["workflows"][0]
        self.assertEqual(aged["last_conclusion"], "in_progress")
        self.assertGreaterEqual(aged["missed_count"], 1)
        self.assertEqual(aged["status"], "amber")

        # A failure stays red while a later run has not finished.
        failed = _at_now(
            [guard],
            {GUARD: [
                _disp(datetime(2026, 12, 5, 17, 37, 4, tzinfo=timezone.utc), conclusion=None),
                _disp(datetime(2026, 12, 5, 16, 37, 4, tzinfo=timezone.utc), conclusion="failure"),
            ]},
            {},
            SNAP,
        )["workflows"][0]
        self.assertEqual(failed["consecutive_failures"], 1)
        self.assertEqual(failed["status"], "red")

    def test_an_in_progress_scan_does_not_refresh_a_stale_desk_branch(self):
        doc = health(
            [spec(DESK, "Solana desk scan", ["*/30 * * * *"], "desk-data")],
            {DESK: [
                {"at": at(timedelta(minutes=-1)), "conclusion": None, "event": "schedule"},
                run(-20),
            ]},
            {"desk-data": at(timedelta(hours=-3))},
        )
        row = doc["workflows"][0]
        self.assertEqual(row["missed_count"], 0)
        self.assertEqual(row["last_conclusion"], "in_progress")
        self.assertTrue(row["data_branch"]["stale"])
        self.assertEqual(row["status"], "red")

    def test_repeated_hung_starts_are_not_green(self):
        # Last real commit 14:38:52Z. Hung starts at 17:37, 20:37, and 23:37
        # never commit. A snapshot 26s after each later start must not stay
        # green: the new start does not refresh a commit older than
        # interval + grace + lag, and a start older than the lag is not coverage.
        races = spec(RACES, "wallet races", ["12,42 * * * *"], "races-data")
        commit = "2026-12-05T14:38:52Z"
        success = _disp(datetime(2026, 12, 5, 14, 37, 11, tzinfo=timezone.utc))
        hung = [
            _disp(datetime(2026, 12, 5, 17, 37, 10, tzinfo=timezone.utc), conclusion=None),
            _disp(datetime(2026, 12, 5, 20, 37, 10, tzinfo=timezone.utc), conclusion=None),
            _disp(datetime(2026, 12, 5, 23, 37, 10, tzinfo=timezone.utc), conclusion=None),
        ]
        runs = hung + [success]
        self.assertEqual(
            timedelta(minutes=180 + 45) + heartbeat.RACES_COMMIT_LAG,
            timedelta(minutes=240),
        )
        mid = _at_now(
            [races], {RACES: runs}, {"races-data": commit},
            datetime(2026, 12, 5, 20, 37, 36, tzinfo=timezone.utc),
        )["workflows"][0]
        self.assertNotEqual(mid["status"], "green")
        self.assertGreaterEqual(mid["missed_count"], 1)
        self.assertEqual(mid["data_branch"]["last_commit_at"], commit)

        late = _at_now(
            [races], {RACES: runs}, {"races-data": commit},
            datetime(2026, 12, 5, 23, 37, 36, tzinfo=timezone.utc),
        )["workflows"][0]
        self.assertNotEqual(late["status"], "green")
        self.assertGreaterEqual(late["missed_count"], 2)
        self.assertEqual(late["data_branch"]["last_commit_at"], commit)
        self.assertTrue(late["data_branch"]["stale"])
        self.assertEqual(late["status"], "red")
        heartbeat.assert_public(_at_now(
            [races], {RACES: runs}, {"races-data": commit},
            datetime(2026, 12, 5, 23, 37, 36, tzinfo=timezone.utc),
        ))

    def test_a_cancelled_dispatch_is_not_green_when_published(self):
        # Cancelled at 17:37. health.json is published at 17:41, before the
        # 17:30 slot is due at 18:15. The previous cycle succeeded. A cancel,
        # skip, or timeout is not coverage and is not green at publish time.
        races = spec(RACES, "wallet races", ["12,42 * * * *"], "races-data")
        published = datetime(2026, 12, 5, 17, 41, 0, tzinfo=timezone.utc)
        previous = _disp(datetime(2026, 12, 5, 14, 37, 11, tzinfo=timezone.utc))
        for conclusion in ("cancelled", "skipped", "timed_out"):
            row = _at_now(
                [races],
                {RACES: [
                    _disp(datetime(2026, 12, 5, 17, 37, 10, tzinfo=timezone.utc), conclusion=conclusion),
                    previous,
                ]},
                {"races-data": "2026-12-05T14:38:52Z"},
                published,
            )["workflows"][0]
            self.assertEqual(row["last_conclusion"], conclusion)
            self.assertNotEqual(row["status"], "green", conclusion)
            self.assertEqual(row["data_branch"]["last_commit_at"], "2026-12-05T14:38:52Z")
        due = _at_now(
            [races],
            {RACES: [
                _disp(datetime(2026, 12, 5, 17, 37, 10, tzinfo=timezone.utc), conclusion="cancelled"),
                previous,
            ]},
            {"races-data": "2026-12-05T14:38:52Z"},
            datetime(2026, 12, 5, 18, 15, 1, tzinfo=timezone.utc),
        )["workflows"][0]
        self.assertNotEqual(due["status"], "green")
        self.assertGreaterEqual(due["missed_count"], 1)


if __name__ == "__main__":
    unittest.main()
