"""Offline tests for the backup on-chain rug check.

Every RPC read goes through a fake transport. No test opens a socket.
"""

import base64
import json
import os
import unittest
from dataclasses import asdict

from rug_fallback import ENABLED, check_mints, parse_mint_account, score_view
from rug_fallback.layout import (
    ACCOUNT_TYPE_MINT,
    ACCOUNT_TYPE_OFFSET,
    EXT_DEFAULT_ACCOUNT_STATE,
    EXT_PERMANENT_DELEGATE,
    EXT_TRANSFER_FEE,
    EXT_TRANSFER_HOOK,
    MINT_LEN,
    TOKEN_2022_PROGRAM,
    TOKEN_PROGRAM,
    TLV_OFFSET,
)
from rug_fallback.rpc import HttpResult, RpcClient, RpcFault
from rug_fallback.score import HIGH_FEE_BPS

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))

# Distinctive dummy key used only to prove results omit authority bytes.
DUMMY_KEY = bytes([0xAB]) * 32
ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def b58encode(raw: bytes) -> str:
    n = int.from_bytes(raw, "big")
    out = ""
    while n:
        n, rem = divmod(n, 58)
        out = ALPHABET[rem] + out
    pad = 0
    for byte in raw:
        if byte == 0:
            pad += 1
        else:
            break
    return "1" * pad + (out or "1")


DUMMY_KEY_B58 = b58encode(DUMMY_KEY)


def mint_id(n: int) -> str:
    return ("Mint" + str(n)).ljust(44, "1")


class Clock:
    def __init__(self):
        self.t = 0.0
        self.sleeps = []

    def __call__(self):
        return self.t

    def sleep(self, seconds):
        self.sleeps.append(float(seconds))
        self.t += float(seconds)


def mint_bytes(*, mint_set=False, freeze_set=False, initialized=True, key=DUMMY_KEY):
    raw = bytearray(MINT_LEN)
    if mint_set:
        raw[0:4] = (1).to_bytes(4, "little")
        raw[4:36] = key
    raw[36:44] = (1_000_000).to_bytes(8, "little")
    raw[44] = 6
    raw[45] = 1 if initialized else 0
    if freeze_set:
        raw[46:50] = (1).to_bytes(4, "little")
        raw[50:82] = key
    return bytes(raw)


def tlv(ext_type: int, payload: bytes) -> bytes:
    return ext_type.to_bytes(2, "little") + len(payload).to_bytes(2, "little") + payload


def token2022_bytes(extensions, **mint_kw):
    base = bytearray(mint_bytes(**mint_kw))
    body = bytearray(TLV_OFFSET)
    body[0:MINT_LEN] = base
    body[ACCOUNT_TYPE_OFFSET] = ACCOUNT_TYPE_MINT
    for ext_type, payload in extensions:
        body.extend(tlv(ext_type, payload))
    return bytes(body)


def fee_payload(*, bps=0, authority=False, older_bps=None):
    raw = bytearray(108)
    if authority:
        raw[0:32] = DUMMY_KEY
    older = bps if older_bps is None else older_bps
    raw[72 + 16:72 + 18] = int(older).to_bytes(2, "little")
    raw[90 + 16:90 + 18] = int(bps).to_bytes(2, "little")
    return bytes(raw)


def hook_payload(*, program=False, authority=False):
    raw = bytearray(64)
    if authority:
        raw[0:32] = DUMMY_KEY
    if program:
        raw[32:64] = DUMMY_KEY
    return bytes(raw)


def account_result(data: bytes, owner: str):
    return {
        "context": {"slot": 1},
        "value": {
            "data": [base64.b64encode(data).decode("ascii"), "base64"],
            "executable": False,
            "lamports": 1,
            "owner": owner,
            "rentEpoch": 0,
        },
    }


def rpc_ok(result) -> HttpResult:
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "result": result}).encode()
    return HttpResult(200, {}, body)


class FakeTransport:
    """Scripted transport. Records payload and the timeout of every call."""

    def __init__(self, responses, clock=None, stall=False):
        self.responses = list(responses)
        self.clock = clock
        self.stall = stall
        self.calls = []

    def __call__(self, payload, timeout):
        self.calls.append((payload, float(timeout)))
        if self.stall:
            if self.clock is not None:
                self.clock.sleep(float(timeout))
            raise TimeoutError()
        if not self.responses:
            raise AssertionError("fake transport has no response left")
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        if callable(item):
            return item(payload, timeout)
        return item


def run_check(mints, responses, clock=None, **kwargs):
    clock = clock or Clock()
    transport = FakeTransport(responses, clock=clock)
    kwargs.setdefault("enabled", True)
    kwargs.setdefault("min_interval_s", 0.0)
    kwargs.setdefault("max_retries", 0)
    kwargs.setdefault("budget_s", 20.0)
    kwargs.setdefault("per_call_cap_s", 5.0)
    report = check_mints(
        mints,
        transport=transport,
        clock=clock,
        sleep=clock.sleep,
        **kwargs,
    )
    return report, transport, clock


def clean_response(owner=TOKEN_PROGRAM):
    return rpc_ok(account_result(mint_bytes(), owner))


class FeatureFlagTests(unittest.TestCase):
    def test_flag_defaults_off(self):
        self.assertIs(ENABLED, False)

    def test_disabled_call_makes_no_rpc(self):
        transport = FakeTransport([clean_response()])
        report = check_mints([mint_id(1)], transport=transport)
        self.assertFalse(report.enabled)
        self.assertEqual(report.status, "disabled")
        self.assertEqual(report.results, ())
        self.assertEqual(report.attempted, 0)
        self.assertEqual(transport.calls, [])

    def test_enabled_without_transport_makes_no_call(self):
        report = check_mints([mint_id(1)], enabled=True)
        self.assertTrue(report.enabled)
        self.assertEqual(report.status, "no_transport")
        self.assertEqual(report.attempted, 0)

    def test_scanner_does_not_import_fallback(self):
        desk = os.path.join(ROOT, "desk")
        hits = []
        for dirpath, _dirs, files in os.walk(desk):
            for name in files:
                if not name.endswith(".py"):
                    continue
                path = os.path.join(dirpath, name)
                with open(path, encoding="utf-8") as fh:
                    text = fh.read()
                if "rug_fallback" in text:
                    hits.append(path)
        self.assertEqual(hits, [])


class CleanMintTests(unittest.TestCase):
    def test_legacy_clean_mint_passes(self):
        report, transport, _clock = run_check([mint_id(1)], [clean_response()])
        row = report.results[0]
        self.assertEqual(row.status, "ok")
        self.assertEqual(row.verdict, "pass")
        self.assertEqual(row.score.r1.score, 0)
        self.assertEqual(row.score.r2.score, 0)
        self.assertEqual(row.score.reject_reasons, ())
        self.assertEqual(row.score.caution_reasons, ())
        self.assertEqual(len(transport.calls), 1)
        payload = json.loads(transport.calls[0][0].decode())
        self.assertEqual(payload["method"], "getAccountInfo")
        self.assertEqual(payload["params"][1]["encoding"], "base64")

    def test_token2022_without_extensions_passes(self):
        data = mint_bytes()
        report, _t, _c = run_check(
            [mint_id(2)],
            [rpc_ok(account_result(data, TOKEN_2022_PROGRAM))],
        )
        self.assertEqual(report.results[0].verdict, "pass")

    def test_unknown_extension_does_not_reject(self):
        # Type 18 is metadata pointer. It is recorded as other and not scored.
        data = token2022_bytes([(18, bytes(32))])
        view = parse_mint_account(data, TOKEN_2022_PROGRAM)
        self.assertEqual(view.extensions, ("other",))
        scored = score_view(view)
        self.assertEqual(scored.verdict, "pass")

    def test_score_is_deterministic(self):
        data = token2022_bytes([
            (EXT_TRANSFER_FEE, fee_payload(bps=50)),
            (EXT_PERMANENT_DELEGATE, DUMMY_KEY),
        ])
        view = parse_mint_account(data, TOKEN_2022_PROGRAM)
        first = score_view(view)
        second = score_view(view)
        self.assertEqual(first, second)
        self.assertEqual(first.verdict, "reject")
        self.assertEqual(first.reject_reasons, ("permanent_delegate",))
        self.assertEqual(first.caution_reasons, ("transfer_fee",))


class AuthorityTests(unittest.TestCase):
    def test_mint_authority_active_rejects(self):
        data = mint_bytes(mint_set=True)
        report, _t, _c = run_check(
            [mint_id(3)],
            [rpc_ok(account_result(data, TOKEN_PROGRAM))],
        )
        row = report.results[0]
        self.assertEqual(row.verdict, "reject")
        self.assertEqual(row.score.r1.score, 50)
        self.assertEqual(row.score.reject_reasons, ("mint_authority_active",))
        self.assertEqual(row.score.r1.reasons, ("mint_authority_active",))

    def test_freeze_authority_active_rejects(self):
        data = mint_bytes(freeze_set=True)
        report, _t, _c = run_check(
            [mint_id(4)],
            [rpc_ok(account_result(data, TOKEN_PROGRAM))],
        )
        row = report.results[0]
        self.assertEqual(row.verdict, "reject")
        self.assertEqual(row.score.r1.score, 50)
        self.assertEqual(row.score.reject_reasons, ("freeze_authority_active",))

    def test_both_authorities_score_r1_at_100(self):
        data = mint_bytes(mint_set=True, freeze_set=True)
        view = parse_mint_account(data, TOKEN_PROGRAM)
        scored = score_view(view)
        self.assertEqual(scored.r1.score, 100)
        self.assertEqual(
            scored.reject_reasons,
            ("mint_authority_active", "freeze_authority_active"),
        )

    def test_result_omits_authority_pubkey(self):
        data = mint_bytes(mint_set=True, freeze_set=True)
        report, _t, _c = run_check(
            [mint_id(5)],
            [rpc_ok(account_result(data, TOKEN_PROGRAM))],
        )
        blob = json.dumps(asdict(report.results[0]))
        self.assertNotIn(DUMMY_KEY.hex(), blob)
        self.assertNotIn(DUMMY_KEY_B58, blob)
        self.assertNotIn("mintAuthority", blob)


class Token2022Tests(unittest.TestCase):
    def _score(self, extensions, **kw):
        data = token2022_bytes(extensions, **kw)
        return score_view(parse_mint_account(data, TOKEN_2022_PROGRAM))

    def test_permanent_delegate_rejects(self):
        scored = self._score([(EXT_PERMANENT_DELEGATE, DUMMY_KEY)])
        self.assertEqual(scored.verdict, "reject")
        self.assertEqual(scored.reject_reasons, ("permanent_delegate",))
        self.assertEqual(scored.r2.score, 40)

    def test_zero_permanent_delegate_is_inert(self):
        scored = self._score([(EXT_PERMANENT_DELEGATE, bytes(32))])
        self.assertEqual(scored.verdict, "pass")

    def test_transfer_hook_program_rejects(self):
        scored = self._score([(EXT_TRANSFER_HOOK, hook_payload(program=True))])
        self.assertEqual(scored.verdict, "reject")
        self.assertIn("transfer_hook", scored.reject_reasons)

    def test_transfer_hook_authority_rejects(self):
        scored = self._score([(EXT_TRANSFER_HOOK, hook_payload(authority=True))])
        self.assertEqual(scored.verdict, "reject")
        self.assertIn("transfer_hook", scored.reject_reasons)

    def test_default_account_state_frozen_rejects(self):
        scored = self._score([(EXT_DEFAULT_ACCOUNT_STATE, bytes([2]))])
        self.assertEqual(scored.verdict, "reject")
        self.assertEqual(scored.reject_reasons, ("default_account_state_frozen",))

    def test_default_account_state_initialized_passes(self):
        scored = self._score([(EXT_DEFAULT_ACCOUNT_STATE, bytes([1]))])
        self.assertEqual(scored.verdict, "pass")

    def test_small_transfer_fee_is_caution(self):
        scored = self._score([(EXT_TRANSFER_FEE, fee_payload(bps=50))])
        self.assertEqual(scored.verdict, "caution")
        self.assertEqual(scored.caution_reasons, ("transfer_fee",))
        self.assertEqual(scored.r2.score, 15)
        self.assertEqual(scored.reject_reasons, ())

    def test_high_transfer_fee_rejects(self):
        scored = self._score([(EXT_TRANSFER_FEE, fee_payload(bps=HIGH_FEE_BPS))])
        self.assertEqual(scored.verdict, "reject")
        self.assertEqual(scored.reject_reasons, ("transfer_fee_high",))

    def test_transfer_fee_authority_rejects(self):
        scored = self._score([(EXT_TRANSFER_FEE, fee_payload(bps=0, authority=True))])
        self.assertEqual(scored.verdict, "reject")
        self.assertEqual(scored.reject_reasons, ("transfer_fee_authority_active",))

    def test_zero_fee_with_revoked_authority_passes(self):
        scored = self._score([(EXT_TRANSFER_FEE, fee_payload(bps=0))])
        self.assertEqual(scored.verdict, "pass")

    def test_older_fee_counts_when_higher(self):
        scored = self._score([(EXT_TRANSFER_FEE, fee_payload(bps=10, older_bps=80))])
        self.assertEqual(scored.verdict, "caution")
        self.assertEqual(scored.caution_reasons, ("transfer_fee",))

    def test_rpc_path_scores_token2022_reject(self):
        data = token2022_bytes([(EXT_DEFAULT_ACCOUNT_STATE, bytes([2]))])
        report, _t, _c = run_check(
            [mint_id(6)],
            [rpc_ok(account_result(data, TOKEN_2022_PROGRAM))],
        )
        self.assertEqual(report.results[0].verdict, "reject")
        self.assertEqual(
            report.results[0].score.reject_reasons,
            ("default_account_state_frozen",),
        )


class BudgetTests(unittest.TestCase):
    def test_first_timeout_is_min_of_cap_and_budget(self):
        report, transport, _c = run_check(
            [mint_id(1)],
            [clean_response()],
            budget_s=3.0,
            per_call_cap_s=5.0,
        )
        self.assertEqual(transport.calls[0][1], 3.0)
        self.assertEqual(report.results[0].verdict, "pass")

    def test_cap_wins_when_budget_is_larger(self):
        _report, transport, _c = run_check(
            [mint_id(1)],
            [clean_response()],
            budget_s=20.0,
            per_call_cap_s=5.0,
        )
        self.assertEqual(transport.calls[0][1], 5.0)

    def test_stalled_calls_shrink_timeout_and_stay_inside_budget(self):
        clock = Clock()
        transport = FakeTransport([], clock=clock, stall=True)
        report = check_mints(
            [mint_id(1), mint_id(2), mint_id(3)],
            enabled=True,
            transport=transport,
            clock=clock,
            sleep=clock.sleep,
            budget_s=5.0,
            per_call_cap_s=2.0,
            min_interval_s=0.0,
            max_retries=0,
        )
        self.assertEqual([call[1] for call in transport.calls], [2.0, 2.0, 1.0])
        self.assertLessEqual(report.elapsed_s, 5.0)
        self.assertEqual(report.elapsed_s, 5.0)
        self.assertTrue(all(row.verdict == "unknown" for row in report.results))
        self.assertTrue(all(row.status == "timeout" for row in report.results))

    def test_pacing_counts_toward_pass_time_and_shrinks_later_timeouts(self):
        report, transport, clock = run_check(
            [mint_id(1), mint_id(2), mint_id(3)],
            [clean_response(), clean_response(), clean_response()],
            budget_s=5.0,
            per_call_cap_s=5.0,
            min_interval_s=1.0,
        )
        self.assertEqual(clock.sleeps, [1.0, 1.0])
        self.assertGreaterEqual(report.elapsed_s, 2.0)
        self.assertLessEqual(report.elapsed_s, 5.0)
        self.assertEqual([call[1] for call in transport.calls], [5.0, 4.0, 3.0])
        self.assertEqual(report.elapsed_s, 2.0)

    def test_pace_that_does_not_fit_is_not_slept_past_budget(self):
        report, transport, clock = run_check(
            [mint_id(1), mint_id(2)],
            [clean_response(), clean_response()],
            budget_s=0.5,
            per_call_cap_s=5.0,
            min_interval_s=1.0,
        )
        self.assertEqual(len(transport.calls), 1)
        self.assertEqual(clock.sleeps, [])
        self.assertLessEqual(report.elapsed_s, 0.5)
        self.assertEqual(report.results[0].verdict, "pass")
        self.assertEqual(report.results[1].status, "budget")
        self.assertEqual(report.results[1].verdict, "unknown")

    def test_retry_after_larger_than_budget_is_not_slept(self):
        limited = HttpResult(429, {"Retry-After": "30"}, b"slow down")
        report, transport, clock = run_check(
            [mint_id(1), mint_id(2)],
            [limited, clean_response()],
            budget_s=2.0,
            per_call_cap_s=5.0,
            max_retries=1,
            max_backoff_s=30.0,
        )
        self.assertEqual(len(transport.calls), 1)
        self.assertNotIn(30.0, clock.sleeps)
        self.assertEqual(clock.sleeps, [])
        self.assertLessEqual(report.elapsed_s, 2.0)
        self.assertEqual(report.results[0].status, "rate_limited")
        self.assertEqual(report.results[0].verdict, "unknown")
        self.assertEqual(report.results[1].status, "rate_limited")
        self.assertEqual(report.results[1].verdict, "unknown")

    def test_backoff_that_fits_is_counted_in_pass_time(self):
        limited = HttpResult(429, {"retry-after": "1.5"}, b"")
        report, transport, clock = run_check(
            [mint_id(1)],
            [limited, clean_response()],
            budget_s=10.0,
            per_call_cap_s=5.0,
            max_retries=1,
            max_backoff_s=2.0,
        )
        self.assertEqual(len(transport.calls), 2)
        self.assertEqual(clock.sleeps, [1.5])
        self.assertGreaterEqual(report.elapsed_s, 1.5)
        self.assertLessEqual(report.elapsed_s, 10.0)
        # Retry timeout is min(cap, remaining after the backoff sleep).
        self.assertEqual(transport.calls[1][1], 5.0)
        self.assertEqual(report.results[0].verdict, "pass")

    def test_backoff_shrinks_the_retry_timeout(self):
        limited = HttpResult(429, {"Retry-After": "1.5"}, b"")
        _report, transport, _clock = run_check(
            [mint_id(1)],
            [limited, clean_response()],
            budget_s=4.0,
            per_call_cap_s=5.0,
            max_retries=1,
            max_backoff_s=2.0,
        )
        self.assertEqual(transport.calls[0][1], 4.0)
        self.assertEqual(transport.calls[1][1], 2.5)

    def test_stall_plus_pacing_stays_inside_budget(self):
        clock = Clock()

        def stall_then_ok(payload, timeout):
            # First call stalls for its full timeout. Later calls answer.
            if not transport.calls or len(transport.calls) == 1:
                clock.sleep(timeout)
                raise TimeoutError()
            return clean_response()

        transport = FakeTransport([stall_then_ok, stall_then_ok], clock=clock)
        # Replace the callable handling: FakeTransport treats a callable as the response.
        report = check_mints(
            [mint_id(1), mint_id(2)],
            enabled=True,
            transport=transport,
            clock=clock,
            sleep=clock.sleep,
            budget_s=4.0,
            per_call_cap_s=2.0,
            min_interval_s=1.0,
            max_retries=0,
        )
        self.assertLessEqual(report.elapsed_s, 4.0)
        self.assertEqual(report.results[0].status, "timeout")
        # The stall uses the first timeout (2s). Pacing then waits 1s, so the
        # second call sees 1s remaining and timeout min(2, 1).
        self.assertEqual(transport.calls[0][1], 2.0)
        self.assertEqual(clock.sleeps, [2.0, 1.0])
        self.assertEqual(len(transport.calls), 2)
        self.assertEqual(transport.calls[1][1], 1.0)
        self.assertEqual(report.elapsed_s, 3.0)
        self.assertEqual(report.results[1].verdict, "pass")

    def test_client_rejects_disallowed_method(self):
        clock = Clock()
        client = RpcClient(
            FakeTransport([]),
            clock=clock,
            sleep=clock.sleep,
            budget_s=5.0,
        )
        with self.assertRaises(ValueError):
            client.call("getBalance", [])


class MalformedTests(unittest.TestCase):
    def _status(self, response):
        report, _t, _c = run_check([mint_id(9)], [response])
        row = report.results[0]
        self.assertEqual(row.verdict, "unknown")
        self.assertNotEqual(row.verdict, "pass")
        self.assertIsNone(row.score)
        return row.status

    def test_http_500_is_unavailable(self):
        self.assertEqual(self._status(HttpResult(500, {}, b"nope")), "unavailable")

    def test_body_not_json_is_malformed(self):
        self.assertEqual(self._status(HttpResult(200, {}, b"not-json")), "malformed")

    def test_json_rpc_error_is_unknown(self):
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "error": {"code": -32602, "message": "bad"}}).encode()
        self.assertEqual(self._status(HttpResult(200, {}, body)), "rpc_error")

    def test_missing_account_is_unknown(self):
        self.assertEqual(
            self._status(rpc_ok({"context": {"slot": 1}, "value": None})),
            "account_missing",
        )

    def test_bad_base64_is_malformed(self):
        result = {
            "value": {
                "data": ["!!!!", "base64"],
                "owner": TOKEN_PROGRAM,
            }
        }
        self.assertEqual(self._status(rpc_ok(result)), "malformed")

    def test_truncated_mint_is_malformed(self):
        self.assertEqual(
            self._status(rpc_ok(account_result(b"\x00" * 10, TOKEN_PROGRAM))),
            "malformed",
        )

    def test_tlv_overrun_is_malformed(self):
        data = bytearray(token2022_bytes([]))
        # Header claims a payload longer than the bytes that follow.
        data.extend((EXT_PERMANENT_DELEGATE).to_bytes(2, "little"))
        data.extend((32).to_bytes(2, "little"))
        data.extend(b"\x01\x02")
        self.assertEqual(
            self._status(rpc_ok(account_result(bytes(data), TOKEN_2022_PROGRAM))),
            "malformed",
        )

    def test_wrong_owner_is_unknown(self):
        self.assertEqual(
            self._status(rpc_ok(account_result(mint_bytes(), "11111111111111111111111111111111"))),
            "wrong_owner",
        )

    def test_uninitialized_mint_is_unknown(self):
        self.assertEqual(
            self._status(rpc_ok(account_result(mint_bytes(initialized=False), TOKEN_PROGRAM))),
            "uninitialized",
        )

    def test_transport_oserror_is_unavailable(self):
        self.assertEqual(self._status(OSError("down")), "unavailable")

    def test_transport_timeout_is_timeout(self):
        self.assertEqual(self._status(TimeoutError()), "timeout")

    def test_nonzero_mint_padding_is_malformed(self):
        data = bytearray(token2022_bytes([(EXT_DEFAULT_ACCOUNT_STATE, bytes([1]))]))
        data[90] = 1
        self.assertEqual(
            self._status(rpc_ok(account_result(bytes(data), TOKEN_2022_PROGRAM))),
            "malformed",
        )

    def test_legacy_owner_with_extra_bytes_is_malformed(self):
        data = token2022_bytes([(EXT_DEFAULT_ACCOUNT_STATE, bytes([1]))])
        self.assertEqual(
            self._status(rpc_ok(account_result(data, TOKEN_PROGRAM))),
            "malformed",
        )

    def test_rpc_fault_message_is_the_code(self):
        fault = RpcFault("timeout")
        self.assertEqual(str(fault), "timeout")
        self.assertEqual(fault.code, "timeout")


if __name__ == "__main__":
    unittest.main()
