"""B-arm names v4 and query v2.

Option A names v1 / query v1 are not in this module and are not modified.
A query or name-rule change after the first freeze needs a new stamp. Do not backfill.

The official OpenSea title of slug clonex contains a person name. Every public
field uses the on-chain name CloneX. That title is never stored here.
"""
from __future__ import annotations

import re

from .stamps import NAMES_VERSION, QUERY_VERSION

# Slug of a different, not-safelisted contract. It is not the Pudgy Present alias.
LOOKALIKE_SLUGS = frozenset({"pudgy-rods"})

# Slug clonex always publishes this name, whatever the marketplace title says.
CLONE_X_SLUG = "clonex"
CLONE_X_NAME = "CloneX"

# Frozen alias fixes required before any B query is frozen.
# needs_coterm: a parent-brand token is in the query, so the v2.1 co-term applies.
_PUDGY = {
    "safe_name": "Pudgy Present",
    "aliases": ["Pudgy Present", "PudgyPresent", "Pudgy Rods"],
    "needs_coterm": False,
}
_HYTOPIA = {
    "safe_name": "HYTOPIA Worlds",
    "aliases": ["TOPIA", "HYTOPIA Worlds"],
    "needs_coterm": True,
}
_POTATOZ = {
    "safe_name": "Potatoz",
    "aliases": ["Potatoz"],
    "needs_coterm": False,
}
_OTHERDEED = {
    "safe_name": "Otherdeed",
    "aliases": ["Otherdeed"],
    "needs_coterm": False,
}
_LIL = {
    "safe_name": "Lil Bangers",
    "aliases": ["Lil' Bangers", "Lil Bangers"],
    "needs_coterm": False,
}
_CLONE = {
    "safe_name": CLONE_X_NAME,
    "aliases": [CLONE_X_NAME],
    "needs_coterm": False,
}

BY_SLUG = {
    CLONE_X_SLUG: _CLONE,
    "pudgy-present": _PUDGY,
    "pudgypresent": _PUDGY,
    "hytopia-worlds": _HYTOPIA,
    "potatoz": _POTATOZ,
    "otherdeed": _OTHERDEED,
    "lil-bangers-": _LIL,
}

BY_NAME = {
    "clonex": _CLONE,
    "pudgypresent": _PUDGY,
    "pudgyrods": _PUDGY,
    "topia": _HYTOPIA,
    "hytopia": _HYTOPIA,
    "hytopiaworlds": _HYTOPIA,
    "potatoz": _POTATOZ,
    "otherdeed": _OTHERDEED,
    "lilbangers": _LIL,
}

_SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{0,80}$")
_PAREN_BY = re.compile(r"\(\s*by\s+[^)]+\)", re.I)
_SLUG_MARK = re.compile(r"[-_]by[-_]", re.I)
_NAME_BY = re.compile(r"\bby\s+\S+", re.I)

_OPERATORS = "-is:retweet -is:reply"


def slug_ok(slug):
    return isinstance(slug, str) and _SLUG.fullmatch(slug) is not None


def normalize_name(text):
    if not isinstance(text, str):
        return ""
    return "".join(ch for ch in text.lower() if ch.isascii() and ch.isalnum())


def credits_creator(name, slug=""):
    """Same shape as the radar rule: an @ credit, a 'by' credit, or a -by- slug mark.

    Those collections are excluded. The credited text is not rewritten into a public name.
    """
    name = name.strip() if isinstance(name, str) else ""
    slug = slug.strip() if isinstance(slug, str) else ""
    for text in (name, slug):
        if text and ("@" in text or _PAREN_BY.search(text)):
            return True
    for text in (slug, name):
        if text and _SLUG_MARK.search(text):
            return True
    return bool(name and _NAME_BY.search(name))


def rule_for(slug, official, onchain):
    if slug in BY_SLUG:
        return BY_SLUG[slug]
    for text in (official, onchain):
        key = normalize_name(text)
        if key in BY_NAME:
            return BY_NAME[key]
    return None


def resolve_identity(norm):
    """Public name fields for one candidate. Never returns a marketplace title that credits someone."""
    slug = norm.get("slug") or ""
    official = norm.get("official_name") if isinstance(norm.get("official_name"), str) else None
    onchain = norm.get("onchain_name") if isinstance(norm.get("onchain_name"), str) else None
    if slug in LOOKALIKE_SLUGS:
        return {"exclude": "lookalike", "title_redacted": True}
    if slug == CLONE_X_SLUG:
        redacted = bool(official and official != CLONE_X_NAME)
        return _named(
            slug, CLONE_X_NAME, [CLONE_X_NAME], CLONE_X_NAME, False, redacted,
        )
    creator = credits_creator(official, slug) or credits_creator(onchain, "")
    if creator:
        return {"exclude": "creator_attributed", "title_redacted": True}
    rule = rule_for(slug, official, onchain)
    unsafe = bool(norm.get("unsafe_title"))
    if unsafe:
        official_public = None
    else:
        official_public = official.strip() if official and official.strip() else None
    onchain_public = onchain.strip() if onchain and onchain.strip() else None
    coterm = bool(norm.get("generic") or norm.get("parent_brand"))
    aliases = []
    safe = None
    if rule:
        safe = rule["safe_name"]
        aliases = list(rule["aliases"])
        coterm = coterm or bool(rule.get("needs_coterm"))
    elif official_public:
        safe = official_public
    elif onchain_public:
        safe = onchain_public
    if safe is None:
        return {
            "exclude": None,
            "safe_name": None,
            "onchain_name": onchain_public,
            "aliases": [],
            "query": None,
            "needs_coterm": False,
            "title_redacted": unsafe or creator,
            "names_version": NAMES_VERSION,
            "query_version": QUERY_VERSION,
        }
    if safe not in aliases:
        aliases = [safe] + [alias for alias in aliases if alias != safe]
    redacted = unsafe or (official is not None and official != safe and official_public is None)
    return _named(slug, safe, aliases, onchain_public, coterm, redacted)


def _named(slug, safe, aliases, onchain, coterm, redacted):
    return {
        "exclude": None,
        "safe_name": safe,
        "onchain_name": onchain or None,
        "aliases": list(aliases),
        "query": build_query(slug, safe, aliases, coterm),
        "needs_coterm": bool(coterm),
        "title_redacted": bool(redacted),
        "names_version": NAMES_VERSION,
        "query_version": QUERY_VERSION,
    }


def build_query(slug, safe_name, aliases, coterm):
    """v2 query. Contract and promo exclusions stay off this string.

    A generic or parent-brand name adds the co-term. Required terms are not evidence
    that a post is on-topic. No account is a query term.
    """
    terms = []
    seen = set()

    def add(term, quote):
        if not isinstance(term, str):
            return
        term = term.strip()
        if not term or term in seen or "@" in term:
            return
        seen.add(term)
        terms.append('"%s"' % term.replace('"', "") if quote else term)

    add(slug, False)
    add(safe_name, True)
    for alias in aliases or []:
        add(alias, True)
    if not terms:
        return None
    clause = "(" + " OR ".join(terms) + ")"
    if coterm:
        clause = clause + " (nft OR opensea OR floor OR mint OR %s)" % slug
    return clause + " " + _OPERATORS


def box_query(query, contract=None, exclude_from=None):
    """Box-only query. Callers must not write the result into the public repo.

    `exclude_from` is a project's own account, used only as -from:, and only when the
    private sidecar already checked the marketplace field against the official site.
    """
    if not query:
        return None
    text = query
    if contract and isinstance(contract, str) and contract.startswith("0x") and "@" not in contract:
        text = text.replace("(", "(" + contract.lower() + " OR ", 1)
    for handle in exclude_from or []:
        if not isinstance(handle, str):
            continue
        token = handle.strip().lstrip("@")
        if token and token.isascii() and " " not in token and "@" not in token:
            text += " -from:" + token
    return text
