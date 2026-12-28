"""Backup on-chain rug check. Off unless the caller passes ``enabled=True``.

The live scanner does not import this module. A disabled call makes no
RPC request and returns ``status="disabled"``.

One ``getAccountInfo`` read per mint, base64 encoding. The result names
the verdict and the reject or caution reasons. It does not include
authority pubkeys.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass

from .layout import LayoutError, parse_mint_account
from .rpc import RpcClient, RpcFault, urllib_transport
from .score import Score, score_view

# Module flag. The scanner does not read it. Callers must pass enabled=True.
ENABLED = False

DEFAULT_BUDGET_S = 20.0
DEFAULT_PER_CALL_CAP_S = 5.0
DEFAULT_MIN_INTERVAL_S = 0.5
DEFAULT_MAX_RETRIES = 1
DEFAULT_MAX_BACKOFF_S = 2.0


@dataclass(frozen=True)
class MintResult:
    mint: str
    status: str
    verdict: str
    score: Score | None


@dataclass(frozen=True)
class PassReport:
    enabled: bool
    status: str
    budget_s: float
    elapsed_s: float
    attempted: int
    results: tuple[MintResult, ...]


def check_mints(
    mints,
    *,
    enabled: bool = False,
    transport=None,
    rpc_url: str | None = None,
    budget_s: float = DEFAULT_BUDGET_S,
    per_call_cap_s: float = DEFAULT_PER_CALL_CAP_S,
    min_interval_s: float = DEFAULT_MIN_INTERVAL_S,
    max_retries: int = DEFAULT_MAX_RETRIES,
    max_backoff_s: float = DEFAULT_MAX_BACKOFF_S,
    clock=None,
    sleep=None,
) -> PassReport:
    """Score mints from on-chain account data.

    ``enabled`` defaults to false, matching ``ENABLED``. A false flag
    returns immediately and does not call ``transport``.
    """
    budget_s = float(budget_s)
    if not enabled:
        return PassReport(
            enabled=False,
            status="disabled",
            budget_s=budget_s,
            elapsed_s=0.0,
            attempted=0,
            results=(),
        )
    if transport is None:
        if not rpc_url:
            return PassReport(
                enabled=True,
                status="no_transport",
                budget_s=budget_s,
                elapsed_s=0.0,
                attempted=0,
                results=(),
            )
        transport = urllib_transport(rpc_url)

    client = RpcClient(
        transport,
        budget_s=budget_s,
        per_call_cap_s=per_call_cap_s,
        min_interval_s=min_interval_s,
        max_retries=max_retries,
        max_backoff_s=max_backoff_s,
        clock=clock,
        sleep=sleep,
    )
    results = []
    attempted = 0
    stop = None
    cache = {}
    for mint in mints:
        if stop is not None:
            results.append(_unknown(mint, stop))
            continue
        if not isinstance(mint, str) or not mint:
            results.append(_unknown(mint if isinstance(mint, str) else "", "malformed"))
            continue
        if mint in cache:
            results.append(cache[mint])
            continue
        if client.remaining() <= 0:
            stop = "budget"
            results.append(_unknown(mint, "budget"))
            continue
        attempted += 1
        row = _read_one(client, mint)
        cache[mint] = row
        results.append(row)
        if row.status in ("rate_limited", "budget"):
            stop = row.status
    elapsed = client.elapsed()
    status = "ok"
    if stop is not None:
        status = stop
    return PassReport(
        enabled=True,
        status=status,
        budget_s=budget_s,
        elapsed_s=elapsed,
        attempted=attempted,
        results=tuple(results),
    )


def _read_one(client: RpcClient, mint: str) -> MintResult:
    try:
        result = client.call(
            "getAccountInfo",
            [mint, {"encoding": "base64", "commitment": "confirmed"}],
        )
    except RpcFault as exc:
        status = "unavailable" if exc.code == "server_error" else exc.code
        return _unknown(mint, status)
    try:
        data, owner = _account_bytes(result)
        view = parse_mint_account(data, owner)
        scored = score_view(view)
    except LayoutError as exc:
        return _unknown(mint, exc.code)
    except (ValueError, TypeError, KeyError):
        return _unknown(mint, "malformed")
    return MintResult(mint=mint, status="ok", verdict=scored.verdict, score=scored)


def _account_bytes(result) -> tuple[bytes, str]:
    if not isinstance(result, dict):
        raise LayoutError("malformed")
    value = result.get("value")
    if value is None:
        raise LayoutError("account_missing")
    if not isinstance(value, dict):
        raise LayoutError("malformed")
    owner = value.get("owner")
    if not isinstance(owner, str) or not owner:
        raise LayoutError("malformed")
    data = value.get("data")
    if not isinstance(data, list) or not data or not isinstance(data[0], str):
        raise LayoutError("malformed")
    if len(data) > 1 and data[1] != "base64":
        raise LayoutError("malformed")
    try:
        raw = base64.b64decode(data[0], validate=True)
    except (ValueError, TypeError):
        raise LayoutError("malformed") from None
    return raw, owner


def _unknown(mint: str, status: str) -> MintResult:
    return MintResult(mint=mint, status=status, verdict="unknown", score=None)
