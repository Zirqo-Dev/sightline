"""Backup on-chain rug check. Off by default.

Reads a Solana mint account and records mint authority, freeze authority,
and Token-2022 extensions as a log-only shadow. This package is not
imported by the scanner. ``check_mints`` returns immediately unless the
caller passes ``enabled=True``.

Python 3.12 standard library only. In-repo authority status comes from
the existing on-chain parser.
"""

from .check import ENABLED, PassReport, check_mints, valid_mint
from .layout import MintView, parse_mint_account
from .rpc import HttpResult, RpcClient, RpcFault
from .score import Shadow, score_view

__all__ = [
    "ENABLED",
    "HttpResult",
    "MintView",
    "PassReport",
    "RpcClient",
    "RpcFault",
    "Shadow",
    "check_mints",
    "parse_mint_account",
    "score_view",
    "valid_mint",
]
