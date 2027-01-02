"""Restore public token mints that a later rewrite redacted.

Wallet ids, personal identifiers, and secrets stay redacted. Append-only
history is not rewritten. Recovery only fills mint fields that were already
meant to be public.
"""

import json
from pathlib import Path

from races.scrub import is_b58

ROOT = Path(__file__).resolve().parent
RECOVER_PATH = ROOT / "r3_roster_recover.json"
_MINT_KEYS = ("mint", "pool_id", "input_mint", "output_mint")
_ROSTER_MATCH = ("symbol", "listed_on", "source", "binance_symbol")


def public_id(value):
    return isinstance(value, str) and is_b58(value)


def collect_public_ids(node, found=None):
    found = set() if found is None else found
    if isinstance(node, dict):
        for key, value in node.items():
            if key in _MINT_KEYS and public_id(value):
                found.add(value)
            elif key in ("entered",) and isinstance(value, list):
                for item in value:
                    if public_id(item):
                        found.add(item)
            elif key in ("ranked", "cooldowns") and isinstance(value, dict):
                for item in value:
                    if public_id(item):
                        found.add(item)
            collect_public_ids(value, found)
    elif isinstance(node, list):
        for item in node:
            collect_public_ids(item, found)
    return found


def allow_loaded(ledger, *blobs):
    for blob in blobs:
        for item in collect_public_ids(blob):
            ledger.allow_add(item)


def restore_loaded(ledger, state):
    """Fill redacted public mint fields from sibling files and the R3 recovery map."""
    trades = ledger.read_jsonl("trades.jsonl")
    roster_file = ledger.read_json("r3-roster.json", {})
    universe_file = ledger.read_json("r5-universe.json", {})
    positions_file = ledger.read_json("positions.json", {})
    recover_map = _load_recover_map()

    allow_loaded(ledger, state, roster_file, universe_file, positions_file, trades, recover_map)
    _restore_entered(state, trades)
    _restore_r3(state, roster_file, recover_map)
    _restore_r5(state, universe_file)
    allow_loaded(ledger, state, roster_file, universe_file, recover_map)
    return state


def _load_recover_map():
    if not RECOVER_PATH.is_file():
        return {}
    try:
        return json.loads(RECOVER_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def _restore_entered(state, trades):
    books = state.get("wallets") or {}
    for wallet, book in books.items():
        if not isinstance(book, dict):
            continue
        entered = list(book.get("entered") or [])
        if entered and all(public_id(mint) for mint in entered):
            continue
        buys = []
        seen = set()
        for row in trades:
            if row.get("wallet") != wallet or row.get("action") != "buy":
                continue
            mint = row.get("mint")
            if public_id(mint) and mint not in seen:
                seen.add(mint)
                buys.append(mint)
        if not buys:
            continue
        if not entered or all(not public_id(mint) for mint in entered):
            if not entered or len(buys) == len(entered):
                book["entered"] = buys


def _row_key(row):
    return tuple(row.get(key) for key in _ROSTER_MATCH)


def _restore_r3(state, roster_file, recover_map):
    st = state.get("r3")
    if not isinstance(st, dict):
        return
    roster = list(st.get("roster") or [])
    sources = []
    file_rows = roster_file.get("roster") if isinstance(roster_file, dict) else None
    if isinstance(file_rows, list):
        sources.append(file_rows)
    map_rows = recover_map.get("roster") if isinstance(recover_map, dict) else None
    if isinstance(map_rows, list):
        sources.append(map_rows)
    restored = 0
    for index, row in enumerate(roster):
        if not isinstance(row, dict) or public_id(row.get("mint")):
            continue
        mint = _match_mint(row, index, sources)
        if mint:
            row["mint"] = mint
            restored += 1
    st["roster"] = roster
    selected = list(st.get("selected") or [])
    for index, row in enumerate(selected):
        if isinstance(row, dict) and not public_id(row.get("mint")):
            mint = _match_mint(row, index, [roster] + sources)
            if mint:
                row["mint"] = mint
    st["selected"] = selected
    ranked = st.get("ranked") or {}
    if ranked and not all(public_id(key) for key in ranked):
        st["ranked"] = {}
    filled = list(st.get("filled") or [])
    if filled and not all(public_id(mint) for mint in filled):
        st["filled"] = [mint for mint in filled if public_id(mint)]
    if restored:
        _resume_r3(st)


def _match_mint(row, index, sources):
    key = _row_key(row)
    for source in sources:
        if index < len(source) and isinstance(source[index], dict):
            cand = source[index]
            if public_id(cand.get("mint")) and _row_key(cand) == key:
                return cand["mint"]
        hits = [
            cand.get("mint")
            for cand in source
            if isinstance(cand, dict) and public_id(cand.get("mint")) and _row_key(cand) == key
        ]
        uniq = list(dict.fromkeys(hits))
        if len(uniq) == 1:
            return uniq[0]
    return None


def _resume_r3(st):
    roster = st.get("roster") or []
    if not roster or not all(public_id(row.get("mint")) for row in roster if isinstance(row, dict)):
        return
    if st.get("phase") != "off":
        return
    if st.get("selected") or st.get("filled"):
        return
    # Ranking quoted a redacted mint and turned the book off. Resume ranking.
    st["phase"] = "rank"
    st["ranked"] = {}
    st["selected"] = []


def _restore_r5(state, universe_file):
    st = state.get("r5")
    if not isinstance(st, dict):
        return
    tokens = list(st.get("tokens") or [])
    file_tokens = universe_file.get("tokens") if isinstance(universe_file, dict) else None
    if not isinstance(file_tokens, list):
        return
    for index, row in enumerate(tokens):
        if not isinstance(row, dict) or public_id(row.get("mint")):
            continue
        if index < len(file_tokens) and isinstance(file_tokens[index], dict):
            cand = file_tokens[index]
            if public_id(cand.get("mint")) and cand.get("symbol") == row.get("symbol"):
                row["mint"] = cand["mint"]
    st["tokens"] = tokens
