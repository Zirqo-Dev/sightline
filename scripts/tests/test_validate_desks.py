"""Desk-data validation reads main's desks.json, not a stale copy on the data branch."""
import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
SCRIPT = os.path.join(ROOT, "scripts", "validate-desks.py")


class ValidateDesksIndex(unittest.TestCase):
    def test_repo_index_matches_the_desks_schema(self):
        run = subprocess.run([sys.executable, SCRIPT], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn("ok desks.json (desks)", run.stdout)

    def test_stale_desks_json_in_the_data_dir_is_ignored(self):
        with tempfile.TemporaryDirectory() as data:
            with open(os.path.join(data, "desks.json"), "w", encoding="utf-8") as fh:
                json.dump({"schema_version": 2, "desks": []}, fh)
            run = subprocess.run([sys.executable, SCRIPT, data], capture_output=True, text=True)
            self.assertNotEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertIn("MISSING solada/log.json", run.stdout)
            self.assertIn("ok desks.json (desks)", run.stdout)

    def test_explicit_desks_path_still_selects_the_index(self):
        with tempfile.TemporaryDirectory() as data:
            desks = os.path.join(data, "desks.json")
            with open(desks, "w", encoding="utf-8") as fh:
                json.dump({"schema_version": 2, "desks": []}, fh)
            run = subprocess.run(
                [sys.executable, SCRIPT, data, "--desks", desks],
                capture_output=True, text=True,
            )
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertIn("ok desks.json (desks)", run.stdout)


if __name__ == "__main__":
    unittest.main()
