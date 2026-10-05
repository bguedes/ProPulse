"""The one-time boot sweep of stored digest chrome, and its one audit entry (quick fix QF-1).

The composition root calls :func:`sweep_chrome_once` right after retention, with the store's
``sweep_digest_chrome`` bound to its sessions. The sweep runs once per store: once it has run,
it answers ``None`` and nothing is recorded again. A sweep that hid or suspected anything
records one ``store.digest_chrome_hidden`` entry: the hidden Offers by id and number, and the
suspects (one chrome field and one real one, or protected) by id and number, so Bruno can look
at them. A failure is recorded as ``store.digest_chrome_hide_failed`` (its type only), never
raised: the app still serves and the next boot retries.
"""

from collections.abc import Callable
from typing import Final

from propulse import observability
from propulse.domain.components import Component
from propulse.domain.hidden import ChromeSweep

CHROME_HIDDEN_EVENT: Final = "store.digest_chrome_hidden"
CHROME_HIDE_FAILED_EVENT: Final = "store.digest_chrome_hide_failed"


def sweep_chrome_once(sweep: Callable[[], ChromeSweep | None]) -> None:
    """Run ``sweep`` and record what it did; never raises.

    Args:
        sweep: Hides the stored chrome Offers, once per store; ``None`` once it has run.
    """
    try:
        done = sweep()
    except Exception as err:  # the sweep must never stop the app from serving
        observability.emit(
            CHROME_HIDE_FAILED_EVENT,
            component=Component.STORE,
            level="error",
            payload=observability.describe_error(err),
        )
        return
    if done is None or not (done.hidden or done.suspects):
        return
    observability.emit(
        CHROME_HIDDEN_EVENT,
        component=Component.STORE,
        level="warning" if done.suspects else "info",
        status="hidden",
        payload={
            "count": len(done.hidden),
            "offer_ids": [str(item.offer_id) for item in done.hidden],
            "display_nos": [item.display_no for item in done.hidden],
            "suspect_ids": [str(item.offer_id) for item in done.suspects],
            "suspect_display_nos": [item.display_no for item in done.suspects],
        },
    )
