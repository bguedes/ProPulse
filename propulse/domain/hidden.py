"""Hidden Offers (quick fix QF-1): left out of every list, never deleted, and reversible.

An Offer is hidden by a ``hidden`` marker and shown again by a later ``unhidden`` one; the
latest marker wins. Markers are append-only. The only reason today is :data:`DIGEST_CHROME`:
the Offer's title and company are both lines of a digest's own layout. A hidden Offer is still
found by its id or number (the detail, its deep link) and carries ``is_hidden``; it cannot be
hydrated nor generated for until it is unhidden.
"""

from dataclasses import dataclass
from typing import Final, Literal
from uuid import UUID

type HiddenAction = Literal["hidden", "unhidden"]
HIDDEN: Final[HiddenAction] = "hidden"
UNHIDDEN: Final[HiddenAction] = "unhidden"
DIGEST_CHROME: Final = "digest_chrome"
"""The ``reason`` of a marker on an Offer whose title and company are digest chrome."""
CHROME_SWEEP_KEY: Final = "maintenance.qf1_digest_chrome_sweep"
"""The ``settings`` key the boot sweep writes once it has run: it never runs again."""


@dataclass(frozen=True)
class NumberedOffer:
    """An Offer named by its id and the number Bruno sees.

    Attributes:
        offer_id: Its id.
        display_no: Its number.
    """

    offer_id: UUID
    display_no: int


HiddenOffer = NumberedOffer
"""An Offer the boot sweep hid."""


@dataclass(frozen=True)
class ChromeSweep:
    """What the one-time boot sweep did.

    Attributes:
        hidden: The Offers it hid: title and company both chrome, collected from a digest,
            still a snippet, with no Application, adaptation or package.
        suspects: The Offers it left visible for Bruno to look at: one chrome field and one
            real one, or both chrome but protected by its hydration, origin or work done.
    """

    hidden: tuple[HiddenOffer, ...]
    suspects: tuple[NumberedOffer, ...]
