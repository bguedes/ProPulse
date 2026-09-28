"""Manual Offers: the canonical URL, the limits, deduplication and the audit entries."""

from collections.abc import Iterator
from uuid import UUID

import pytest

from propulse import observability
from propulse.domain.hashing import short_hash
from propulse.domain.offers import OfferAddOutcome
from propulse.pipeline.manual_offer import (
    CREATED_EVENT,
    DEDUPLICATED_EVENT,
    MAX_FIELD_LENGTH,
    MAX_TEXT_LENGTH,
    MAX_URL_LENGTH,
    ManualOfferService,
    canonical_url,
)
from propulse.ports.errors import OfferInputInvalid, OfferNotFound
from tests.fixtures.cv.fakes import RecordingSink
from tests.fixtures.offers import MemoryOffers

URL = "https://Jobs.Example.com/view/42/?utm_source=linkedin&ref=abc#apply"
TEXT = "We are hiring a Solution Architect.\n\nYou will design the data platform."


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
def service(repository: MemoryOffers) -> ManualOfferService:
    return ManualOfferService(repository)


def _add(service: ManualOfferService, **changes: str | None) -> OfferAddOutcome:
    fields: dict[str, str | None] = {
        "url": URL,
        "title": "Solution Architect",
        "company": "Example Corp",
        "location": "Paris",
        "text": TEXT,
    }
    fields.update(changes)
    return service.add(
        url=str(fields["url"]),
        title=str(fields["title"]),
        company=str(fields["company"]),
        location=fields["location"],
        text=str(fields["text"]),
    )


# --------------------------------------------------------------------------- canonical_url


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (URL, "https://jobs.example.com/view/42?ref=abc"),
        ("HTTP://EXAMPLE.COM/Path/", "http://example.com/Path"),
        ("https://example.com/", "https://example.com"),
        ("https://example.com", "https://example.com"),
        ("https://example.com?utm_medium=x&UTM_Campaign=y", "https://example.com"),
        ("https://example.com/a?id=1&utm_x=2&b=", "https://example.com/a?id=1&b="),
        ("https://example.com/a#frag?x=1", "https://example.com/a"),
        ("https://example.com?x=1/", "https://example.com?x=1/"),
        ("https://Example.COM:8443/a", "https://example.com:8443/a"),
        ("https://example.com/a@b?to=x@y", "https://example.com/a@b?to=x@y"),
        (
            "https://example.com/utm_path?keep=utm_value",
            "https://example.com/utm_path?keep=utm_value",
        ),
    ],
)
def test_the_canonical_url(url: str, expected: str) -> None:
    assert canonical_url(url) == expected


@pytest.mark.parametrize(
    "url",
    [
        "ftp://example.com/job",
        "javascript:alert(1)",
        "example.com/job",
        "https:///path",
        "https://",
        "https://exa mple.com",
        "https://example.com/\njob",
        "https://user:secret@example.com/job",
        "https://User@Example.COM:8443/a",
        "http://:8080/job",
        "https://:443",
        "",
    ],
)
def test_a_bad_url_is_invalid_input_naming_the_url(url: str) -> None:
    with pytest.raises(OfferInputInvalid) as raised:
        canonical_url(url)

    assert raised.value.field == "url"
    assert str(raised.value).startswith("url: ")


# --------------------------------------------------------------------------- the service


def test_a_new_offer_has_the_collected_shape(
    service: ManualOfferService, sink: RecordingSink
) -> None:
    outcome = _add(service)

    assert outcome.created
    offer = outcome.offer
    assert offer.source == "manual"
    assert offer.native_id == "https://jobs.example.com/view/42?ref=abc"
    assert offer.listing_url == URL
    assert offer.posted_date is None
    assert offer.snippet == "We are hiring a Solution Architect. You will design the data platform."
    assert offer.hydration == "pasted"
    assert offer.description == TEXT
    assert offer.display_no == 1


def test_creation_is_audited_with_the_text_hash_only(
    service: ManualOfferService, sink: RecordingSink
) -> None:
    offer = _add(service).offer

    [entry] = sink.by_event(CREATED_EVENT)
    assert entry.actor == "bruno"
    assert entry.component == "api"
    assert entry.offer_id == offer.id
    assert entry.input_hash == short_hash(TEXT)
    assert entry.payload == {"display_no": 1, "source": "manual"}
    assert "Solution Architect." not in sink.dumps()
    assert "design the data platform" not in sink.dumps()


def test_the_same_url_again_returns_the_existing_offer(
    service: ManualOfferService, sink: RecordingSink
) -> None:
    first = _add(service).offer

    again = _add(service, url="https://jobs.example.com/view/42?ref=abc", title="Other title")

    assert not again.created
    assert again.offer == first
    [entry] = sink.by_event(DEDUPLICATED_EVENT)
    assert (entry.offer_id, entry.actor, entry.status) == (first.id, "bruno", "deduplicated")


def test_the_same_job_under_another_url_is_found_by_fingerprint(
    service: ManualOfferService, repository: MemoryOffers
) -> None:
    first = _add(service).offer

    again = _add(service, url="https://careers.example.org/1", title="SOLUTION  architect")

    assert not again.created
    assert again.offer.id == first.id
    assert len(repository.offers) == 1


def test_a_native_id_match_wins_over_a_fingerprint_match(service: ManualOfferService) -> None:
    _add(service, url="https://example.com/a")
    second = _add(service, url="https://example.com/b", title="Data Architect").offer

    again = _add(service, url="https://example.com/b")  # URL B, fingerprint of Offer #1

    assert not again.created
    assert again.offer == second


def test_fields_are_stripped_and_an_empty_location_is_none(service: ManualOfferService) -> None:
    offer = _add(service, title="  Architect ", company=" Corp ", location="  ").offer

    assert (offer.title, offer.company, offer.location) == ("Architect", "Corp", None)


@pytest.mark.parametrize(
    ("changes", "field"),
    [
        ({"text": ""}, "text"),
        ({"text": " \n\t "}, "text"),
        ({"text": "x" * (MAX_TEXT_LENGTH + 1)}, "text"),
        ({"url": "ftp://example.com"}, "url"),
        ({"url": "https://example.com/" + "a" * MAX_URL_LENGTH}, "url"),
        ({"title": ""}, "title"),
        ({"title": "t" * (MAX_FIELD_LENGTH + 1)}, "title"),
        ({"company": "  "}, "company"),
        ({"company": "c" * (MAX_FIELD_LENGTH + 1)}, "company"),
        ({"location": "l" * (MAX_FIELD_LENGTH + 1)}, "location"),
    ],
)
def test_bad_input_names_the_field_and_stores_nothing(
    service: ManualOfferService,
    repository: MemoryOffers,
    sink: RecordingSink,
    changes: dict[str, str],
    field: str,
) -> None:
    with pytest.raises(OfferInputInvalid) as raised:
        _add(service, **changes)

    assert raised.value.field == field
    assert repository.offers == []
    assert sink.entries == []


def test_blank_text_says_it_must_not_be_blank(service: ManualOfferService) -> None:
    with pytest.raises(OfferInputInvalid, match="must not be blank") as raised:
        _add(service, text=" \n\t ")

    assert str(raised.value) == "text: must not be blank"


def test_the_limits_themselves_are_accepted(service: ManualOfferService) -> None:
    url = "https://example.com/" + "a" * (MAX_URL_LENGTH - len("https://example.com/"))

    outcome = _add(
        service,
        url=url,
        title="t" * MAX_FIELD_LENGTH,
        company="c" * MAX_FIELD_LENGTH,
        location="l" * MAX_FIELD_LENGTH,
        text="x" * MAX_TEXT_LENGTH,
    )

    assert outcome.created
    assert len(outcome.offer.snippet) == 280


def test_get_by_number_or_id_and_list_newest_first(service: ManualOfferService) -> None:
    first = _add(service).offer
    second = _add(service, url="https://example.com/2", title="Data Architect").offer

    assert service.get(1) == first
    assert service.get(second.id) == second
    assert [offer.display_no for offer in service.list()] == [2, 1]


@pytest.mark.parametrize("ref", [999, UUID(int=0)])
def test_an_unknown_offer_is_not_found(service: ManualOfferService, ref: UUID | int) -> None:
    with pytest.raises(OfferNotFound):
        service.get(ref)


def test_a_dream_change_on_an_offer_gone_since_its_lookup_is_not_found(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    offers = MemoryOffers()
    service = ManualOfferService(offers)
    service.add(url="https://e.com/1", title="T", company="C", location=None, text="Text.")
    monkeypatch.setattr(offers, "set_dream", lambda offer_id, is_dream: None)

    with pytest.raises(OfferNotFound):
        service.set_dream(1, True)
