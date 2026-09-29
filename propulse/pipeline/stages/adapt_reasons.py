"""The reasons an adaptation run gives when nothing new is stored (stories 3.4-3.6).

Each names the Offer's package page and, for a language rejection, the language detected; none
quotes a claim, a phrase, a keyword or any text of the CV. A rejection's reason speaks of the
last attempt: that is the one stored and shown.
"""

from typing import Final

from propulse.domain.scoring import language_name

MAX_ATTEMPTS: Final = 3


def _failed_checks(*, claims: bool, detected: str | None) -> str:
    """``the claim check``, ``the language check (written in English)``, or both."""
    parts = ["the claim check"] if claims or detected is None else []
    if detected is not None:
        parts.append(f"the language check (written in {language_name(detected)})")
    return " and ".join(parts)


def rejected_reason(
    display_no: int,
    page: str,
    *,
    earlier_pass: bool = False,
    claims: bool = True,
    detected: str | None = None,
) -> str:
    """The reason of a run whose attempts never passed both blocking gates: the page, no claim.

    Args:
        display_no: The Offer's number.
        page: Its package page.
        earlier_pass: A passed adaptation already exists under the same key (a forced rerun):
            it stays current, and the page shows it rather than the rejection.
        claims: The last attempt failed the claim check.
        detected: The language the last attempt was detected in, when it failed the language
            check; a code, never text of the CV.
    """
    checks = _failed_checks(claims=claims, detected=detected)
    last = f"after {MAX_ATTEMPTS} attempts, the last attempt failed {checks}"
    if earlier_pass:
        return (
            f"Offer #{display_no}'s forced rerun was not stored for export: {last}; the earlier "
            f"passed adaptation stays current: {page}"
        )
    shown = "the reasons are shown" if detected is not None else "the rejected claims are quoted"
    return f"Offer #{display_no}'s adapted CV cannot be exported: {last}; {shown} at {page}"


def flagged_kept_reason(display_no: int, page: str, *, tone: bool, keywords: bool) -> str:
    """The reason of a rerun still flagged over a clean adaptation: the page, no phrase.

    Args:
        display_no: The Offer's number.
        page: Its package page.
        tone: The kept attempt broke the tone rules.
        keywords: The kept attempt left matched keywords out of the CV's opening.
    """
    parts = ["broke the tone rules"] if tone else []
    if keywords:
        parts.append("left matched keywords out of the CV's opening")
    return (
        f"Offer #{display_no}'s rerun still {' and '.join(parts)} and was not stored; the "
        f"earlier clean adaptation stays current: {page}"
    )
