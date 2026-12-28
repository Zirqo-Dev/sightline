"""JSON-RPC client for the backup rug check.

Every call uses ``timeout = min(per_call_cap, remaining_budget)``.
Pacing waits and backoff waits are slept on the same clock and count
toward the pass-time budget. A wait that would pass the deadline is
not taken.

The transport is injectable. Tests pass a fake. The stdlib transport
is used only when a caller supplies an RPC URL.

Failures raise ``RpcFault`` whose message is a short code. Server text
is discarded.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Callable, Mapping

USER_AGENT = "sightline-rug-fallback/1"
ALLOWED_METHODS = frozenset({"getAccountInfo"})
RETRYABLE_RPC_CODES = frozenset({-32429, 429, -32005})

Transport = Callable[[bytes, float], "HttpResult"]


@dataclass(frozen=True)
class HttpResult:
    status: int
    headers: Mapping[str, str]
    body: bytes


class RpcFault(Exception):
    """RPC failure. ``str(self)`` is the short code only."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def urllib_transport(url: str, user_agent: str = USER_AGENT) -> Transport:
    """POST JSON-RPC with the stdlib client. The URL is not logged."""

    def transport(payload: bytes, timeout: float) -> HttpResult:
        req = urllib.request.Request(
            url,
            data=payload,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "User-Agent": user_agent,
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return HttpResult(int(resp.status), dict(resp.headers.items()), resp.read())
        except urllib.error.HTTPError as exc:
            body = b""
            try:
                body = exc.read() or b""
            except Exception:
                body = b""
            headers = {}
            if exc.headers is not None:
                headers = dict(exc.headers.items())
            return HttpResult(int(exc.code), headers, body)
        except urllib.error.URLError as exc:
            reason = exc.reason
            if isinstance(reason, TimeoutError) or "timed out" in str(reason).lower():
                raise TimeoutError() from None
            raise OSError() from None
        except TimeoutError:
            raise TimeoutError() from None

    return transport


def _header(headers: Mapping[str, str], name: str) -> str | None:
    want = name.lower()
    for key, value in headers.items():
        if str(key).lower() == want:
            return str(value)
    return None


def _retry_after(headers: Mapping[str, str]) -> float | None:
    raw = _header(headers, "Retry-After")
    if raw is None or raw == "":
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    if value < 0:
        return None
    return value


class RpcClient:
    """Budgeted JSON-RPC caller.

    ``sleep`` must advance ``clock``. The default pair is ``time.sleep``
    and ``time.monotonic``.
    """

    def __init__(
        self,
        transport: Transport,
        *,
        budget_s: float = 20.0,
        per_call_cap_s: float = 5.0,
        min_interval_s: float = 0.0,
        max_retries: int = 0,
        max_backoff_s: float = 2.0,
        max_calls: int = 12,
        clock: Callable[[], float] | None = None,
        sleep: Callable[[float], None] | None = None,
    ):
        if transport is None:
            raise ValueError("transport is required")
        if budget_s <= 0:
            raise ValueError("budget_s must be positive")
        if per_call_cap_s <= 0:
            raise ValueError("per_call_cap_s must be positive")
        if min_interval_s < 0:
            raise ValueError("min_interval_s must be >= 0")
        if max_retries < 0:
            raise ValueError("max_retries must be >= 0")
        if max_backoff_s < 0:
            raise ValueError("max_backoff_s must be >= 0")
        if max_calls < 0:
            raise ValueError("max_calls must be >= 0")
        self.transport = transport
        self.budget_s = float(budget_s)
        self.per_call_cap_s = float(per_call_cap_s)
        self.min_interval_s = float(min_interval_s)
        self.max_retries = int(max_retries)
        self.max_backoff_s = float(max_backoff_s)
        self.max_calls = int(max_calls)
        self.calls_made = 0
        self.clock = clock or time.monotonic
        self.sleep = sleep or time.sleep
        self._started = self.clock()
        self._last_end: float | None = None
        self._pending_wait = 0.0
        self._pending_limit = False
        self._id = 0
        self.timeouts: list[float] = []

    def remaining(self) -> float:
        return self.budget_s - (self.clock() - self._started)

    def elapsed(self) -> float:
        return self.clock() - self._started

    def call(self, method: str, params) -> object:
        if method not in ALLOWED_METHODS:
            raise ValueError("RPC method not allowed")
        attempt = 0
        while True:
            if self.calls_made >= self.max_calls:
                raise RpcFault("cap_exceeded")
            self._wait_turn()
            remaining = self.remaining()
            if remaining <= 0:
                raise RpcFault("budget")
            timeout = min(self.per_call_cap_s, remaining)
            self.timeouts.append(timeout)
            self.calls_made += 1
            self._id += 1
            payload = json.dumps(
                {"jsonrpc": "2.0", "id": self._id, "method": method, "params": params},
                separators=(",", ":"),
            ).encode()
            fault, retry_after, result = self._once(payload, timeout)
            self._last_end = self.clock()
            if fault is None:
                return result
            retryable = fault in ("timeout", "unavailable", "rate_limited", "server_error")
            if (not retryable) or attempt >= self.max_retries:
                raise RpcFault(fault)
            delay = self._backoff_delay(attempt, retry_after)
            self._pending_wait = max(self._pending_wait, delay)
            self._pending_limit = fault == "rate_limited"
            attempt += 1

    def _once(self, payload: bytes, timeout: float):
        try:
            http = self.transport(payload, timeout)
        except TimeoutError:
            return "timeout", None, None
        except Exception:
            # Transport faults, including ValueError and RuntimeError, stay
            # inside this read. The caller records unknown.
            return "unavailable", None, None
        if not isinstance(http, HttpResult):
            return "malformed", None, None
        try:
            retry_after = _retry_after(http.headers or {})
            status = int(http.status)
        except Exception:
            return "malformed", None, None
        if status == 429:
            return "rate_limited", retry_after, None
        if status >= 500:
            return "server_error", retry_after, None
        if status != 200:
            return "unavailable", None, None
        try:
            text = http.body.decode("utf-8")
            data = json.loads(text)
        except (UnicodeDecodeError, json.JSONDecodeError, AttributeError, RecursionError, ValueError, TypeError):
            return "malformed", None, None
        if not isinstance(data, dict):
            return "malformed", None, None
        if "error" in data:
            err = data.get("error")
            code = err.get("code") if isinstance(err, dict) else None
            if code in RETRYABLE_RPC_CODES:
                return "rate_limited", retry_after, None
            return "rpc_error", None, None
        if "result" not in data:
            return "malformed", None, None
        return None, None, data.get("result")

    def _wait_turn(self) -> None:
        wait = self._pending_wait
        limit_wait = self._pending_limit
        self._pending_wait = 0.0
        self._pending_limit = False
        if self._last_end is not None and self.min_interval_s > 0:
            gap = self.min_interval_s - (self.clock() - self._last_end)
            if gap > wait:
                wait = gap
        if wait <= 0:
            return
        remaining = self.remaining()
        if remaining <= 0 or wait > remaining:
            # Do not sleep past the deadline. The caller sees why the
            # next attempt cannot start.
            if limit_wait:
                raise RpcFault("rate_limited")
            raise RpcFault("budget")
        self.sleep(wait)

    def _backoff_delay(self, attempt: int, retry_after: float | None) -> float:
        delay = min(float(2 ** attempt), self.max_backoff_s)
        if retry_after is not None:
            delay = max(delay, min(float(retry_after), self.max_backoff_s))
        return delay
