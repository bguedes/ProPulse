"""The one resolver of an Offer's field list (story 6.4): observed wins, never merged (AD-7).

:meth:`FieldLists.resolve` answers every caller that decides an Offer's list: the Brief, the
Offer detail, the answers stage and its cache key, the answer book and Copy Package. A caller
resolves once per request and passes the result down, so the parts of one answer never see two
lists. It returns the latest observed list stored for the form the Offer's apply URL leads to
(:func:`propulse.domain.form_keys.form_key`), else the list anticipated from the URL string
(:func:`propulse.domain.ats.anticipate`); never a blend of the two. It never opens a browser and
never fetches: an observed list exists only after Bruno asked for a read
(:mod:`propulse.pipeline.field_reading`).

With an observed list come its **aliases**: the earlier labels of its open questions, by the
form control (``reference``) earlier reads of the same form named, so an answer or an edit
written under a label a re-read moved stays attached to its question.

A store that cannot be read falls back to the anticipated list, marked ``fallback`` so the
panel says so: the failure is recorded as ``offer.field_list_failed`` (``field_anticipator``,
a warning, the error's class only), and the caller never fails because of it. This module is the
only place in the pipeline and the API that calls ``anticipate``.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Final

from propulse import observability
from propulse.domain.ats import AtsTarget, FieldKind, anticipate
from propulse.domain.components import Component
from propulse.domain.form_keys import form_key
from propulse.domain.offers import Offer
from propulse.ports.observed_forms import ObservedFormRepository

FAILED_EVENT: Final = "offer.field_list_failed"


@dataclass(frozen=True)
class ResolvedList:
    """An Offer's field list, and the earlier labels of its questions.

    Attributes:
        target: The list: observed, or anticipated (``fallback`` when standing in).
        aliases: Each earlier label of a current open question, mapped to its current label.
    """

    target: AtsTarget
    aliases: Mapping[str, str] = field(default_factory=dict)


def aliases_of(current: AtsTarget, earlier: Sequence[AtsTarget]) -> dict[str, str]:
    """The earlier labels of ``current``'s open questions, matched by their control reference."""
    now = {
        f.reference: f.label
        for f in current.fields
        if f.kind is FieldKind.OPEN_QUESTION and f.reference
    }
    labels = set(now.values())
    found: dict[str, str] = {}
    for target in earlier:
        for item in target.fields:
            renamed = now.get(item.reference or "")
            if renamed is not None and item.label != renamed and item.label not in labels:
                found[item.label] = renamed
    return found


class FieldLists:
    """Resolves an Offer's field list: the observed one when stored, else the anticipated one."""

    def __init__(self, observed: ObservedFormRepository | None = None) -> None:
        """Wire the resolver.

        Args:
            observed: The stored observed lists; without it, every list is anticipated.
        """
        self._observed = observed

    def current(self, offer: Offer) -> AtsTarget:
        """The Offer's field list (:meth:`resolve`'s target)."""
        return self.resolve(offer).target

    def resolve(self, offer: Offer) -> ResolvedList:
        """The Offer's field list and its aliases; never raises for a store failure."""
        anticipated = anticipate(offer.apply_url or offer.listing_url)
        key = form_key(offer.apply_url) if self._observed is not None else None
        if self._observed is None or key is None:
            return ResolvedList(anticipated)
        try:
            history = self._observed.history(key)
        except Exception as err:  # the anticipated list still answers, marked; only the type
            observability.emit(
                FAILED_EVENT,
                component=Component.FIELD_ANTICIPATOR,
                level="warning",
                offer_id=offer.id,
                status="failed",
                payload=observability.describe_error(err),
            )
            return ResolvedList(anticipated.model_copy(update={"fallback": True}))
        if not history:
            return ResolvedList(anticipated)
        latest = history[-1]
        return ResolvedList(latest, aliases_of(latest, history[:-1]))


ANTICIPATED: Final = FieldLists()
"""The resolver with no store: every list anticipated (a seam's default, never production)."""
