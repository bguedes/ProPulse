"""Hydration (story 3.2): pasting an Offer's text, its apply URL, the audit and the re-queue."""

from collections.abc import Iterator
from uuid import UUID

import pytest

from propulse import observability
from propulse.domain.applications import ApplicationStatus
from propulse.domain.hashing import short_hash
from propulse.domain.offers import LINKEDIN_SOURCE, Offer, RawOffer
from propulse.pipeline.manual_offer import (
    DEDUPLICATED_EVENT,
    ENQUEUE_FAILED_EVENT,
    HYDRATED_EVENT,
    MAX_TEXT_LENGTH,
    MAX_URL_LENGTH,
    ManualOfferService,
)
from propulse.ports.errors import OfferInputInvalid, OfferNotFound
from tests.fixtures.cv.fakes import RecordingSink
from tests.fixtures.offers import MemoryOffers

TEXT = "PROPULSE-PASTED-POSTING-51a0: we are hiring a Solution Architect."
OTHER_TEXT = "PROPULSE-PASTED-POSTING-99c2: the same role, rewritten."
APPLY_URL = "https://Jobs.Example.com/apply/42/?utm_source=linkedin"


@pytest.fixture
def sink() -> Iterator[RecordingSink]:
    recording = RecordingSink()
    observability.configure(recording)
    yield recording
    observability.configure(None)


@pytest.fixture
def repository() -> MemoryOffers:
    return MemoryOffers()


@pytest.fixture
def queued() -> list[Offer]:
    return []


@pytest.fixture
def service(repository: MemoryOffers, queued: list[Offer]) -> ManualOfferService:
    return ManualOfferService(repository, on_created=queued.append, on_hydrated=queued.append)


def _digest_offer(repository: MemoryOffers) -> Offer:
    raw = RawOffer(
        source=LINKEDIN_SOURCE,
        native_id="4012345678",
        title="Solution Architect",
        company="Example Corp",
        location="Paris",
        listing_url="https://www.linkedin.com/jobs/view/4012345678",
        snippet="We are hiring.",
    )
    return repository.add(raw, hydration="snippet_only", description=None).offer


# ------------------------------------------------------------------------ hydrate


def test_hydrating_a_digest_offer_stores_the_text_and_the_url_as_given(
    service: ManualOfferService, repository: MemoryOffers, queued: list[Offer]
) -> None:
    offer = _digest_offer(repository)

    done = service.hydrate(offer.display_no, text=TEXT, apply_url=APPLY_URL)

    assert (done.previous, done.offer.hydration) == ("snippet_only", "pasted")
    assert done.offer.description == TEXT
    assert done.offer.apply_url == APPLY_URL  # stored as given, not canonicalised
    assert done.application_created
    assert repository.applications[offer.id].status is ApplicationStatus.IDENTIFIED
    assert queued == [done.offer]  # re-queued: its Score was made from the snippet


def test_hydration_is_audited_once_with_the_text_hash_only(
    service: ManualOfferService, repository: MemoryOffers, sink: RecordingSink
) -> None:
    offer = _digest_offer(repository)

    service.hydrate(offer.id, text=TEXT, apply_url=APPLY_URL)

    [entry] = sink.by_event(HYDRATED_EVENT)
    assert (entry.actor, entry.component, entry.status) == ("bruno", "api", "hydrated")
    assert entry.offer_id == offer.id
    assert entry.input_hash == short_hash(TEXT)
    assert entry.payload == {
        "display_no": offer.display_no,
        "previous_hydration": "snippet_only",
        "hydration": "pasted",
        "apply_url_set": True,
        "application_created": True,
    }
    assert "PROPULSE-PASTED-POSTING" not in sink.dumps()
    assert "Jobs.Example.com" not in sink.dumps()


@pytest.mark.parametrize("apply_url", [None, "", "   "])
def test_without_an_apply_url_it_stays_null(
    service: ManualOfferService,
    repository: MemoryOffers,
    sink: RecordingSink,
    apply_url: str | None,
) -> None:
    offer = _digest_offer(repository)

    done = service.hydrate(offer.id, text=TEXT, apply_url=apply_url)

    assert done.offer.apply_url is None
    assert done.offer.hydration == "pasted"
    [entry] = sink.by_event(HYDRATED_EVENT)
    assert entry.payload["apply_url_set"] is False


def test_rehydrating_replaces_the_text_and_keeps_the_application(
    service: ManualOfferService, repository: MemoryOffers, sink: RecordingSink
) -> None:
    offer = _digest_offer(repository)
    service.hydrate(offer.id, text=TEXT, apply_url=APPLY_URL)
    application = repository.applications[offer.id]

    again = service.hydrate(offer.id, text=OTHER_TEXT, apply_url=None)

    assert again.previous == "pasted"
    assert again.offer.description == OTHER_TEXT
    assert again.offer.apply_url == APPLY_URL
    assert not again.application_created
    assert repository.applications[offer.id] == application
    assert len(sink.by_event(HYDRATED_EVENT)) == 2  # one entry per hydration


def test_a_driven_offer_becomes_pasted(
    service: ManualOfferService, repository: MemoryOffers
) -> None:
    raw = RawOffer(
        source=LINKEDIN_SOURCE,
        native_id="1",
        title="T",
        company="C",
        listing_url="https://www.linkedin.com/jobs/view/1",
        snippet="s",
    )
    offer = repository.add(raw, hydration="driven", description=TEXT).offer

    done = service.hydrate(offer.id, text=OTHER_TEXT, apply_url=None)

    assert (done.previous, done.offer.hydration) == ("driven", "pasted")


@pytest.mark.parametrize(
    ("text", "apply_url", "field"),
    [
        ("", None, "text"),
        (" \n\t ", None, "text"),
        ("x" * (MAX_TEXT_LENGTH + 1), None, "text"),
        (TEXT, "ftp://example.com/1", "apply_url"),
        (TEXT, "https://user:secret@example.com/1", "apply_url"),
        (TEXT, "https://example.com/" + "a" * MAX_URL_LENGTH, "apply_url"),
        (TEXT, "https://exa mple.com/", "apply_url"),
        (TEXT, "not a url", "apply_url"),
    ],
    ids=[
        "empty",
        "blank",
        "too-long",
        "ftp",
        "credentials",
        "url-too-long",
        "whitespace",
        "not-a-url",
    ],
)
def test_bad_input_names_the_field_and_writes_nothing(
    service: ManualOfferService,
    repository: MemoryOffers,
    queued: list[Offer],
    sink: RecordingSink,
    text: str,
    apply_url: str | None,
    field: str,
) -> None:
    offer = _digest_offer(repository)

    with pytest.raises(OfferInputInvalid) as raised:
        service.hydrate(offer.id, text=text, apply_url=apply_url)

    assert raised.value.field == field
    assert str(raised.value).startswith(f"{field}: ")
    assert "secret" not in str(raised.value)
    assert repository.get(offer.id) == offer
    assert repository.applications == {}
    assert queued == []
    assert sink.by_event(HYDRATED_EVENT) == []


def test_the_text_limit_itself_is_accepted(
    service: ManualOfferService, repository: MemoryOffers
) -> None:
    offer = _digest_offer(repository)

    done = service.hydrate(offer.id, text="x" * MAX_TEXT_LENGTH, apply_url=None)

    assert done.offer.description is not None


@pytest.mark.parametrize("ref", [999, UUID(int=0)])
def test_an_unknown_offer_is_not_found(service: ManualOfferService, ref: UUID | int) -> None:
    with pytest.raises(OfferNotFound):
        service.hydrate(ref, text=TEXT, apply_url=None)


def test_an_offer_gone_since_its_lookup_is_not_found(
    repository: MemoryOffers, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = ManualOfferService(repository)
    offer = _digest_offer(repository)
    monkeypatch.setattr(repository, "hydrate", lambda *args, **kwargs: None)

    with pytest.raises(OfferNotFound):
        service.hydrate(offer.id, text=TEXT, apply_url=None)


def test_a_failing_requeue_is_emitted_and_never_reaches_the_caller(
    repository: MemoryOffers, sink: RecordingSink
) -> None:
    def refuse(offer: Offer) -> None:
        raise RuntimeError("queue closed")

    service = ManualOfferService(repository, on_hydrated=refuse)
    offer = _digest_offer(repository)

    done = service.hydrate(offer.id, text=TEXT, apply_url=None)

    assert done.offer.hydration == "pasted"
    [entry] = sink.by_event(ENQUEUE_FAILED_EVENT)
    assert entry.offer_id == offer.id


# ---------------------------------------------------------- an add over a digest Offer


def test_adding_the_same_job_hydrates_the_watchers_offer(
    service: ManualOfferService,
    repository: MemoryOffers,
    queued: list[Offer],
    sink: RecordingSink,
) -> None:
    offer = _digest_offer(repository)

    added = service.add(
        url=APPLY_URL,
        title="SOLUTION architect",
        company="Example Corp",
        location="Paris",
        text=TEXT,
    )

    assert not added.created
    assert added.hydrated
    assert added.offer.id == offer.id
    assert (added.offer.hydration, added.offer.description) == ("pasted", TEXT)
    assert added.offer.apply_url == APPLY_URL
    assert len(repository.offers) == 1
    assert repository.applications[offer.id].status is ApplicationStatus.IDENTIFIED
    assert queued == [added.offer]
    [entry] = sink.by_event(HYDRATED_EVENT)
    assert entry.payload["previous_hydration"] == "snippet_only"
    assert entry.payload["apply_url_set"] is True
    assert sink.by_event(DEDUPLICATED_EVENT) == []


def test_adding_the_same_job_over_a_hydrated_offer_is_a_plain_duplicate(
    service: ManualOfferService,
    repository: MemoryOffers,
    queued: list[Offer],
    sink: RecordingSink,
) -> None:
    offer = _digest_offer(repository)
    service.hydrate(offer.id, text=TEXT, apply_url=None)
    queued.clear()

    again = service.add(
        url=APPLY_URL,
        title="Solution Architect",
        company="Example Corp",
        location="Paris",
        text=OTHER_TEXT,
    )

    assert not again.created and not again.hydrated
    assert again.offer.description == TEXT
    assert again.offer.apply_url is None
    assert queued == []
    assert len(sink.by_event(DEDUPLICATED_EVENT)) == 1
    assert len(sink.by_event(HYDRATED_EVENT)) == 1  # the hydrate only


def test_a_new_manual_offer_gets_its_application_at_creation(
    service: ManualOfferService, repository: MemoryOffers
) -> None:
    added = service.add(
        url=APPLY_URL, title="Data Architect", company="Other", location=None, text=TEXT
    )

    assert added.created and added.application_created
    assert added.offer.apply_url is None
    assert repository.applications[added.offer.id].status is ApplicationStatus.IDENTIFIED


@pytest.mark.parametrize("padded", [f"  {APPLY_URL}\n", f"\t{APPLY_URL} "])
def test_an_apply_url_pasted_with_spaces_is_trimmed_not_refused(
    service: ManualOfferService, repository: MemoryOffers, padded: str
) -> None:
    offer = _digest_offer(repository)

    done = service.hydrate(offer.id, text=TEXT, apply_url=padded)

    assert done.offer.apply_url == APPLY_URL


def test_pasting_the_same_text_again_is_a_no_op(
    service: ManualOfferService,
    repository: MemoryOffers,
    queued: list[Offer],
    sink: RecordingSink,
) -> None:
    offer = _digest_offer(repository)
    first = service.hydrate(offer.id, text=TEXT, apply_url=APPLY_URL)
    queued.clear()

    for apply_url in (None, "", f" {APPLY_URL} "):
        again = service.hydrate(offer.id, text=TEXT, apply_url=apply_url)

        assert again.offer == first.offer
        assert (again.previous, again.application_created) == ("pasted", False)
    assert queued == []
    assert len(sink.by_event(HYDRATED_EVENT)) == 1


def test_the_same_text_with_a_new_apply_url_is_stored(
    service: ManualOfferService, repository: MemoryOffers, queued: list[Offer]
) -> None:
    offer = _digest_offer(repository)
    service.hydrate(offer.id, text=TEXT, apply_url=None)
    queued.clear()

    done = service.hydrate(offer.id, text=TEXT, apply_url=APPLY_URL)

    assert done.offer.apply_url == APPLY_URL
    assert len(queued) == 1
