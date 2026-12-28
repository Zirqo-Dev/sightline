"""Backup on-chain rug check. Off by default.

Reads a Solana mint account and scores mint authority, freeze authority,
and Token-2022 extensions. This package is not imported by the scanner.
``check_mints`` returns immediately unless the caller passes
``enabled=True``.

Python 3.12 standard library only.
"""

from .check import ENABLED, PassReport, check_mints
from .layout import MintView, parse_mint_account
from .rpc import HttpResult, RpcClient, RpcFault
from .score import Score, score_view

__all__ = [
    "ENABLED",
    "HttpResult",
    "MintView",
    "PassReport",
    "RpcClient",
    "RpcFault",
    "Score",
    "check_mints",
    "parse_mint_account",
    "score_view",
]
