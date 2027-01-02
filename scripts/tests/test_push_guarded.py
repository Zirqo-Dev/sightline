"""Offline publish retries. Temporary git repos only. No network."""
import hashlib
import os
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
HELPER = os.path.join(ROOT, "scripts", "push-guarded.sh")
GUARD = os.path.join(ROOT, "scripts", "privacy-guard.sh")
IDENTITY = hashlib.sha256(b"zzsynthetic" + b"identityblocktoken").hexdigest()
BRANCH = "desk-data"
# Built at runtime so this source file does not contain the guarded token.
LEAK = '{"' + "wallet_" + 'snapshot":true}\n'


def _env():
    env = os.environ.copy()
    env["PRIVACY_IDENTITY_HASHES"] = IDENTITY
    env.pop("SIGHTLINE_PRIVATE_TOKEN", None)
    env.pop("PRIVACY_IDENTITY_KEY", None)
    env.pop("PRIVACY_GUARD_PATTERNS", None)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_AUTHOR_NAME"] = "desk-bot"
    env["GIT_AUTHOR_EMAIL"] = "desk-bot@example.com"
    env["GIT_COMMITTER_NAME"] = "desk-bot"
    env["GIT_COMMITTER_EMAIL"] = "desk-bot@example.com"
    return env


def _git(cwd, *args):
    subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True, env=_env(),
    )


def _write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)


def _pair():
    tmp = tempfile.mkdtemp()
    bare = os.path.join(tmp, "origin.git")
    data = os.path.join(tmp, "data")
    subprocess.run(["git", "init", "--bare", "-b", BRANCH, bare], check=True, capture_output=True, text=True)
    subprocess.run(["git", "init", "-b", BRANCH, data], check=True, capture_output=True, text=True)
    _git(data, "config", "user.name", "desk-bot")
    _git(data, "config", "user.email", "desk-bot@example.com")
    _write(os.path.join(data, "reports", "status", "day.json"), '{"ok":true}\n')
    _git(data, "add", "reports/status/day.json")
    _git(data, "commit", "-q", "-m", "seed")
    _git(data, "remote", "add", "origin", bare)
    _git(data, "push", "-q", "origin", "HEAD:" + BRANCH)
    return tmp, bare, data


def _publish(data, guard=GUARD):
    return subprocess.run(
        [
            "bash", HELPER,
            "--root", data,
            "--guard", guard,
            "--refspec", "HEAD:" + BRANCH,
            "--sleep-base", "0",
        ],
        cwd=data, env=_env(), text=True, capture_output=True,
    )


def _tip(bare):
    return subprocess.check_output(["git", "-C", bare, "rev-parse", BRANCH], text=True).strip()


def _show(bare, path):
    return subprocess.check_output(["git", "-C", bare, "show", BRANCH + ":" + path], text=True)


class PushGuardedTests(unittest.TestCase):
    def tearDown(self):
        tmp = getattr(self, "tmp", None)
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_normal_first_push(self):
        self.tmp, bare, data = _pair()
        before = _tip(bare)
        _write(os.path.join(data, "reports", "status", "day.json"), '{"ok":true,"n":1}\n')
        _git(data, "add", "reports/status/day.json")
        _git(data, "commit", "-q", "-m", "first")
        proc = _publish(data)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("privacy-guard: OK", proc.stdout)
        self.assertNotEqual(_tip(bare), before)
        self.assertIn('"n":1', _show(bare, "reports/status/day.json"))

    def test_clean_retry_after_rebase(self):
        self.tmp, bare, data = _pair()
        other = os.path.join(self.tmp, "other")
        subprocess.run(
            ["git", "clone", "-b", BRANCH, bare, other],
            check=True, capture_output=True, text=True,
        )
        _git(other, "config", "user.name", "desk-bot")
        _git(other, "config", "user.email", "desk-bot@example.com")
        _write(os.path.join(other, "reports", "status", "other.json"), '{"from":"other"}\n')
        _git(other, "add", "reports/status/other.json")
        _git(other, "commit", "-q", "-m", "other")
        _git(other, "push", "-q", "origin", "HEAD:" + BRANCH)
        remote_after_other = _tip(bare)

        _write(os.path.join(data, "reports", "status", "day.json"), '{"ok":true,"n":2}\n')
        _git(data, "add", "reports/status/day.json")
        _git(data, "commit", "-q", "-m", "local")
        proc = _publish(data)
        combined = proc.stdout + proc.stderr
        self.assertEqual(proc.returncode, 0, combined)
        self.assertIn("push conflict, retry 1", combined)
        self.assertGreaterEqual(combined.count("privacy-guard: OK"), 2)
        self.assertNotEqual(_tip(bare), remote_after_other)
        self.assertIn('"n":2', _show(bare, "reports/status/day.json"))
        self.assertIn('"from":"other"', _show(bare, "reports/status/other.json"))

    def test_privacy_failure_after_rebase_blocks_retry(self):
        self.tmp, bare, data = _pair()
        other = os.path.join(self.tmp, "other")
        subprocess.run(
            ["git", "clone", "-b", BRANCH, bare, other],
            check=True, capture_output=True, text=True,
        )
        _git(other, "config", "user.name", "desk-bot")
        _git(other, "config", "user.email", "desk-bot@example.com")
        _write(os.path.join(other, "reports", "status", "leak.json"), LEAK)
        _git(other, "add", "reports/status/leak.json")
        _git(other, "commit", "-q", "-m", "other")
        _git(other, "push", "-q", "origin", "HEAD:" + BRANCH)
        blocked_tip = _tip(bare)

        _write(os.path.join(data, "reports", "status", "day.json"), '{"ok":true,"n":3}\n')
        _git(data, "add", "reports/status/day.json")
        _git(data, "commit", "-q", "-m", "local")
        proc = _publish(data)
        combined = proc.stdout + proc.stderr
        self.assertNotEqual(proc.returncode, 0, combined)
        self.assertIn("push conflict, retry 1", combined)
        self.assertIn("privacy guard failed; not publishing", combined)
        self.assertEqual(_tip(bare), blocked_tip)
        names = subprocess.check_output(
            ["git", "-C", bare, "ls-tree", "-r", "--name-only", BRANCH], text=True,
        )
        self.assertNotIn("n\":3", _show(bare, "reports/status/day.json"))
        self.assertIn("reports/status/leak.json", names)

    def test_missing_guard_does_not_push(self):
        self.tmp, bare, data = _pair()
        before = _tip(bare)
        _write(os.path.join(data, "reports", "status", "day.json"), '{"ok":true,"n":4}\n')
        _git(data, "add", "reports/status/day.json")
        _git(data, "commit", "-q", "-m", "local")
        proc = _publish(data, guard=os.path.join(self.tmp, "missing-guard.sh"))
        combined = proc.stdout + proc.stderr
        self.assertNotEqual(proc.returncode, 0, combined)
        self.assertIn("privacy guard is missing; not publishing", combined)
        self.assertEqual(_tip(bare), before)


class PublisherWorkflowTests(unittest.TestCase):
    def _text(self, rel):
        with open(os.path.join(ROOT, rel), encoding="utf-8") as handle:
            return handle.read()

    def test_retry_publishers_rerun_the_guard_before_each_push(self):
        publishers = (
            ".github/workflows/daily-status.yml",
            ".github/workflows/run-forensics.yml",
            ".github/workflows/solana-desk-scan.yml",
            ".github/workflows/solada-prefilter.yml",
        )
        for rel in publishers:
            text = self._text(rel)
            self.assertIn("scripts/push-guarded.sh", text, rel)
            self.assertIn("HEAD:desk-data", text, rel)
            self.assertNotIn("git pull --rebase origin desk-data", text, rel)

    def test_nft_publish_script_guards_each_push(self):
        text = self._text("nft/loop/publish_nft_data.sh")
        self.assertIn("privacy-guard.sh", text)
        self.assertIn("run_guard", text)
        push_at = text.index('git_auth push origin "HEAD:${dest}"')
        guard_at = text.index("run_guard")
        self.assertLess(guard_at, push_at)


if __name__ == "__main__":
    unittest.main()
