"""Log-only shadow status for a parsed mint.

SPD-148 records raw authority and extension fields. It does not assign
score weights, and it does not apply a transfer-fee reject threshold.
The Token-2022 extension class list was never frozen, so any observed
extension keeps the shadow status off ``pass``.

``pass`` means both authorities are revoked and the mint has no
extensions. ``flagged`` means an authority is set or an extension is
present. ``unknown`` means a field could not be read. Unknown is never
a pass.
"""

from __future__ import annotations

from dataclasses import dataclass

from .layout import MintView


@dataclass(frozen=True)
class Shadow:
    mint_authority: str
    freeze_authority: str
    extensions: tuple[str, ...]
    extension_ids: tuple[int, ...]
    unlisted_extensions: tuple[str, ...]
    transfer_fee_bps: int | None
    shadow_status: str


def score_view(view: MintView) -> Shadow:
    """Return raw fields and a shadow status. No composite score."""
    if view.mint_authority not in ("revoked", "set") or view.freeze_authority not in ("revoked", "set"):
        status = "unknown"
    elif (
        view.mint_authority != "revoked"
        or view.freeze_authority != "revoked"
        or view.extensions
        or view.unlisted_extensions
    ):
        status = "flagged"
    else:
        status = "pass"
    return Shadow(
        mint_authority=view.mint_authority,
        freeze_authority=view.freeze_authority,
        extensions=view.extensions,
        extension_ids=view.extension_ids,
        unlisted_extensions=view.unlisted_extensions,
        transfer_fee_bps=view.transfer_fee_bps,
        shadow_status=status,
    )
