"""Icon resolver pace, SVG rejection, checkpoints, persist restore, and budget."""
import hashlib
import importlib.util
import io
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

try:
    from PIL import Image
except ImportError:  # schema-check installs pillow before these tests when available
    Image = None

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
SCRIPT = os.path.join(ROOT, "tools", "resolve-icons.py")
# 1x1 PNG. Used when Pillow is not installed in the test environment.
MIN_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01"
    b"\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)


def load_resolver():
    spec = importlib.util.spec_from_file_location("resolve_icons", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def png_bytes(color=(12, 80, 160, 255)):
    if Image is None:
        return MIN_PNG
    buf = io.BytesIO()
    Image.new("RGBA", (8, 8), color).save(buf, format="PNG")
    return buf.getvalue()


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def read(self):
        return self.payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class ResolveIconsPace(unittest.TestCase):
    def test_geckoterminal_pause_is_at_least_three_seconds(self):
        src = Path(SCRIPT).read_text(encoding="utf-8")
        self.assertNotIn('src="geckoterminal", pause=2.1', src)
        self.assertEqual(src.count('src="geckoterminal", pause=3.0'), 4)
        self.assertNotIn("sanitize_svg", src)
        self.assertNotIn('p.write_bytes(b); return p.name', src)
        self.assertIn("looks_like_markup", src)
        self.assertNotIn(".icon-http-cache", src)
        pages = Path(ROOT, ".github", "workflows", "pages.yml").read_text(encoding="utf-8")
        self.assertNotIn("tools/.icon-http-cache", pages)
        self.assertIn("sightline-icon-rasters-", pages)


class ResolveIconsSafety(unittest.TestCase):
    def setUp(self):
        self.mod = load_resolver()
        self.tmp = tempfile.TemporaryDirectory()
        self.site = Path(self.tmp.name)
        (self.site / "dashboard" / "icons").mkdir(parents=True)
        self.persist = self.site / "persist"
        self.persist.mkdir()
        self.env = mock.patch.dict(os.environ, {
            "ICON_OFFLINE": "1",
            "ICON_PERSIST_DIR": str(self.persist),
            "ICON_BUDGET_SECONDS": "5",
        })
        self.env.start()
        self.mod.configure(self.site, refresh=False)

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_downloaded_svg_is_not_written(self):
        svg = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
        with mock.patch("urllib.request.urlopen", return_value=FakeResponse(svg)):
            self.mod.OFFLINE = False
            name = self.mod.save_image("https://example.test/icon.svg", "coin-bad")
        self.assertIsNone(name)
        self.assertFalse((self.mod.OUT / "coin-bad.svg").exists())
        self.assertFalse((self.mod.OUT / "coin-bad.png").exists())

    def test_xml_disguised_svg_is_not_written(self):
        svg = b'<?xml version="1.0"?><svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"></svg>'
        with mock.patch("urllib.request.urlopen", return_value=FakeResponse(svg)):
            self.mod.OFFLINE = False
            name = self.mod.save_image("https://example.test/icon.xml", "coin-xml")
        self.assertIsNone(name)
        self.assertEqual(list(self.mod.OUT.glob("coin-xml.*")), [])

    def test_svg_data_uri_is_rejected(self):
        name = self.mod.save_data_uri("data:image/svg+xml;base64,PHN2ZyBvbmxvYWQ9YWxlcnQoMSk+PC9zdmc+", "coin-data")
        self.assertIsNone(name)
        self.assertFalse((self.mod.OUT / "coin-data.svg").exists())

    def test_raster_download_still_becomes_png(self):
        if Image is None:
            self.skipTest("Pillow is required to normalize a raster download")
        with mock.patch("urllib.request.urlopen", return_value=FakeResponse(png_bytes())):
            self.mod.OFFLINE = False
            name = self.mod.save_image("https://example.test/icon.png", "coin-ok")
        self.assertEqual(name, "coin-ok.png")
        self.assertTrue((self.mod.OUT / "coin-ok.png").is_file())

    def test_local_monogram_svg_is_still_generated(self):
        name = self.mod.monogram("NOX", "coin-nox", "NOX")
        self.assertEqual(name, "coin-nox.svg")
        text = (self.mod.OUT / "coin-nox.svg").read_text(encoding="utf-8")
        self.assertIn("<svg ", text)
        self.assertNotIn("script", text)
        self.assertNotIn("onload", text)
        self.assertNotIn("href", text)

    def test_previous_third_party_svg_is_not_kept(self):
        svg_path = self.mod.OUT / "coin-bad.svg"
        svg_path.write_text('<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>', encoding="utf-8")
        self.mod.PRIOR = {"coins": {"BAD": {"src": "dashboard/icons/coin-bad.svg", "source": "dexscreener", "origin": "https://example.test/icon.svg"}}}
        self.assertIsNone(self.mod.kept_icon("coin", "BAD"))

    def test_previous_raster_icon_is_kept(self):
        png_path = self.mod.OUT / "coin-ok.png"
        png_path.write_bytes(png_bytes())
        self.mod.PRIOR = {"coins": {"OK": {"src": "dashboard/icons/coin-ok.png", "source": "dexscreener", "origin": "https://example.test/icon.png"}}}
        kept = self.mod.kept_icon("coin", "OK")
        self.assertEqual(kept["src"], "dashboard/icons/coin-ok.png")
        self.assertEqual(kept["source"], "dexscreener")


class ResolveIconsPersist(unittest.TestCase):
    def _site(self, tmp):
        site = Path(tmp)
        icons = site / "dashboard" / "icons"
        icons.mkdir(parents=True)
        (site / "solada").mkdir()
        (site / "solada" / "paper.json").write_text(json.dumps({
            "open": [{"ticker": "KEEP", "mint": "MintKeep1111111111111111111111111111111"}],
            "closed": [],
        }), encoding="utf-8")
        return site, icons

    def test_offline_run_writes_icons_json_before_exit(self):
        with tempfile.TemporaryDirectory() as tmp:
            site, icons = self._site(tmp)
            persist = Path(tmp) / "persist"
            env = os.environ.copy()
            env.update({
                "ICON_OFFLINE": "1",
                "ICON_BUDGET_SECONDS": "5",
                "ICON_PERSIST_DIR": str(persist),
            })
            proc = subprocess.run(
                [sys.executable, SCRIPT, str(site)],
                cwd=ROOT,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            doc = json.loads((icons / "icons.json").read_text(encoding="utf-8"))
            self.assertIn("KEEP", doc["coins"])
            self.assertTrue((persist / "rasters.json").is_file())
            self.assertFalse((persist / "icons.json").exists())

    def test_sigterm_keeps_checkpointed_icons(self):
        with tempfile.TemporaryDirectory() as tmp:
            site, icons = self._site(tmp)
            persist = Path(tmp) / "persist"
            env = os.environ.copy()
            env.update({
                "ICON_OFFLINE": "1",
                "ICON_BUDGET_SECONDS": "20",
                "ICON_HOLD_SECONDS": "8",
                "ICON_PERSIST_DIR": str(persist),
            })
            proc = subprocess.Popen(
                [sys.executable, SCRIPT, str(site)],
                cwd=ROOT,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            deadline = time.time() + 5
            while time.time() < deadline and not (icons / "icons.json").exists():
                time.sleep(0.05)
            self.assertTrue((icons / "icons.json").is_file())
            proc.send_signal(signal.SIGTERM)
            stdout, stderr = proc.communicate(timeout=5)
            self.assertEqual(proc.returncode, 0, stderr)
            doc = json.loads((icons / "icons.json").read_text(encoding="utf-8"))
            self.assertIn("KEEP", doc["coins"])
            self.assertTrue((persist / "rasters.json").is_file())
            self.assertFalse((persist / "icons.json").exists())

    def test_persist_cache_restores_a_resolved_icon(self):
        with tempfile.TemporaryDirectory() as tmp:
            site, icons = self._site(tmp)
            persist = Path(tmp) / "persist"
            persist.mkdir()
            (persist / "coin-keep.png").write_bytes(png_bytes())
            (persist / "rasters.json").write_text(json.dumps({
                "coins": {
                    "KEEP": {
                        "chain": "solana",
                        "src": "dashboard/icons/coin-keep.png",
                        "source": "dexscreener",
                        "origin": "https://example.test/keep.png",
                    }
                },
                "nfts": {},
            }), encoding="utf-8")
            env = os.environ.copy()
            env.update({
                "ICON_OFFLINE": "1",
                "ICON_BUDGET_SECONDS": "5",
                "ICON_PERSIST_DIR": str(persist),
            })
            proc = subprocess.run(
                [sys.executable, SCRIPT, str(site)],
                cwd=ROOT,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            doc = json.loads((icons / "icons.json").read_text(encoding="utf-8"))
            self.assertEqual(doc["coins"]["KEEP"]["source"], "dexscreener")
            self.assertEqual(doc["coins"]["KEEP"]["src"], "dashboard/icons/coin-keep.png")
            self.assertTrue((icons / "coin-keep.png").is_file())
            persisted = json.loads((persist / "rasters.json").read_text(encoding="utf-8"))
            self.assertEqual(persisted["coins"]["KEEP"]["source"], "dexscreener")
            self.assertNotIn("summary", persisted)

    def test_two_builds_see_changed_desk_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            site, icons = self._site(tmp)
            persist = Path(tmp) / "persist"
            persist.mkdir()
            (persist / "coin-keep.png").write_bytes(png_bytes())
            (persist / "rasters.json").write_text(json.dumps({
                "coins": {
                    "KEEP": {
                        "chain": "solana",
                        "src": "dashboard/icons/coin-keep.png",
                        "source": "dexscreener",
                        "origin": "https://example.test/keep.png",
                    }
                },
                "nfts": {},
            }), encoding="utf-8")
            env = os.environ.copy()
            env.update({
                "ICON_OFFLINE": "1",
                "ICON_BUDGET_SECONDS": "5",
                "ICON_PERSIST_DIR": str(persist),
            })
            first = subprocess.run(
                [sys.executable, SCRIPT, str(site)],
                cwd=ROOT, env=env, capture_output=True, text=True, check=False,
            )
            self.assertEqual(first.returncode, 0, first.stderr + first.stdout)
            first_doc = json.loads((icons / "icons.json").read_text(encoding="utf-8"))
            self.assertIn("KEEP", first_doc["coins"])
            self.assertNotIn("NEW", first_doc["coins"])
            (site / "solada" / "paper.json").write_text(json.dumps({
                "open": [
                    {"ticker": "KEEP", "mint": "MintKeep1111111111111111111111111111111"},
                    {"ticker": "NEW", "mint": "MintNew11111111111111111111111111111111"},
                ],
                "closed": [],
            }), encoding="utf-8")
            second = subprocess.run(
                [sys.executable, SCRIPT, str(site)],
                cwd=ROOT, env=env, capture_output=True, text=True, check=False,
            )
            self.assertEqual(second.returncode, 0, second.stderr + second.stdout)
            second_doc = json.loads((icons / "icons.json").read_text(encoding="utf-8"))
            self.assertEqual(second_doc["coins"]["KEEP"]["source"], "dexscreener")
            self.assertIn("NEW", second_doc["coins"])

    def test_corrupt_persist_metadata_is_nonfatal(self):
        with tempfile.TemporaryDirectory() as tmp:
            site, icons = self._site(tmp)
            persist = Path(tmp) / "persist"
            persist.mkdir()
            (persist / "rasters.json").write_text("{not-json", encoding="utf-8")
            (persist / "coin-keep.png").write_bytes(b"not-an-image")
            env = os.environ.copy()
            env.update({
                "ICON_OFFLINE": "1",
                "ICON_BUDGET_SECONDS": "5",
                "ICON_PERSIST_DIR": str(persist),
            })
            proc = subprocess.run(
                [sys.executable, SCRIPT, str(site)],
                cwd=ROOT, env=env, capture_output=True, text=True, check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            doc = json.loads((icons / "icons.json").read_text(encoding="utf-8"))
            self.assertIn("KEEP", doc["coins"])
            self.assertEqual(doc["coins"]["KEEP"]["source"], "monogram")

    def test_restored_icon_must_decode_as_a_raster(self):
        with tempfile.TemporaryDirectory() as tmp:
            site, icons = self._site(tmp)
            persist = Path(tmp) / "persist"
            persist.mkdir()
            (persist / "coin-keep.png").write_bytes(
                b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
            )
            (persist / "rasters.json").write_text(json.dumps({
                "coins": {
                    "KEEP": {
                        "src": "dashboard/icons/coin-keep.png",
                        "source": "dexscreener",
                        "origin": "https://example.test/keep.png",
                    }
                },
                "nfts": {},
            }), encoding="utf-8")
            env = os.environ.copy()
            env.update({
                "ICON_OFFLINE": "1",
                "ICON_BUDGET_SECONDS": "5",
                "ICON_PERSIST_DIR": str(persist),
            })
            proc = subprocess.run(
                [sys.executable, SCRIPT, str(site)],
                cwd=ROOT, env=env, capture_output=True, text=True, check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            doc = json.loads((icons / "icons.json").read_text(encoding="utf-8"))
            self.assertEqual(doc["coins"]["KEEP"]["source"], "monogram")
            self.assertFalse((icons / "coin-keep.png").exists())


class ResolveIconsBudgetAndCache(unittest.TestCase):
    def setUp(self):
        self.mod = load_resolver()
        self.tmp = tempfile.TemporaryDirectory()
        self.site = Path(self.tmp.name)
        (self.site / "dashboard" / "icons").mkdir(parents=True)
        self.persist = self.site / "persist"
        self.persist.mkdir()
        self.env = mock.patch.dict(os.environ, {
            "ICON_PERSIST_DIR": str(self.persist),
            "ICON_BUDGET_SECONDS": "2",
        })
        self.env.start()
        self.mod.configure(self.site, refresh=False)
        self.mod.OFFLINE = False

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_rate_limit_retry_wait_respects_the_budget(self):
        def boom(*args, **kwargs):
            raise urllib.error.HTTPError("https://example.test/x", 429, "slow down", hdrs=None, fp=None)

        started = time.monotonic()
        with mock.patch("urllib.request.urlopen", side_effect=boom):
            result = self.mod.http("https://example.test/x", src="test")
        elapsed = time.monotonic() - started
        self.assertIsNone(result)
        self.assertLess(elapsed, 3.0)

    def test_saved_http_cache_is_not_reused(self):
        cache_dir = Path(ROOT) / "tools" / ".icon-http-cache"
        cache_dir.mkdir(exist_ok=True)
        url = "https://example.test/desk-data/solana-desk/positions.json"
        key = hashlib.sha1((url + json.dumps("")).encode()).hexdigest()
        stale = cache_dir / key
        stale.write_text(json.dumps({"books": {"old": {"open": {"NEW": {"symbol": "STALE"}}}}}), encoding="utf-8")
        try:
            payload = {"books": {"fresh": {"open": {"NEW": {"symbol": "NEW"}}}}}
            with mock.patch("urllib.request.urlopen", return_value=FakeResponse(json.dumps(payload).encode())):
                got = self.mod.http(url, src="desk-data")
            self.assertEqual(got, payload)
        finally:
            if stale.exists():
                stale.unlink()

    def test_persist_growth_stays_bounded(self):
        self.mod.PERSIST_MAX_FILES = 2
        coins = {}
        for i, ticker in enumerate(("AAA", "BBB", "CCC")):
            name = f"coin-{ticker.lower()}.png"
            (self.mod.OUT / name).write_bytes(png_bytes((10 * i, 20, 30, 255)))
            coins[ticker] = {
                "src": f"dashboard/icons/{name}",
                "source": "dexscreener",
                "origin": f"https://example.test/{ticker}.png",
            }
            time.sleep(0.01)
        self.mod.persist_copy({"coins": coins, "nfts": {}})
        pngs = list(self.persist.glob("*.png"))
        self.assertLessEqual(len(pngs), 2)
        self.assertTrue((self.persist / "rasters.json").is_file())
        self.assertFalse((self.persist / "icons.json").exists())


if __name__ == "__main__":
    unittest.main()
