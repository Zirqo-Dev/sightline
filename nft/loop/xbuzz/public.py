"""Reject public documents that carry private X or wallet fields."""
from __future__ import annotations

import re

# A response digest is part of the freeze record. Every other long hex is refused.
HASH_FIELDS = frozenset({"response_sha256"})

FORBIDDEN_KEYS = frozenset({
    "post_id", "post_ids", "id_str",
    "author_id", "author_ids", "author_key",
    "handle", "handles", "screen_name",
    "twitter_username", "twitter",
    "text", "full_text", "body",
    "wallet", "wallets", "address", "addresses",
    "followers", "follower_count",
    "api_key", "authorization", "token", "secret",
    "editors", "owner",
})

_HANDLE = re.compile(r"(?<![A-Za-z0-9_])@[A-Za-z0-9_]{2,}")
_OX40 = re.compile(r"(?<![0-9A-Za-z])0x[0-9a-fA-F]{40}(?![0-9a-fA-F])")
_OX64 = re.compile(r"(?<![0-9A-Za-z])0x[0-9a-fA-F]{64}(?![0-9a-fA-F])")
_BARE64 = re.compile(r"(?<![0-9A-Za-z])[0-9a-fA-F]{64}(?![0-9a-fA-F])")
_SECRET_NAME = re.compile(r"OPENSEA_API_KEY|API_KEY|api_key\s*[:=]")


class PublicError(ValueError):
    pass


def assert_public(node):
    """Raise if `node` is not safe to commit or print. The message names a class, not the value."""
    problems = []
    _walk(node, None, problems)
    if problems:
        kind = problems[0]
        raise PublicError("public output refused (%s)" % kind)


def _walk(node, key, problems):
    if isinstance(node, dict):
        for child_key, value in node.items():
            if child_key in FORBIDDEN_KEYS:
                problems.append("key")
                return
            _walk(value, child_key, problems)
            if problems:
                return
        return
    if isinstance(node, list):
        for value in node:
            _walk(value, key, problems)
            if problems:
                return
        return
    if not isinstance(node, str):
        return
    if _HANDLE.search(node) or "-from:" in node:
        problems.append("handle")
        return
    if _SECRET_NAME.search(node):
        problems.append("secret")
        return
    if _OX40.search(node) or _OX64.search(node):
        problems.append("hex")
        return
    if key not in HASH_FIELDS and _BARE64.search(node):
        problems.append("hex")
