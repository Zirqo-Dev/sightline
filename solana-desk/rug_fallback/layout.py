"""Parse a Solana mint account from raw ``getAccountInfo`` bytes.

Legacy SPL Token mints are 82 bytes. A Token-2022 mint with extensions
is zero-padded from byte 82 to byte 165, then an account-type byte,
then TLV entries. Authority pubkeys are read only to build the
jsonParsed shape expected by the repo's existing on-chain authority
parser. They are not returned.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass

TOKEN_PROGRAM = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
TOKEN_2022_PROGRAM = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"

MINT_LEN = 82
ACCOUNT_TYPE_OFFSET = 165
TLV_OFFSET = 166
ACCOUNT_TYPE_MINT = 1
MULTISIG_LEN = 355

EXT_TRANSFER_FEE = 1
EXT_MINT_CLOSE_AUTHORITY = 3
EXT_DEFAULT_ACCOUNT_STATE = 6
EXT_NON_TRANSFERABLE = 9
EXT_PERMANENT_DELEGATE = 12
EXT_TRANSFER_HOOK = 14
EXT_PAUSABLE = 26

# Inspected mint extensions. Any other type, including a future id, is unlisted.
LISTED_EXTENSIONS = frozenset({
    EXT_TRANSFER_FEE,
    EXT_DEFAULT_ACCOUNT_STATE,
    EXT_PERMANENT_DELEGATE,
    EXT_TRANSFER_HOOK,
})

TRANSFER_FEE_LEN = 108
DEFAULT_STATE_LEN = 1
PERMANENT_DELEGATE_LEN = 32
TRANSFER_HOOK_LEN = 64

STATE_INITIALIZED = 1
STATE_FROZEN = 2

EXT_NAMES = {
    EXT_TRANSFER_FEE: "transfer_fee_config",
    EXT_MINT_CLOSE_AUTHORITY: "mint_close_authority",
    EXT_DEFAULT_ACCOUNT_STATE: "default_account_state",
    EXT_NON_TRANSFERABLE: "non_transferable",
    EXT_PERMANENT_DELEGATE: "permanent_delegate",
    EXT_TRANSFER_HOOK: "transfer_hook",
    EXT_PAUSABLE: "pausable",
}


class LayoutError(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class MintView:
    program: str
    mint_authority: str
    freeze_authority: str
    extensions: tuple[str, ...]
    extension_ids: tuple[int, ...]
    unlisted_extensions: tuple[str, ...]
    permanent_delegate: bool
    transfer_hook: bool
    default_account_state: str | None
    transfer_fee_bps: int | None
    transfer_fee_authority: str


def program_class(owner: str) -> str:
    if owner == TOKEN_PROGRAM:
        return "token"
    if owner == TOKEN_2022_PROGRAM:
        return "token2022"
    raise LayoutError("wrong_owner")


def parse_mint_account(data: bytes, owner: str) -> MintView:
    """Return authority and extension flags. Pubkeys stay inside this function."""
    program = program_class(owner)
    if not isinstance(data, (bytes, bytearray)):
        raise LayoutError("malformed")
    raw = bytes(data)
    if len(raw) < MINT_LEN or len(raw) == MULTISIG_LEN:
        raise LayoutError("malformed")
    mint_set = _coption_set(raw, 0)
    if raw[45] == 0:
        raise LayoutError("uninitialized")
    if raw[45] != 1:
        raise LayoutError("malformed")
    freeze_set = _coption_set(raw, 46)
    authorities = _existing_authority_status(mint_set, freeze_set)
    mint_authority = authorities["mint_authority"]
    freeze_authority = authorities["freeze_authority"]

    extensions: list[str] = []
    extension_ids: list[int] = []
    unlisted: list[str] = []
    permanent_delegate = False
    transfer_hook = False
    default_state = None
    fee_bps = None
    fee_authority = "absent"

    if len(raw) == MINT_LEN:
        return MintView(
            program=program,
            mint_authority=mint_authority,
            freeze_authority=freeze_authority,
            extensions=(),
            extension_ids=(),
            unlisted_extensions=(),
            permanent_delegate=False,
            transfer_hook=False,
            default_account_state=None,
            transfer_fee_bps=None,
            transfer_fee_authority="absent",
        )

    if program != "token2022":
        raise LayoutError("malformed")
    if len(raw) < TLV_OFFSET:
        raise LayoutError("malformed")
    if raw[MINT_LEN:ACCOUNT_TYPE_OFFSET] != bytes(ACCOUNT_TYPE_OFFSET - MINT_LEN):
        raise LayoutError("malformed")
    if raw[ACCOUNT_TYPE_OFFSET] != ACCOUNT_TYPE_MINT:
        raise LayoutError("malformed")

    for ext_type, payload in _walk_tlv(raw[TLV_OFFSET:]):
        name = EXT_NAMES.get(ext_type, "unlisted")
        if ext_type not in extension_ids:
            extension_ids.append(ext_type)
        if name not in extensions:
            extensions.append(name)
        if ext_type not in LISTED_EXTENSIONS and name not in unlisted:
            unlisted.append(name)
        if ext_type == EXT_PERMANENT_DELEGATE:
            _expect_len(payload, PERMANENT_DELEGATE_LEN)
            permanent_delegate = permanent_delegate or _nonzero(payload)
        elif ext_type == EXT_TRANSFER_HOOK:
            _expect_len(payload, TRANSFER_HOOK_LEN)
            # Authority at 0..32 can install a hook later. Program id at 32..64
            # is the hook that runs on transfer. Either one is active risk.
            transfer_hook = transfer_hook or _nonzero(payload[0:32]) or _nonzero(payload[32:64])
        elif ext_type == EXT_DEFAULT_ACCOUNT_STATE:
            _expect_len(payload, DEFAULT_STATE_LEN)
            state = payload[0]
            if state == STATE_FROZEN:
                default_state = "frozen"
            elif state == STATE_INITIALIZED:
                if default_state != "frozen":
                    default_state = "initialized"
            else:
                raise LayoutError("malformed")
        elif ext_type == EXT_TRANSFER_FEE:
            _expect_len(payload, TRANSFER_FEE_LEN)
            fee_authority = "set" if _nonzero(payload[0:32]) else "revoked"
            fee_bps = _fee_bps(payload)

    return MintView(
        program=program,
        mint_authority=mint_authority,
        freeze_authority=freeze_authority,
        extensions=tuple(extensions),
        extension_ids=tuple(extension_ids),
        unlisted_extensions=tuple(unlisted),
        permanent_delegate=permanent_delegate,
        transfer_hook=transfer_hook,
        default_account_state=default_state,
        transfer_fee_bps=fee_bps,
        transfer_fee_authority=fee_authority,
    )


def _coption_set(raw: bytes, offset: int) -> bool:
    tag = int.from_bytes(raw[offset:offset + 4], "little")
    if tag == 0:
        return False
    if tag == 1:
        return True
    raise LayoutError("malformed")


def _existing_authority_status(mint_set: bool, freeze_set: bool) -> dict:
    """Ask the repo's on-chain authority parser. Pubkeys are not included.

    ``scripts/g8_authorities.authority_status`` is the on-chain parser.
    It delegates set/revoked/unknown to ``desk.v2log.authority_status``.
    A truthy placeholder stands in for a set authority. The real key is
    not passed on.
    """
    info = {
        "mintAuthority": "set" if mint_set else None,
        "freezeAuthority": "set" if freeze_set else None,
    }
    result = {"value": {"data": {"parsed": {"info": info}}}}
    return _onchain_authority_status(result)


def _onchain_authority_status(result: dict) -> dict:
    try:
        from g8_authorities import authority_status
    except ImportError:
        scripts = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "scripts"))
        if scripts not in sys.path:
            sys.path.append(scripts)
        from g8_authorities import authority_status
    return authority_status(result)


def _nonzero(blob: bytes) -> bool:
    return any(blob)


def _expect_len(payload: bytes, size: int) -> None:
    if len(payload) != size:
        raise LayoutError("malformed")


def _fee_bps(payload: bytes) -> int:
    # TransferFeeConfig: two authorities (32+32), withheld u64 (8),
    # then older and newer TransferFee (18 bytes each).
    # TransferFee: epoch u64, maximum_fee u64, basis points u16.
    older = int.from_bytes(payload[72 + 16:72 + 18], "little")
    newer = int.from_bytes(payload[90 + 16:90 + 18], "little")
    return max(older, newer)


def _walk_tlv(tlv: bytes):
    offset = 0
    end = len(tlv)
    while offset < end:
        if offset + 4 > end:
            # Trailing bytes shorter than a header must be zero padding.
            if any(tlv[offset:]):
                raise LayoutError("malformed")
            return
        ext_type = int.from_bytes(tlv[offset:offset + 2], "little")
        length = int.from_bytes(tlv[offset + 2:offset + 4], "little")
        if ext_type == 0:
            if any(tlv[offset + 4:]):
                raise LayoutError("malformed")
            return
        start = offset + 4
        stop = start + length
        if stop > end:
            raise LayoutError("malformed")
        yield ext_type, tlv[start:stop]
        offset = stop
