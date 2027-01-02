"""Group (b) collector passes. Synthetic mints only. Flags default off."""
import hashlib
import inspect
import io
import json
import os
import re
import subprocess
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from desk import collect_ext, run, v2log
from tests.decision_market import address_n

T0 = 1_800_000_000
REPO = Path(__file__).resolve().parents[2]
DESK = Path(__file__).resolve().parents[1]
SCAN_ID = "20270115T0800"
_HEX64 = re.compile(r"[0-9a-fA-F]{64}")
_NEW_PREFIXES = ("universe-snaps-", "long-follow-", "ext-run-")


def _mark():
    return chr(48) + chr(120)


def _evm():
    """EVM-shaped token. The prefix is built at runtime."""
    return _mark() + ("a" * 40)


def _pair(mint, pool, *, sol=80, token=1_000_000, native="0.25", usd="1.5", dex="pumpswap", liq_usd=424242.5):
    return {
        "chainId": "solana",
        "dexId": dex,
        "pairAddress": pool,
        "quoteToken": {"address": run.SOL},
        "baseToken": {"address": mint, "symbol": "T"},
        "priceNative": native,
        "priceUsd": usd,
        "liquidity": {"quote": sol, "base": token, "usd": liq_usd},
        "txns": {"h1": {"buys": 3, "sells": 2}},
    }


def _null_pair(mint, pool):
    doc = _pair(mint, pool, sol=None, token=None)
    doc["liquidity"] = {"usd": 424242.5}
    return doc


def _pool(t0, pool, obs=None):
    return {
        "t0_s": t0, "pool": pool, "k_series": [], "obs": list(obs or []), "snap_stems": [],
    }


def _lines(path):
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def _v2_rows(data_dir, prefix):
    folder = os.path.join(data_dir, "v2")
    rows = []
    if not os.path.isdir(folder):
        return rows
    for name in sorted(os.listdir(folder)):
        if name.startswith(prefix) and name.endswith(".jsonl"):
            rows.extend(_lines(os.path.join(folder, name)))
    return rows


def _tree(root):
    out = {}
    for dirpath, dirnames, names in os.walk(root):
        dirnames.sort()
        for name in sorted(names):
            path = os.path.join(dirpath, name)
            rel = os.path.relpath(path, root)
            with open(path, "rb") as fh:
                out[rel] = fh.read()
    return out


def _new_text(root):
    parts = []
    for dirpath, _, names in os.walk(root):
        for name in names:
            if name.startswith(_NEW_PREFIXES) or name == collect_ext.STATE_NAME:
                with open(os.path.join(dirpath, name), encoding="utf-8") as fh:
                    parts.append(fh.read())
    return "\n".join(parts)


class _Env(unittest.TestCase):
    def setUp(self):
        self._saved = {
            "SOLANA_DESK_COLLECT_EXT": os.environ.get("SOLANA_DESK_COLLECT_EXT"),
            "SOLANA_DESK_V2_LOG": os.environ.get("SOLANA_DESK_V2_LOG"),
        }
        os.environ.pop("SOLANA_DESK_COLLECT_EXT", None)
        os.environ["SOLANA_DESK_V2_LOG"] = "1"
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data = self.tmp.name

    def tearDown(self):
        for key, value in self._saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def flag(self, value):
        if value is None:
            os.environ.pop("SOLANA_DESK_COLLECT_EXT", None)
        else:
            os.environ["SOLANA_DESK_COLLECT_EXT"] = value

    def arm(self, scan_id, now, pools, candidates, snaps=None):
        folder = os.path.join(self.data, "v2")
        os.makedirs(folder, exist_ok=True)
        rows = [{"type": "scan", "v": 1, "scan_id": scan_id, "t_s": int(now)}]
        rows.extend(candidates)
        with open(os.path.join(folder, "manifest-20000101.jsonl"), "w", encoding="utf-8") as fh:
            for row in rows:
                fh.write(json.dumps(row, sort_keys=True) + "\n")
        if snaps:
            with open(os.path.join(folder, "pool-snaps-20000101.jsonl"), "w", encoding="utf-8") as fh:
                for row in snaps:
                    fh.write(json.dumps(row, sort_keys=True) + "\n")
        v2log.save_seen(self.data, {"v": 1, "pools": pools})

    def go(self, scan_id=SCAN_ID, now=T0, get=None, now_fn=None):
        if now_fn is None:
            def now_fn():
                return now
        return collect_ext.run(self.data, run_id=scan_id, now_fn=now_fn, get=get)


class Flags(_Env):
    def test_parse_table(self):
        off = [
            (None, False),
            ("", False),
            (" ", False),
            ("0", False),
            ("off", False),
            (" OFF ", False),
            ("b9", True),
            ("b5", True),
            ("b2,b5", True),
            ("b2,b9", True),
            ("B2,b9", True),
            (",", True),
            (",,", True),
            (" , ", True),
            (" , , ", True),
            ("b2;b3", True),
            ("b2,\u00e9", True),
            ("b2," + ("b4," * 40), True),
            ("garbage", True),
            ("b2,b3x", True),
        ]
        for raw, rejected in off:
            passes, got = collect_ext.parse_flags(raw)
            self.assertEqual(passes, set(), raw)
            self.assertEqual(got, rejected, raw)
        self.assertEqual(collect_ext.parse_flags("b2,,b4"), ({"b2", "b4"}, False))
        self.assertEqual(collect_ext.parse_flags("b2,b2"), ({"b2"}, False))
        self.assertEqual(collect_ext.parse_flags(" B2 , b4 "), ({"b2", "b4"}, False))
        self.assertEqual(collect_ext.parse_flags("b2,b3,b4"), ({"b2", "b3", "b4"}, False))
        self.assertGreater(len("b2," + ("b4," * 40)), 64)

    def test_read_exception_rejects_and_writes_no_pass_rows(self):
        mint = address_n(20)
        self.flag("b2")
        self.arm(SCAN_ID, T0, {}, [{
            "type": "candidate", "scan_id": SCAN_ID, "mint": mint, "t_s": T0,
            "pool_lookup": "not_attempted",
        }])
        real = os.environ.get

        def boom(key, default=None):
            if key == "SOLANA_DESK_COLLECT_EXT":
                raise OSError("injected")
            return real(key, default)

        calls = []
        with patch("os.environ.get", boom):
            out = self.go(get=lambda url, headers=None: calls.append(url) or {"pairs": []})
        self.assertEqual(calls, [])
        self.assertEqual(out["b2_read"], 0)
        row = _v2_rows(self.data, "ext-run-")[0]
        self.assertEqual(row["flag_parse"], "rejected")
        self.assertEqual(row["b2_written"], 0)
        self.assertEqual(_v2_rows(self.data, "universe-snaps-"), [])

    def test_unknown_token_does_not_leave_b2_on(self):
        mint = address_n(21)
        self.flag("b2,b9")
        self.arm(SCAN_ID, T0, {}, [{
            "type": "candidate", "scan_id": SCAN_ID, "mint": mint, "t_s": T0,
            "pool_lookup": "not_attempted",
        }])
        calls = []
        self.go(get=lambda url, headers=None: calls.append(url) or [_pair(mint, address_n(22))])
        self.assertEqual(calls, [])
        row = _v2_rows(self.data, "ext-run-")[0]
        self.assertEqual(row["flag_parse"], "rejected")
        self.assertEqual(row["b2_eligible"], 0)
        self.flag("B2,b9")
        self.go(get=lambda url, headers=None: calls.append(url) or [])
        self.assertEqual(calls, [])
        self.assertTrue(all(item["flag_parse"] == "rejected" for item in _v2_rows(self.data, "ext-run-")))

    def test_b5_turns_every_pass_off(self):
        mint = address_n(23)
        self.arm(SCAN_ID, T0, {}, [{
            "type": "candidate", "scan_id": SCAN_ID, "mint": mint, "t_s": T0,
            "pool_lookup": "not_attempted",
        }])
        for value in ("b5", "b2,b5"):
            self.flag(value)
            calls = []
            out = self.go(get=lambda url, headers=None: calls.append(url) or [_pair(mint, address_n(24))])
            self.assertEqual(calls, [], value)
            self.assertEqual(out["b2_eligible"], 0, value)
            self.assertEqual(out["b2_read"], 0, value)
            self.assertEqual(out["b3_read"], 0, value)
            self.assertEqual(out["b2_written"], 0, value)
            self.assertEqual(_v2_rows(self.data, "ext-run-")[-1]["flag_parse"], "rejected", value)
        self.assertEqual(_v2_rows(self.data, "universe-snaps-"), [])
        self.assertEqual(_v2_rows(self.data, "long-follow-"), [])

    def test_commas_only_are_rejected(self):
        mint = address_n(25)
        self.arm(SCAN_ID, T0, {}, [{
            "type": "candidate", "scan_id": SCAN_ID, "mint": mint, "t_s": T0,
            "pool_lookup": "not_attempted",
        }])
        for value in (",", ",,", " , ", " , , "):
            passes, rejected = collect_ext.parse_flags(value)
            self.assertEqual(passes, set(), value)
            self.assertTrue(rejected, value)
            self.flag(value)
            calls = []
            out = self.go(get=lambda url, headers=None: calls.append(url) or [_pair(mint, address_n(26))])
            self.assertEqual(calls, [], value)
            self.assertEqual(out["b2_written"], 0, value)
            self.assertEqual(out["b3_written"], 0, value)
            self.assertEqual(_v2_rows(self.data, "ext-run-")[-1]["flag_parse"], "rejected", value)
        self.assertEqual(_v2_rows(self.data, "universe-snaps-"), [])

    def test_clean_off_writes_nothing(self):
        for value in (None, "", " ", "0", "off"):
            self.flag(value)
            self.assertIsNone(self.go(get=lambda url, headers=None: (_ for _ in ()).throw(AssertionError(url))))
        self.assertFalse(os.path.isdir(os.path.join(self.data, "v2")))


class Hook(_Env):
    def _http(self, pages, calls, timeouts):
        def urlopen(req, timeout=15):
            url = req.full_url
            calls.append(url)
            timeouts.append(timeout)
            if url.endswith("/token-profiles/latest/v1"):
                body = pages
            elif url.endswith("/token-boosts/latest/v1"):
                body = []
            elif "/tokens/v1/solana/" in url:
                ids = url.split("/tokens/v1/solana/")[-1].split(",")
                body = [_pair(mint, address_n(8000)) for mint in ids if _mint_ok(mint)]
            elif "/latest/dex/tokens/" in url:
                mint = url.rstrip("/").split("/")[-1]
                body = {"pairs": [_pair(mint, address_n(8000))]} if _mint_ok(mint) else {"pairs": []}
            elif "rugcheck" in url:
                body = {"mintAuthority": None, "freezeAuthority": None, "topHolders": [], "score_normalised": 1}
            elif "jup.ag" in url:
                body = {"outAmount": "1", "priceImpactPct": "0.01", "routePlan": [1]}
            else:
                raise AssertionError(url)
            payload = json.dumps(body).encode()

            class Resp:
                def read(self):
                    return payload

                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    return False

            return Resp()
        return urlopen

    def _main(self, flag, pages, *, mono=None):
        calls, timeouts = [], []
        clock = {"i": 0}
        self.flag(flag)

        def time_fn():
            return T0

        def stable():
            clock["i"] += 1
            return clock["i"] * 0.01

        urlopen = self._http(pages, calls, timeouts)
        patches = [
            patch("time.time", time_fn),
            patch("time.sleep", lambda _s: None),
            patch("time.monotonic", stable),
            patch("urllib.request.urlopen", urlopen),
        ]
        if mono is not None:
            patches.append(patch("desk.collect_ext._now_mono", mono))
        started = patches[0]
        with started:
            for item in patches[1:]:
                item.start()
            try:
                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    code = run.main(["--mode", "scan", "--data-dir", self.data])
            finally:
                for item in patches[1:]:
                    item.stop()
        return code, calls, timeouts

    def test_hook_source_is_after_scan_and_catches_system_exit(self):
        src = inspect.getsource(run.main)
        self.assertLess(src.index("scan("), src.index("collect_ext"))
        self.assertLess(src.index("duplicate"), src.index("collect_ext"))
        self.assertIn("except (Exception, SystemExit)", src)
        self.assertNotIn("KeyboardInterrupt", src)
        self.assertNotIn("collect_ext", inspect.getsource(run.scan))
        desk = DESK / "desk"
        for path in desk.glob("*.py"):
            text = path.read_text(encoding="utf-8")
            if path.name == "run.py":
                self.assertEqual(text.count("collect_ext"), 2)
                self.assertNotIn("ABCDEFGHIJKLMNOPQRSTUVWXYZ", text)
            else:
                self.assertNotIn("collect_ext", text)

    def test_bad_lead_strings_are_not_stored(self):
        evm = _evm()
        comma = "Mint" + ("A" * 20) + "," + ("B" * 10)
        long = "A" * 80
        short = "2" * 32
        pages = [
            {"chainId": "solana", "tokenAddress": evm},
            {"chainId": "solana", "tokenAddress": comma},
            {"chainId": "solana", "tokenAddress": long},
            {"chainId": "solana", "tokenAddress": short},
            {"chainId": "solana", "tokenAddress": address_n(2)},
        ]
        code, _calls, _timeouts = self._main("b2,b4", pages)
        self.assertEqual(code, 0)
        blob = "\n".join(data.decode("utf-8", "replace") for data in _tree(self.data).values())
        self.assertNotIn(evm, blob)
        self.assertNotIn(comma, blob)
        self.assertNotIn(long, blob)
        self.assertNotIn(short, blob)
        fresh = _new_text(self.data)
        self.assertNotIn(_mark(), fresh.lower())
        self.assertIsNone(_HEX64.search(fresh))
        self.assertIn("invalid:len80", blob)

    def test_mode_scan_reaches_the_hook(self):
        pages = [{"chainId": "solana", "tokenAddress": address_n(1)}]
        code, calls, timeouts = self._main("b2,b4", pages)
        self.assertEqual(code, 0)
        self.assertIn("desk.collect_ext", __import__("sys").modules)
        rows = _v2_rows(self.data, "ext-run-")
        self.assertEqual(len(rows), 1)
        self.assertNotIn("flag_parse", rows[0])
        self.assertNotIn("no_v2_header", rows[0])
        health = json.load(open(os.path.join(self.data, "health.json"), encoding="utf-8"))
        self.assertEqual(health["mode"], "scan")
        self.assertTrue(any("/tokens/v1/" not in url for url in calls))

    def test_flag_off_does_not_import(self):
        import sys
        sys.modules.pop("desk.collect_ext", None)
        pages = [{"chainId": "solana", "tokenAddress": address_n(1)}]
        code, _calls, _timeouts = self._main(None, pages)
        self.assertEqual(code, 0)
        self.assertNotIn("desk.collect_ext", sys.modules)
        self.assertEqual(_v2_rows(self.data, "ext-run-"), [])

    def test_duplicate_slot_skips_the_hook(self):
        pages = [{"chainId": "solana", "tokenAddress": address_n(n)} for n in range(1, 14)]
        code, _calls, _timeouts = self._main("b2,b3,b4", pages)
        self.assertEqual(code, 0)
        before = _v2_rows(self.data, "ext-run-")
        self.assertEqual(len(before), 1)
        code, calls, _timeouts = self._main("b2,b3,b4", pages)
        self.assertEqual(code, 0)
        self.assertEqual(_v2_rows(self.data, "ext-run-"), before)
        self.assertEqual(calls, [])

    def test_module_raise_writes_a_hook_error_row(self):
        self._use_loaded()
        self._failure(
            lambda: patch.object(collect_ext, "run", side_effect=RuntimeError("injected")),
            hook_error="RuntimeError",
        )

    def test_import_error_writes_a_hook_error_row(self):
        self._import_failure(ImportError("injected"), "ImportError")

    def test_syntax_error_writes_a_hook_error_row(self):
        self._import_failure(SyntaxError("injected"), "SyntaxError")

    def test_deadline_writes_a_hook_error_row(self):
        state = {"n": 0}

        def mono():
            state["n"] += 1
            return 0.0 if state["n"] == 1 else 1000.0

        self._failure(
            lambda: patch("desk.collect_ext._now_mono", mono),
            preload=True,
            hook_error="DeadlineExceeded",
        )

    def test_readonly_write_matches_flag_off(self):
        real_open = open

        def guarded(file, mode="r", *args, **kwargs):
            name = os.path.basename(str(file))
            writing = any(bit in mode for bit in ("w", "a", "x"))
            if writing and (
                name.startswith("universe-snaps")
                or name.startswith("long-follow")
                or name.startswith("ext-run")
                or name.startswith("ext-follow-state")
            ):
                raise PermissionError(13, "read-only", str(file))
            return real_open(file, mode, *args, **kwargs)

        self._failure(lambda: patch("builtins.open", guarded))

    def test_hook_error_write_failure_is_swallowed(self):
        before = _tree(self.data)
        with patch("desk.v2log.append_jsonl", side_effect=OSError("read-only")):
            collect_ext.note_hook_error(
                self.data, SCAN_ID, RuntimeError("secret /tmp/value"), now_fn=lambda: T0,
            )
        self.assertEqual(_tree(self.data), before)
        self.assertEqual(_v2_rows(self.data, "ext-run-"), [])

    def test_import_stub_write_failure_is_swallowed(self):
        import builtins
        real_open = open
        real_import = builtins.__import__

        def guarded(file, mode="r", *args, **kwargs):
            name = os.path.basename(str(file))
            writing = any(bit in mode for bit in ("w", "a", "x"))
            if writing and name.startswith("ext-run"):
                raise PermissionError(13, "read-only", str(file))
            return real_open(file, mode, *args, **kwargs)

        def hooked(name, globals=None, locals=None, fromlist=(), level=0):
            if name == "desk.collect_ext" or (fromlist and "collect_ext" in fromlist):
                raise ImportError("injected")
            return real_import(name, globals, locals, fromlist, level)

        off = tempfile.mkdtemp()
        self.addCleanup(lambda: subprocess.call(["rm", "-rf", off]))
        pages = self._market()
        saved = self.data
        self.data = off
        try:
            code, _c, _t = self._main(None, pages)
        finally:
            self.data = saved
        self.assertEqual(code, 0)
        with patch("builtins.open", guarded), patch("builtins.__import__", hooked):
            code, _c, _t = self._main("b2", pages)
        self.assertEqual(code, 0)
        self.assertEqual(_tree(off), _tree(self.data))

    def _use_loaded(self):
        import desk
        import sys
        # A later import can leave a second module on the package. The hook
        # uses that attribute, so point it back at the module this file holds.
        desk.collect_ext = collect_ext
        sys.modules["desk.collect_ext"] = collect_ext

    def test_keyboard_interrupt_propagates(self):
        pages = [{"chainId": "solana", "tokenAddress": address_n(1)}]
        self._use_loaded()
        with patch.object(collect_ext, "run", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self._main("b2", pages)

    def test_system_exit_is_swallowed(self):
        pages = [{"chainId": "solana", "tokenAddress": address_n(1)}]
        self._use_loaded()
        with patch.object(collect_ext, "run", side_effect=SystemExit(3)):
            code, _calls, _timeouts = self._main("b2", pages)
        self.assertEqual(code, 0)
        rows = _v2_rows(self.data, "ext-run-")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["outcome"], "hook_error")
        self.assertEqual(rows[0]["error_class"], "SystemExit")
        self.assertEqual(set(rows[0]), set(collect_ext._RUN_KEYS))
        self.assertEqual(rows[0]["b2_read"], 0)
        self.assertEqual(rows[0]["b3_read"], 0)
        self.assertNotIn("code", rows[0])
        self.assertNotIn("SystemExit(3)", json.dumps(rows[0]))

    def _market(self):
        return [{"chainId": "solana", "tokenAddress": address_n(n)} for n in range(1, 14)]

    def _failure(self, factory, preload=False, hook_error=None):
        off = tempfile.mkdtemp()
        self.addCleanup(lambda: subprocess.call(["rm", "-rf", off]))
        pages = self._market()
        saved = self.data
        self.data = off
        try:
            code, _c, _t = self._main(None, pages)
        finally:
            self.data = saved
        self.assertEqual(code, 0)
        if preload:
            import desk.collect_ext  # noqa: F401
        ctx = factory()
        with ctx:
            code, _c, _t = self._main("b2,b3,b4", pages)
        self.assertEqual(code, 0)
        if hook_error is None:
            self.assertEqual(_tree(off), _tree(self.data))
            return
        off_tree, on_tree = _tree(off), _tree(self.data)
        for rel, data in off_tree.items():
            self.assertEqual(on_tree.get(rel), data, rel)
        extras = sorted(set(on_tree) - set(off_tree))
        self.assertEqual(len(extras), 1, extras)
        text = on_tree[extras[0]].decode("utf-8")
        self.assertTrue(os.path.basename(extras[0]).startswith("ext-run-"))
        self.assertNotIn("injected", text)
        self.assertIsNone(_HEX64.search(text))
        rows = [json.loads(line) for line in text.splitlines() if line.strip()]
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["outcome"], "hook_error")
        self.assertEqual(row["error_class"], hook_error)
        self.assertEqual(set(row), set(collect_ext._RUN_KEYS))
        for key in (
            "b2_eligible", "b2_read", "b2_written",
            "b3_eligible", "b3_read", "b3_written",
            "b3_shape_fail", "b3_call_fail", "cap_left",
            "b4_fallback_present", "b4_fallback_absent",
        ):
            self.assertEqual(row[key], 0, key)

    def _import_failure(self, exc, class_name):
        import builtins
        real = builtins.__import__

        def hooked(name, globals=None, locals=None, fromlist=(), level=0):
            if name == "desk.collect_ext" or (fromlist and "collect_ext" in fromlist):
                raise exc
            return real(name, globals, locals, fromlist, level)

        self._failure(lambda: patch("builtins.__import__", hooked), hook_error=class_name)


def _mint_ok(mint):
    return bool(run.solana_address(mint))


class Passes(_Env):
    def test_b2_reads_once_and_records_lag(self):
        mint = address_n(30)
        pool = address_n(31)
        earlier = T0 - 600
        folder = os.path.join(self.data, "v2")
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, "manifest-19991231.jsonl"), "w", encoding="utf-8") as fh:
            fh.write(json.dumps({
                "type": "candidate", "scan_id": "old", "mint": mint, "t_s": earlier,
                "pool_lookup": "not_attempted",
            }) + "\n")
        self.flag("b2,b4")
        self.arm(SCAN_ID, T0, {}, [{
            "type": "candidate", "scan_id": SCAN_ID, "mint": mint, "t_s": T0,
            "pool_lookup": "not_attempted",
        }])
        seen_before = open(os.path.join(self.data, "v2", "seen.json"), "rb").read()
        calls = []

        def get(url, headers=None):
            calls.append(url)
            return [_null_pair(mint, pool)]

        clock = {"t": T0}

        def now():
            clock["t"] += 5
            return clock["t"]

        out = self.go(get=get, now_fn=now)
        self.assertEqual(len(calls), 1)
        self.assertIn("/tokens/v1/solana/" + mint, calls[0])
        self.assertEqual(out["b2_eligible"], 1)
        self.assertEqual(out["b2_written"], 1)
        row = _v2_rows(self.data, "universe-snaps-")[0]
        self.assertEqual(row["first_seen_s"], earlier)
        self.assertGreater(row["lag_s"], 0)
        self.assertEqual(row["fetched_at_s"], row["t_s"])
        self.assertEqual(row["error"], "reserves_incomplete")
        self.assertEqual(row["fallback_src"], "dexscreener")
        self.assertEqual(row["fallback_price_native"], 0.25)
        self.assertEqual(row["fallback_price_usd"], 1.5)
        self.assertNotIn("k", row)
        self.assertNotIn("fallback_liq_usd", row)
        blob = json.dumps(row)
        self.assertNotIn("424242.5", blob)
        self.assertEqual(open(os.path.join(self.data, "v2", "seen.json"), "rb").read(), seen_before)
        state = json.load(open(os.path.join(self.data, "v2", collect_ext.STATE_NAME), encoding="utf-8"))
        self.assertIn(mint, state["b2_read"])
        calls.clear()
        self.go(get=get, now_fn=now)
        self.assertEqual(calls, [])

    def test_b2_skips_short_public_id_bad_tokens_and_pools(self):
        short = "2" * 32
        self.assertEqual(v2log.public_id(short), short)
        self.assertFalse(run.solana_address(short))
        good = address_n(40)
        held = address_n(41)
        pool = address_n(42)
        comma = "Mint" + ("A" * 20) + "," + ("B" * 10)
        long = "A" * 80
        evm = _evm()
        self.flag("b2")
        self.arm(SCAN_ID, T0, {held: _pool(T0, pool)}, [
            {"type": "candidate", "scan_id": SCAN_ID, "mint": short, "t_s": T0, "pool_lookup": "not_attempted"},
            {"type": "candidate", "scan_id": SCAN_ID, "mint": comma, "t_s": T0, "pool_lookup": "not_attempted"},
            {"type": "candidate", "scan_id": SCAN_ID, "mint": long, "t_s": T0, "pool_lookup": "not_attempted"},
            {"type": "candidate", "scan_id": SCAN_ID, "mint": evm, "t_s": T0, "pool_lookup": "not_attempted"},
            {"type": "candidate", "scan_id": SCAN_ID, "mint": held, "t_s": T0, "pool_lookup": "not_attempted"},
            {"type": "candidate", "scan_id": SCAN_ID, "mint": good, "t_s": T0, "pool_lookup": "ok"},
            {"type": "candidate", "scan_id": SCAN_ID, "mint": address_n(43), "t_s": T0, "pool_lookup": "not_attempted"},
        ])
        calls = []

        def get(url, headers=None):
            calls.append(url)
            return {"pairs": []}

        out = self.go(get=get)
        self.assertEqual(out["b2_eligible"], 1)
        self.assertEqual(len(calls), 1)
        self.assertIn(address_n(43), calls[0])
        self.assertNotIn(short, calls[0])
        self.assertNotIn(comma, calls[0])
        self.assertNotIn(evm, calls[0])
        blob = _new_text(self.data)
        self.assertNotIn(comma, blob)
        self.assertNotIn(long, blob)
        self.assertNotIn(evm, blob)
        self.assertNotIn(_mark(), blob.lower())
        self.assertIsNone(_HEX64.search(blob))

    def test_b2_cap_is_two_calls_and_a_429_stops_the_pass(self):
        mints = [address_n(100 + n) for n in range(90)]
        self.flag("b2")
        self.arm(SCAN_ID, T0, {}, [
            {"type": "candidate", "scan_id": SCAN_ID, "mint": mint, "t_s": T0, "pool_lookup": "not_attempted"}
            for mint in mints
        ])
        calls = []

        def get(url, headers=None):
            calls.append(url)
            ids = url.split("/tokens/v1/solana/")[-1].split(",")
            return [_pair(mint, address_n(90)) for mint in ids]

        out = self.go(get=get)
        self.assertEqual(len(calls), 2)
        self.assertEqual(out["b2_read"], 60)
        self.assertEqual(out["b2_written"], 60)
        self.assertLessEqual(len(calls), collect_ext.B2_CALL_CAP)
        calls.clear()
        fresh = tempfile.mkdtemp()
        self.addCleanup(lambda: subprocess.call(["rm", "-rf", fresh]))
        self.data = fresh
        self.arm(SCAN_ID, T0, {}, [
            {"type": "candidate", "scan_id": SCAN_ID, "mint": mint, "t_s": T0, "pool_lookup": "not_attempted"}
            for mint in mints[:40]
        ])

        def limited(url, headers=None):
            calls.append(url)
            raise urllib.error.HTTPError(url, 429, "too many", {}, io.BytesIO(b""))

        out = self.go(get=limited)
        self.assertEqual(len(calls), 1)
        self.assertEqual(out["b2_written"], 0)
        state_path = os.path.join(self.data, "v2", collect_ext.STATE_NAME)
        if os.path.exists(state_path):
            state = json.load(open(state_path, encoding="utf-8"))
            self.assertEqual(state.get("b2_read"), {})

    def test_b2_empty_list_is_not_a_read(self):
        mint = address_n(44)
        self.flag("b2")
        self.arm(SCAN_ID, T0, {}, [{
            "type": "candidate", "scan_id": SCAN_ID, "mint": mint, "t_s": T0, "pool_lookup": "not_attempted",
        }])
        self.go(get=lambda url, headers=None: [])
        self.assertEqual(_v2_rows(self.data, "universe-snaps-"), [])
        calls = []
        self.go(get=lambda url, headers=None: calls.append(url) or {"pairs": []})
        self.assertEqual(len(calls), 1)

    def test_b3_orders_by_rank_and_caps_at_eight(self):
        mints = [address_n(200 + n) for n in range(20)]
        pools = {mint: _pool(T0 - 3 * 3600, address_n(300 + n)) for n, mint in enumerate(mints)}
        self.flag("b3")
        self.arm(SCAN_ID, T0, pools, [])
        calls = []

        def get(url, headers=None):
            calls.append(url)
            ids = url.split("/tokens/v1/solana/")[-1].split(",")
            return [_pair(mint, pools[mint]["pool"]) for mint in ids]

        out = self.go(get=get)
        self.assertEqual(len(calls), 1)
        self.assertEqual(out["b3_read"], 20)
        self.assertEqual(out["cap_left"], 0)
        got = [row["mint"] for row in _v2_rows(self.data, "long-follow-")]
        self.assertEqual(got, sorted(mints, key=v2log.mint_rank))
        blob = _new_text(self.data)
        for mint in mints:
            self.assertNotIn(hashlib.sha256(mint.encode("utf-8")).hexdigest(), blob)
        many = [address_n(400 + n) for n in range(300)]
        self.data = tempfile.mkdtemp()
        self.addCleanup(lambda: subprocess.call(["rm", "-rf", self.data]))
        pools = {mint: _pool(T0 - 5 * 3600, address_n(700)) for mint in many}
        self.arm(SCAN_ID, T0, pools, [])
        calls.clear()
        out = self.go(get=get)
        self.assertEqual(len(calls), 8)
        self.assertEqual(out["b3_read"], 240)
        self.assertEqual(out["cap_left"], 60)
        self.assertLessEqual(len(calls), collect_ext.SCAN_CALL_CAP)

    def test_scan_and_day_caps(self):
        b2 = [address_n(500 + n) for n in range(40)]
        b3 = [address_n(600 + n) for n in range(300)]
        pools = {mint: _pool(T0 - 4 * 3600, address_n(701)) for mint in b3}
        self.flag("b2,b3")
        self.arm(SCAN_ID, T0, pools, [
            {"type": "candidate", "scan_id": SCAN_ID, "mint": mint, "t_s": T0, "pool_lookup": "not_attempted"}
            for mint in b2
        ])
        calls = []

        def get(url, headers=None):
            calls.append(url)
            ids = url.split("/tokens/v1/solana/")[-1].split(",")
            return [_pair(mint, address_n(702)) for mint in ids if mint in pools or True]

        out = self.go(get=get)
        self.assertEqual(len(calls), 10)
        self.assertEqual(out["b2_read"], 40)
        self.assertEqual(out["b3_read"], 240)
        self.assertLessEqual(out["b2_read"] / 30, 2)
        day = time.strftime("%Y%m%d", time.gmtime(T0))
        state = json.load(open(os.path.join(self.data, "v2", collect_ext.STATE_NAME), encoding="utf-8"))
        self.assertEqual(state["day"], day)
        self.assertEqual(state["day_calls"], 10)
        state["day_calls"] = 479
        with open(os.path.join(self.data, "v2", collect_ext.STATE_NAME), "w", encoding="utf-8") as fh:
            json.dump(state, fh)
        # Drop b2 marks so two calls would be wanted, and move the pools out of window
        # by using fresh mints that are not yet marked.
        fresh = [address_n(900 + n) for n in range(31)]
        self.arm(SCAN_ID, T0, {}, [
            {"type": "candidate", "scan_id": SCAN_ID, "mint": mint, "t_s": T0, "pool_lookup": "not_attempted"}
            for mint in fresh
        ])
        # arm() rewrote seen and manifest but not ext state. day_calls stays 479.
        calls.clear()
        self.flag("b2")
        out = self.go(get=get)
        self.assertEqual(len(calls), 1)
        self.assertEqual(out["b2_written"], 30)

    def test_same_scan_dedup_and_age_window(self):
        young = address_n(50)
        old = address_n(51)
        live = address_n(52)
        looked = address_n(53)
        pool = address_n(54)
        pools = {
            young: _pool(T0 - 30 * 60, pool),
            old: _pool(T0 - 25 * 3600, pool),
            live: _pool(T0 - 3 * 3600, pool),
            looked: _pool(T0 - 3 * 3600, pool),
        }
        self.flag("b3")
        self.arm(
            SCAN_ID, T0, pools,
            [{"type": "candidate", "scan_id": SCAN_ID, "mint": looked, "t_s": T0, "pool_lookup": "ok"}],
            [{"scan_id": SCAN_ID, "mint": looked, "t_s": T0, "sol": 1, "token": 1}],
        )
        calls = []

        def get(url, headers=None):
            calls.append(url)
            return [_pair(live, pool)]

        out = self.go(get=get)
        self.assertEqual(out["b3_eligible"], 1)
        self.assertEqual(len(calls), 1)
        self.assertIn(live, calls[0])
        self.assertNotIn(looked, calls[0])

    def test_pool_changed_resets_and_three_absences_stop(self):
        mint = address_n(60)
        first = address_n(61)
        second = address_n(62)
        self.flag("b3,b4")
        self.arm(SCAN_ID, T0, {mint: _pool(T0 - 3 * 3600, first)}, [])
        clock = {"t": T0}

        def now():
            clock["t"] += 10
            return clock["t"]

        def absent(url, headers=None):
            return {"pairs": []}

        self.go(get=absent, now_fn=now)
        self.go(get=absent, now_fn=now)
        state = json.load(open(os.path.join(self.data, "v2", collect_ext.STATE_NAME), encoding="utf-8"))
        self.assertEqual(len(state["b3"][mint]["absent_at"]), 2)
        self.assertFalse(state["b3"][mint]["gone"])
        calls = []
        self.go(get=lambda url, headers=None: calls.append(1) or [_pair(mint, second)], now_fn=now)
        row = _v2_rows(self.data, "long-follow-")[-1]
        self.assertTrue(row["pool_changed"])
        self.assertNotEqual(row["error"], "pool_gone")
        state = json.load(open(os.path.join(self.data, "v2", collect_ext.STATE_NAME), encoding="utf-8"))
        self.assertNotIn(mint, state.get("b3", {}))
        self.go(get=absent, now_fn=now)
        self.go(get=absent, now_fn=now)
        self.go(get=absent, now_fn=now)
        gone = [row for row in _v2_rows(self.data, "long-follow-") if row.get("error") == "pool_gone"]
        self.assertEqual(len(gone), 1)
        self.assertEqual(len(gone[0]["absent_at"]), 3)
        self.assertEqual(gone[0]["absent_at"], sorted(gone[0]["absent_at"]))
        calls.clear()
        self.go(get=lambda url, headers=None: calls.append(url) or {"pairs": []}, now_fn=now)
        self.assertEqual(calls, [])

    def test_shape_and_transport_failures_are_not_absences(self):
        mint = address_n(70)
        pool = address_n(71)
        cases = [
            ("dict", {"error": "nope"}),
            ("empty", []),
            ("html", "<html>nope</html>"),
            ("none", None),
        ]

        def raise_json(url, headers=None):
            raise json.JSONDecodeError("bad", "doc", 0)

        def raise_timeout(url, headers=None):
            raise TimeoutError("timed out")

        def raise_http(url, headers=None):
            raise urllib.error.HTTPError(url, 500, "nope", {}, io.BytesIO(b""))

        producers = [(name, (lambda body: (lambda url, headers=None: body))(body)) for name, body in cases]
        producers.append(("json", raise_json))
        producers.append(("timeout", raise_timeout))
        producers.append(("http", raise_http))
        for name, get in producers:
            self.data = tempfile.mkdtemp()
            self.addCleanup(lambda path=self.data: subprocess.call(["rm", "-rf", path]))
            self.flag("b3")
            self.arm(SCAN_ID, T0, {mint: _pool(T0 - 3 * 3600, pool)}, [])
            out = self.go(get=get)
            state_path = os.path.join(self.data, "v2", collect_ext.STATE_NAME)
            if os.path.exists(state_path):
                state = json.load(open(state_path, encoding="utf-8"))
                self.assertNotIn(mint, state.get("b3", {}), name)
            self.assertEqual(out["b3_call_fail"], 1, name)
            self.assertFalse(any(row.get("error") == "pool_gone" for row in _v2_rows(self.data, "long-follow-")), name)
            blob = _new_text(self.data)
            self.assertNotIn("timed out", blob)
            self.assertNotIn("Traceback", blob)
            if name in ("dict", "empty", "html", "none"):
                self.assertGreaterEqual(out["b3_shape_fail"] + out["b3_call_fail"], 1)

    def test_b3_429_stops_and_does_not_count_as_absence(self):
        mints = [address_n(80 + n) for n in range(40)]
        pools = {mint: _pool(T0 - 3 * 3600, address_n(79)) for mint in mints}
        self.flag("b3")
        self.arm(SCAN_ID, T0, pools, [])
        calls = []

        def get(url, headers=None):
            calls.append(url)
            raise urllib.error.HTTPError(url, 429, "too many", {}, io.BytesIO(b""))

        out = self.go(get=get)
        self.assertEqual(len(calls), 1)
        self.assertEqual(out["b3_call_fail"], 1)
        self.assertEqual(out["b3_written"], 0)
        self.assertGreater(out["cap_left"], 0)
        state_path = os.path.join(self.data, "v2", collect_ext.STATE_NAME)
        if os.path.exists(state_path):
            state = json.load(open(state_path, encoding="utf-8"))
            self.assertEqual(state.get("b3"), {})

    def test_fallback_is_not_a_reserve_and_not_obs(self):
        mint = address_n(85)
        pool = address_n(86)
        obs = [{
            "t_s": T0 - 3 * 3600, "sol": 10, "token": 100, "k": 1000,
            "txns_h1": {"buys": 1, "sells": 1}, "error": None, "pool": pool,
        }]
        before = v2log.death_label(obs, now=T0)
        with_fallback = dict(obs[0], fallback_price_native=0.2, fallback_price_usd=1.0, fallback_src="dexscreener")
        self.assertEqual(v2log.death_label([with_fallback], now=T0), before)
        self.flag("b3,b4")
        self.arm(SCAN_ID, T0, {mint: _pool(T0 - 3 * 3600, pool, obs)}, [])
        seen_path = os.path.join(self.data, "v2", "seen.json")
        raw = open(seen_path, "rb").read()
        self.go(get=lambda url, headers=None: [_null_pair(mint, pool)])
        self.assertEqual(open(seen_path, "rb").read(), raw)
        row = _v2_rows(self.data, "long-follow-")[0]
        self.assertEqual(row["fallback_price_native"], 0.25)
        self.assertIsNone(row["sol"])
        self.assertNotIn("k", row)
        loaded = json.load(open(seen_path, encoding="utf-8"))
        self.assertEqual(loaded["pools"][mint]["obs"], obs)
        self.assertEqual(v2log.death_label(loaded["pools"][mint]["obs"], now=T0), before)
        ext = _v2_rows(self.data, "ext-run-")[0]
        self.assertEqual(ext["b4_fallback_present"], 1)
        self.assertEqual(ext["b4_fallback_absent"], 0)
        self.flag("b3")
        self.data = tempfile.mkdtemp()
        self.addCleanup(lambda: subprocess.call(["rm", "-rf", self.data]))
        self.arm(SCAN_ID, T0, {mint: _pool(T0 - 3 * 3600, pool, obs)}, [])
        self.go(get=lambda url, headers=None: [_null_pair(mint, pool)])
        row = _v2_rows(self.data, "long-follow-")[0]
        self.assertNotIn("fallback_price_native", row)
        self.assertEqual(_v2_rows(self.data, "ext-run-")[0]["b4_fallback_present"], 0)

    def test_batches_use_their_own_fetch_time(self):
        mints = [address_n(1000 + n) for n in range(31)]
        pools = {mint: _pool(T0 - 6 * 3600, address_n(1100)) for mint in mints}
        self.flag("b3")
        self.arm(SCAN_ID, T0, pools, [])
        clock = {"t": T0}

        def now():
            clock["t"] += 7
            return clock["t"]

        self.go(get=lambda url, headers=None: [_pair(mint, pools[mint]["pool"]) for mint in url.split("/")[-1].split(",")], now_fn=now)
        stamps = sorted({row["fetched_at_s"] for row in _v2_rows(self.data, "long-follow-")})
        self.assertEqual(len(stamps), 2)
        self.assertNotEqual(stamps[0], _v2_rows(self.data, "ext-run-")[0]["t_s"])

    def test_allowlisted_rows_pass_privacy_checks(self):
        mint = address_n(87)
        pool = address_n(88)
        row = {
            "v": 1, "type": "b3", "scan_id": SCAN_ID, "mint": mint, "pool": pool,
            "fetched_at_s": T0, "t_s": T0, "t": "2027-01-15T08:00:00Z",
            "sol": 1.5, "token": 2.5, "txns_h1": {"buys": 1, "sells": 1}, "error": None,
            "fallback_price_native": 0.1, "fallback_price_usd": 0.2,
            "fallback_dex_id": "pumpswap", "fallback_src": "dexscreener",
            "first_seen_s": T0 - 10, "lag_s": 10, "pool_changed": False, "absent_at": [T0 - 2, T0 - 1, T0],
        }
        v2log._line(row)
        banned = dict(row, wallet="nope")
        with self.assertRaises(ValueError):
            v2log._line(banned)
        private = dict(row, mint="stake1" + ("u" * 40))
        with self.assertRaises(ValueError):
            v2log._line(private)

    def test_names_do_not_use_v2_prefixes(self):
        for stem in (collect_ext.UNIVERSE, collect_ext.LONG_FOLLOW, collect_ext.EXT_RUN, collect_ext.STATE_NAME):
            for bad in ("manifest-", "pool-snaps-", "death-"):
                self.assertFalse(stem.startswith(bad), stem)


class Safety(_Env):
    def test_no_v2_header_when_newest_is_a_previous_scan(self):
        mint = address_n(90)
        self.flag("b2,b3,b4")
        self.arm("previous", T0 - 1800, {mint: _pool(T0 - 4 * 3600, address_n(91))}, [{
            "type": "candidate", "scan_id": "previous", "mint": mint, "t_s": T0 - 1800,
            "pool_lookup": "not_attempted",
        }])
        calls = []
        out = self.go(scan_id=SCAN_ID, get=lambda url, headers=None: calls.append(url) or {"pairs": []})
        self.assertEqual(calls, [])
        self.assertEqual(out["b2_read"], 0)
        self.assertEqual(out["b3_read"], 0)
        row = _v2_rows(self.data, "ext-run-")[0]
        self.assertTrue(row["no_v2_header"])
        self.assertEqual(_v2_rows(self.data, "universe-snaps-"), [])
        self.assertEqual(_v2_rows(self.data, "long-follow-"), [])

    def test_v2_log_off_is_a_second_kill(self):
        mint = address_n(92)
        self.flag("b2,b3,b4")
        self.arm(SCAN_ID, T0, {}, [{
            "type": "candidate", "scan_id": SCAN_ID, "mint": mint, "t_s": T0, "pool_lookup": "not_attempted",
        }])
        os.environ["SOLANA_DESK_V2_LOG"] = "0"
        calls = []
        out = self.go(get=lambda url, headers=None: calls.append(url) or [_pair(mint, address_n(93))])
        self.assertEqual(calls, [])
        self.assertEqual(out["b2_written"], 0)
        self.assertNotIn("no_v2_header", _v2_rows(self.data, "ext-run-")[0])

    def test_corrupt_seen_and_corrupt_state_skip(self):
        mint = address_n(94)
        self.flag("b3,b4")
        self.arm(SCAN_ID, T0, {mint: _pool(T0 - 3 * 3600, address_n(95))}, [])
        with open(os.path.join(self.data, "v2", "seen.json"), "w", encoding="utf-8") as fh:
            fh.write("{")
        calls = []
        out = self.go(get=lambda url, headers=None: calls.append(url) or {"pairs": []})
        self.assertEqual(calls, [])
        self.assertEqual(out["b3_written"], 0)
        self.data = tempfile.mkdtemp()
        self.addCleanup(lambda: subprocess.call(["rm", "-rf", self.data]))
        self.arm(SCAN_ID, T0, {mint: _pool(T0 - 3 * 3600, address_n(95))}, [])
        path = os.path.join(self.data, "v2", collect_ext.STATE_NAME)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("not-json")
        out = self.go(get=lambda url, headers=None: calls.append(url) or {"pairs": []})
        self.assertEqual(calls, [])
        self.assertEqual(out["b3_read"], 0)
        self.assertEqual(_v2_rows(self.data, "ext-run-")[0]["state_skip"], 1)
        self.assertEqual(open(path, encoding="utf-8").read(), "not-json")

    def test_stray_tmp_is_ignored_and_replaced(self):
        mint = address_n(96)
        self.flag("b2")
        self.arm(SCAN_ID, T0, {}, [{
            "type": "candidate", "scan_id": SCAN_ID, "mint": mint, "t_s": T0, "pool_lookup": "not_attempted",
        }])
        folder = os.path.join(self.data, "v2")
        tmp = os.path.join(folder, collect_ext.STATE_NAME + ".tmp")
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write("TMP-MARKER")
        self.go(get=lambda url, headers=None: {"pairs": []})
        self.assertFalse(os.path.exists(tmp))
        text = open(os.path.join(folder, collect_ext.STATE_NAME), encoding="utf-8").read()
        self.assertNotIn("TMP-MARKER", text)
        self.assertIn(mint, json.loads(text)["b2_read"])

    def test_size_stop_at_the_limit_and_permission_error(self):
        mint = address_n(97)
        self.flag("b2,b3,b4")
        self.arm(SCAN_ID, T0, {}, [{
            "type": "candidate", "scan_id": SCAN_ID, "mint": mint, "t_s": T0, "pool_lookup": "not_attempted",
        }])
        total, stopped = collect_ext._measure(self.data)
        self.assertIsNone(stopped)
        self.assertGreater(total, 0)
        calls = []
        with patch.object(collect_ext, "EXT_V2_STOP_BYTES", total):
            out = self.go(get=lambda url, headers=None: calls.append(url) or [_pair(mint, address_n(98))])
        self.assertEqual(calls, [])
        row = _v2_rows(self.data, "ext-run-")[0]
        self.assertEqual(row["stopped"], "size")
        self.assertEqual(row["b2_written"], 0)
        self.assertEqual(row["b3_written"], 0)
        self.assertEqual(row["v2_bytes"], total)
        self.assertEqual(_v2_rows(self.data, "universe-snaps-"), [])
        calls.clear()
        again, _stopped = collect_ext._measure(self.data)
        with patch.object(collect_ext, "EXT_V2_STOP_BYTES", again + 1):
            out = self.go(get=lambda url, headers=None: calls.append(url) or [_pair(mint, address_n(98))])
        self.assertEqual(len(calls), 1)
        self.assertEqual(out["b2_written"], 1)
        self.assertIsNone(_v2_rows(self.data, "ext-run-")[-1]["stopped"])

        self.data = tempfile.mkdtemp()
        self.addCleanup(lambda: subprocess.call(["rm", "-rf", self.data]))
        self.arm(SCAN_ID, T0, {}, [{
            "type": "candidate", "scan_id": SCAN_ID, "mint": mint, "t_s": T0, "pool_lookup": "not_attempted",
        }])
        blocked = os.path.join(self.data, "v2", "blocked")
        os.makedirs(blocked)
        with open(os.path.join(blocked, "note.txt"), "w", encoding="utf-8") as fh:
            fh.write("x")
        real = os.scandir

        def scandir(path):
            if os.path.basename(os.path.abspath(path)) == "blocked":
                raise PermissionError(13, "injected", path)
            return real(path)

        calls.clear()
        with patch("os.scandir", scandir):
            out = self.go(get=lambda url, headers=None: calls.append(url) or [_pair(mint, address_n(98))])
        self.assertEqual(calls, [])
        row = _v2_rows(self.data, "ext-run-")[0]
        self.assertEqual(row["stopped"], "size_unknown")
        self.assertIsNone(row["v2_bytes"])
        self.assertEqual(row["b2_written"], 0)
        self.assertEqual(row["b2_read"], 0)
        self.assertEqual(_v2_rows(self.data, "universe-snaps-"), [])

    def test_symlink_is_not_counted(self):
        mint = address_n(99)
        self.flag("b2")
        self.arm(SCAN_ID, T0, {}, [{
            "type": "candidate", "scan_id": SCAN_ID, "mint": mint, "t_s": T0, "pool_lookup": "not_attempted",
        }])
        folder = os.path.join(self.data, "v2")
        target = os.path.join(folder, "regular.bin")
        with open(target, "wb") as fh:
            fh.write(b"x" * 50)
        before, stopped = collect_ext._measure(self.data)
        self.assertIsNone(stopped)
        os.symlink(target, os.path.join(folder, "link.bin"))
        total, stopped = collect_ext._measure(self.data)
        self.assertIsNone(stopped)
        self.assertEqual(total, before)
        calls = []
        with patch.object(collect_ext, "EXT_V2_STOP_BYTES", total + 1):
            out = self.go(get=lambda url, headers=None: calls.append(url) or [_pair(mint, address_n(98))])
        self.assertEqual(out["b2_written"], 1)
        self.assertEqual(len(calls), 1)


class ByteIdentical(_Env):
    def test_sixty_scans_match_and_extras_follow_v2(self):
        import sys
        pages = [{"chainId": "solana", "tokenAddress": address_n(n)} for n in range(1, 14)]
        tail = address_n(13)

        def route(url):
            if url.endswith("/token-profiles/latest/v1"):
                return pages
            if url.endswith("/token-boosts/latest/v1"):
                return []
            if "/tokens/v1/solana/" in url:
                ids = url.split("/tokens/v1/solana/")[-1].split(",")
                return [_pair(mint, address_n(80)) for mint in ids]
            if "/latest/dex/tokens/" in url:
                mint = url.rstrip("/").split("/")[-1]
                return {"pairs": [_pair(mint, address_n(80))]}
            if "rugcheck" in url:
                return {"mintAuthority": None, "freezeAuthority": None, "topHolders": [], "score_normalised": 1}
            if "jup.ag" in url:
                return {"outAmount": "1", "priceImpactPct": "0.01", "routePlan": [1]}
            raise AssertionError(url)

        def run_side(flag):
            folder = tempfile.mkdtemp()
            self.addCleanup(lambda path=folder: subprocess.call(["rm", "-rf", path]))
            logs = []
            for index in range(60):
                moment = {"t": T0 + index * 1800, "i": 0}
                batch = []

                def time_fn(_moment=moment):
                    return _moment["t"]

                def mono(_moment=moment):
                    _moment["i"] += 1
                    return _moment["i"] * 0.01

                def urlopen(req, timeout=15, _batch=batch):
                    url = req.full_url
                    _batch.append((url, timeout))
                    payload = json.dumps(route(url)).encode()

                    class Resp:
                        def read(self):
                            return payload

                        def __enter__(self):
                            return self

                        def __exit__(self, *args):
                            return False

                    return Resp()

                self.flag(flag)
                with patch("time.time", time_fn), patch("time.sleep", lambda _s: None), \
                        patch("time.monotonic", mono), patch("urllib.request.urlopen", urlopen):
                    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                        code = run.main(["--mode", "scan", "--data-dir", folder])
                self.assertEqual(code, 0)
                logs.append(batch)
            return folder, logs

        sys.modules.pop("desk.collect_ext", None)
        off_dir, off_logs = run_side(None)
        self.assertNotIn("desk.collect_ext", sys.modules)
        on_dir, on_logs = run_side("b2,b3,b4")
        off_tree = _tree(off_dir)
        on_tree = _tree(on_dir)
        for rel, data in off_tree.items():
            self.assertEqual(on_tree.get(rel), data, rel)
        extras = set(on_tree) - set(off_tree)
        bases = {os.path.basename(rel) for rel in extras}
        self.assertTrue(any(name.startswith("ext-run-") for name in bases))
        self.assertTrue(any(name.startswith("universe-snaps-") for name in bases))
        self.assertIn(collect_ext.STATE_NAME, bases)
        self.assertFalse(any(name.startswith("long-follow-") for name in bases))
        for name in bases:
            self.assertTrue(
                name.startswith("universe-snaps-")
                or name.startswith("long-follow-")
                or name.startswith("ext-run-")
                or name == collect_ext.STATE_NAME
            )
            for bad in ("manifest-", "pool-snaps-", "death-"):
                self.assertFalse(name.startswith(bad))
        self.assertEqual(len(on_logs[0]), len(off_logs[0]) + 1)
        self.assertEqual(on_logs[0][:len(off_logs[0])], off_logs[0])
        extra_url, extra_timeout = on_logs[0][-1]
        self.assertIn("/tokens/v1/solana/", extra_url)
        self.assertIn(tail, extra_url)
        self.assertEqual(extra_timeout, 5)
        for index in range(1, 60):
            self.assertEqual(on_logs[index], off_logs[index], index)
        blob = _new_text(on_dir)
        self.assertNotIn(_mark(), blob.lower())
        self.assertIsNone(_HEX64.search(blob))
        guard = _guard(on_dir)
        self.assertEqual(guard.returncode, 0, guard.stderr)


def _guard(root):
    files = []
    for dirpath, _, names in os.walk(root):
        for name in names:
            files.append(os.path.relpath(os.path.join(dirpath, name), root))
    script = str(REPO / "scripts" / "privacy-guard.sh")
    env = os.environ.copy()
    env.pop("SIGHTLINE_PRIVATE_TOKEN", None)
    env.pop("PRIVACY_GUARD_PATTERNS", None)
    env["PRIVACY_IDENTITY_HASHES"] = hashlib.sha256(b"spd-144-guard-fixture").hexdigest()
    return subprocess.run(
        ["bash", script, "--root", root, *files],
        env=env, capture_output=True, text=True,
    )


def _ensure_origin_main():
    """CI checks out the pull request commit only, so origin/main may be absent."""
    probe = subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", "refs/remotes/origin/main"],
        cwd=str(REPO), capture_output=True,
    )
    if probe.returncode == 0:
        return
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    fetched = subprocess.run(
        ["git", "fetch", "--depth=1", "origin", "main:refs/remotes/origin/main"],
        cwd=str(REPO), capture_output=True, text=True, env=env,
    )
    if fetched.returncode != 0:
        raise AssertionError("could not fetch origin/main\n" + fetched.stderr)


class Workflow(_Env):
    def test_workflow_diff_is_one_insertion(self):
        path = REPO / ".github" / "workflows" / "solana-desk-scan.yml"
        text = path.read_text(encoding="utf-8")
        needle = "SOLANA_DESK_COLLECT_EXT: ${{ vars.SOLANA_DESK_COLLECT_EXT || '0' }}"
        self.assertEqual(text.count(needle), 1)
        start = text.index("- name: Run scanner")
        end = text.index("- name:", start + len("- name: Run scanner"))
        self.assertIn(needle, text[start:end])
        _ensure_origin_main()
        diff = subprocess.check_output(
            ["git", "diff", "origin/main", "--", ".github/workflows/solana-desk-scan.yml"],
            cwd=str(REPO), text=True,
        )
        added = [line[1:] for line in diff.splitlines() if line.startswith("+") and not line.startswith("+++")]
        removed = [line[1:] for line in diff.splitlines() if line.startswith("-") and not line.startswith("---")]
        # After the collect-ext line is on main the diff is empty. A later
        # privacy retry change may edit only the desk-data commit step.
        if diff.strip():
            scanner = text.split("- name: Run scanner", 1)[1].split("- name:", 1)[0]
            self.assertIn(needle, scanner)
            changed = added + removed
            self.assertTrue(changed)
            for line in changed:
                self.assertTrue(
                    any(mark in line for mark in (
                        "privacy-guard", "push-guarded", "HEAD:desk-data",
                        "git push", "git pull --rebase", "push conflict",
                        "v2 push", "v2 log push", "pushed=0", "for i in",
                        "sleep $((i * 5))", "git rebase --abort",
                        "[ \"$pushed\" = 1 ]", "exit 0", "exit 1",
                        "--root", "--guard", "--refspec", "then", "fi", "done",
                    )),
                    line,
                )
        else:
            self.assertEqual(added, [])
            self.assertEqual(removed, [])
        frozen = subprocess.check_output(
            ["git", "diff", "origin/main", "--",
             "solana-desk/desk/config.py", "solana-desk/desk/v2log.py"],
            cwd=str(REPO),
        )
        self.assertEqual(frozen, b"")
        fills_diff = subprocess.check_output(
            ["git", "diff", "origin/main", "--", "solana-desk/desk/fills.py"],
            cwd=str(REPO), text=True,
        )
        # Ticket, exits, selection, and fill pricing stay frozen. An owner-approved
        # paper cash refill may extend the one-time refill chain in fills.py.
        decision_marks = (
            "def enter(", "def manage(", "def step(", "def would_halt(",
            "select_fills", "exits.check", "TICKET_SOL", "START_BALANCE_SOL",
            "entry_cost", "haircut_frac",
        )
        refill_marks = (
            "refill", "REFILL", "Nov 4", "Nov 25", "Jan 2", "one ticket",
            "rebased peak", "stored id", "later id", "top-up", "cash-10",
            "if event:", "return event",
        )
        for line in fills_diff.splitlines():
            if not (line.startswith("+") or line.startswith("-")) or line.startswith(("+++", "---")):
                continue
            body = line[1:]
            for mark in decision_marks:
                self.assertNotIn(mark, body)
            self.assertTrue(any(mark in body for mark in refill_marks), body)
        hook = subprocess.check_output(
            ["git", "diff", "origin/main", "--", "solana-desk/desk/run.py"],
            cwd=str(REPO), text=True,
        )
        # Logging-only task columns may be added. Skip and fill calls stay as they are.
        changed = [
            line[1:] for line in hook.splitlines()
            if (line.startswith("+") or line.startswith("-")) and not line.startswith(("+++", "---"))
        ]
        for line in changed:
            self.assertNotIn("skips.classify", line)
            self.assertNotIn("fills.step", line)
            self.assertNotIn("execution_check", line)


if __name__ == "__main__":
    unittest.main()
