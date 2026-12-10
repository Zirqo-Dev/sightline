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
    def __init__(self, message, kind=None, field=None):
        super().__init__(message)
        self.kind = kind
        self.field = field


def _coarse(kind):
    if kind in ("hex40", "hex64"):
        return "hex"
    if kind == "forbidden_key":
        return "key"
    return kind


def text_refusal(text, key=None):
    """Class of one string, or None when it may be stored. The value is not returned."""
    if not isinstance(text, str):
        return None
    if _HANDLE.search(text) or "-from:" in text:
        return "handle"
    if _SECRET_NAME.search(text):
        return "secret"
    if _OX40.search(text):
        return "hex40"
    if _OX64.search(text):
        return "hex64"
    if key not in HASH_FIELDS and _BARE64.search(text):
        return "hex64"
    return None


def locate_refusal(node, key=None, path=""):
    """First refusal as (kind, field path). The path is keys and indexes, never the value."""
    if isinstance(node, dict):
        for child_key, value in node.items():
            child = ("%s.%s" % (path, child_key)) if path else str(child_key)
            if child_key in FORBIDDEN_KEYS:
                return "forbidden_key", child
            found = locate_refusal(value, child_key, child)
            if found:
                return found
        return None
    if isinstance(node, list):
        for index, value in enumerate(node):
            child = "%s.%d" % (path, index) if path else str(index)
            found = locate_refusal(value, key, child)
            if found:
                return found
        return None
    if isinstance(node, str):
        kind = text_refusal(node, key)
        if kind:
            return kind, path or "value"
    return None


def assert_public(node):
    """Raise if `node` is not safe to commit or print. The message names a class, not the value."""
    found = locate_refusal(node)
    if found:
        kind, field = found
        raise PublicError("public output refused (%s)" % _coarse(kind), kind=kind, field=field)

