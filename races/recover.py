"""Restore public token mints that a later rewrite redacted.

Only known public token and pool fields are restored, and only in the
places those fields belong. Private parent fields stay private. Restored
values are not added to the global scrub allow-list.
"""

import json
from pathlib import Path

from races.scrub import is_b58

ROOT = Path(__file__).resolve().parent
RECOVER_PATH = ROOT / "r3_roster_recover.json"
_ROSTER_MATCH = ("symbol", "listed_on", "source", "binance_symbol")
_ROSTER_ROW_KEYS = frozenset(("mint", "symbol", "listed_on", "source", "binance_symbol"))
_PRIVATE_PARENTS = frozenset({
    "dev", "twitter", "telegram", "instagram", "owner", "holder", "holders",
    "creator", "deployer", "authority", "user", "wallet", "address", "pubkey",
    "signature", "secret", "seed",
})


def public_id(value):
    return isinstance(value, str) and is_b58(value)


def restore_loaded(ledger, state):
    """Fill redacted public mint fields from sibling files and the R3 recovery map."""
    trades = ledger.read_jsonl("trades.jsonl")
    roster_file = ledger.read_json("r3-roster.json", {})
    universe_file = ledger.read_json("r5-universe.json", {})
    recover_map = _load_recover_map()

    _restore_entered(state, trades)
    _restore_positions(state, ledger.read_json("positions.json", {}))
    _restore_r3(state, roster_file, recover_map)
    _restore_r5(state, universe_file)
    return state


def allow_state_public_ids(ledger, state):
    """Allow known public ids only for rewriting state.json."""
    for item in known_public_ids(state):
        ledger.allow_add(item)


def known_public_ids(state):
    found = set()
    if not isinstance(state, dict):
        return found
    r3 = state.get("r3")
    if isinstance(r3, dict):
        _collect_row_mints(r3.get("roster"), found)
        _collect_row_mints(r3.get("selected"), found)
        for mint in r3.get("filled") or []:
            if public_id(mint):
                found.add(mint)
        ranked = r3.get("ranked")
        if isinstance(ranked, dict):
            for mint in ranked:
                if public_id(mint):
                    found.add(mint)
    r5 = state.get("r5")
    if isinstance(r5, dict):
        _collect_row_mints(r5.get("tokens"), found)
    books = state.get("wallets")
    if isinstance(books, dict):
        for wallet, book in books.items():
            if wallet not in ("R1", "R2", "R3", "R4", "R5", "SOL") or not isinstance(book, dict):
                continue
            for mint in book.get("entered") or []:
                if public_id(mint):
                    found.add(mint)
            for pos in book.get("positions") or []:
                if not isinstance(pos, dict):
                    continue
                if public_id(pos.get("mint")):
                    found.add(pos["mint"])
                if public_id(pos.get("pool_id")):
                    found.add(pos["pool_id"])
    return found


def _collect_row_mints(rows, found):
    for row in rows or []:
        if isinstance(row, dict) and public_id(row.get("mint")):
            found.add(row["mint"])


def _load_recover_map():
    if not RECOVER_PATH.is_file():
        return {}
    try:
        raw = json.loads(RECOVER_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(raw, dict):
        return {}
    rows = []
    for row in raw.get("roster") or []:
        cleaned = _public_roster_row(row)
        if cleaned:
            rows.append(cleaned)
    return {"roster": rows}


def _public_roster_row(row):
    if not isinstance(row, dict):
        return None
    if any(key in _PRIVATE_PARENTS for key in row):
        return None
    mint = row.get("mint")
    if not public_id(mint):
        return None
    return {key: row.get(key) for key in _ROSTER_ROW_KEYS}


def _restore_entered(state, trades):
    books = state.get("wallets") or {}
    if not isinstance(books, dict):
        return
    for wallet, book in books.items():
        if wallet not in ("R1", "R2", "R3", "R4", "R5", "SOL") or not isinstance(book, dict):
            continue
        entered = list(book.get("entered") or [])
        if entered and all(public_id(mint) for mint in entered):
            continue
        buys = []
        seen = set()
        for row in trades:
            if not isinstance(row, dict):
                continue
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


def _restore_positions(state, positions_file):
    books = state.get("wallets") or {}
    rows = positions_file.get("positions") if isinstance(positions_file, dict) else None
    if not isinstance(books, dict) or not isinstance(rows, list):
        return
    by_wallet = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        wallet = row.get("wallet")
        if wallet not in ("R1", "R2", "R3", "R4", "R5", "SOL"):
            continue
        by_wallet.setdefault(wallet, []).append(row)
    for wallet, book in books.items():
        if not isinstance(book, dict):
            continue
        positions = book.get("positions") or []
        saved = by_wallet.get(wallet) or []
        for index, pos in enumerate(positions):
            if not isinstance(pos, dict):
                continue
            if index >= len(saved) or not isinstance(saved[index], dict):
                continue
            cand = saved[index]
            if not public_id(pos.get("mint")) and public_id(cand.get("mint")):
                if pos.get("symbol") == cand.get("symbol") or not pos.get("symbol"):
                    pos["mint"] = cand["mint"]
            if not public_id(pos.get("pool_id")) and public_id(cand.get("pool_id")):
                pos["pool_id"] = cand["pool_id"]


def _row_key(row):
    return tuple(row.get(key) for key in _ROSTER_MATCH)


def _restore_r3(state, roster_file, recover_map):
    st = state.get("r3")
    if not isinstance(st, dict):
        return
    roster = list(st.get("roster") or [])
    ranked_before = dict(st.get("ranked") or {})
    redacted_before = any(
        isinstance(row, dict) and not public_id(row.get("mint"))
        for row in roster
    )
    sources = []
    file_rows = roster_file.get("roster") if isinstance(roster_file, dict) else None
    if isinstance(file_rows, list):
        sources.append([cleaned for cleaned in (_public_roster_row(row) for row in file_rows) if cleaned])
    map_rows = recover_map.get("roster") if isinstance(recover_map, dict) else None
    if isinstance(map_rows, list):
        sources.append(map_rows)
    for index, row in enumerate(roster):
        if not isinstance(row, dict) or public_id(row.get("mint")):
            continue
        mint = _match_mint(row, index, sources)
        if mint:
            row["mint"] = mint
    st["roster"] = roster
    selected = list(st.get("selected") or [])
    for index, row in enumerate(selected):
        if isinstance(row, dict) and not public_id(row.get("mint")):
            mint = _match_mint(row, index, [roster] + sources)
            if mint:
                row["mint"] = mint
    st["selected"] = selected
    if ranked_before and not all(public_id(key) for key in ranked_before):
        st["ranked"] = {}
    filled = list(st.get("filled") or [])
    if filled and not all(public_id(mint) for mint in filled):
        st["filled"] = [mint for mint in filled if public_id(mint)]
    _resume_r3_if_redacted_stop(st, redacted_before, ranked_before)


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


def _resume_r3_if_redacted_stop(st, redacted_before, ranked_before):
    if st.get("phase") != "off":
        return
    if not redacted_before:
        return
    roster = st.get("roster") or []
    if not roster or not all(public_id(row.get("mint")) for row in roster if isinstance(row, dict)):
        return
    if st.get("selected") or st.get("filled"):
        return
    ranked_keys = list(ranked_before)
    if not ranked_keys or all(public_id(key) for key in ranked_keys):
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
