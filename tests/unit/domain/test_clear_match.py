"""Story 9.3: the one rule by which a clear match confirms itself, at each threshold's boundary."""

from fractions import Fraction
from uuid import UUID

import pytest

from propulse.domain.clear_match import (
    ClearMatchRule,
    ContentSupport,
    LocationVerdict,
    clear_match,
    location_verdict,
)
from propulse.domain.offers import Offer
from propulse.domain.posting_match import (
    REASON_OF,
    Decision,
    DecisionActor,
    MatchReason,
    NewMatchDecision,
)
from propulse.domain.postings import (
    PostingRead,
    ReadStatus,
    publication_day,
    read_ok,
    read_unparseable,
    read_unreachable,
)
from propulse.domain.resolution import Candidate, location_known

AT = "2026-10-05T06:00:00.000Z"
URL = "https://boards.greenhouse.io/acme/jobs/1"
RUNNER_URL = "https://boards.greenhouse.io/acme/jobs/2"
WORDS = tuple(f"w{index:02d}" for index in range(1, 21))
"""Twenty distinct title tokens: a title of N of them is N/20 similar to the Offer's."""
RULE = ClearMatchRule()
SNIPPET = "Acme builds retrieval platforms with Python and Docker."
OK = read_ok(URL, "Acme builds retrieval platforms in Python and Docker for clients.", URL)


def _offer(
    location: str | None = "Paris",
    title: str = " ".join(WORDS),
    snippet: str = SNIPPET,
) -> Offer:
    return Offer(
        id=UUID("01920000-0000-7000-8000-0000000000aa"),
        display_no=7,
        source="linkedin",
        native_id="7",
        title=title,
        company="Acme",
        location=location,
        listing_url="https://www.linkedin.com/jobs/view/7",
        snippet=snippet,
        fingerprint="0" * 16,
        hydration="snippet_only",
        first_seen_at=AT,
    )


def _title(shared: int) -> str:
    """A title sharing its first ``shared`` tokens with the Offer's, and nothing else."""
    return " ".join(WORDS[:shared])


def _candidate(
    rank: int = 1, shared: int = 20, location: str | None = "Paris, France", url: str = URL
) -> Candidate:
    return Candidate(rank, _title(shared), location, url, round(shared / 20 * 1000))


# ------------------------------------------------------------------------------ similarity


def test_a_top_candidate_at_the_threshold_confirms_itself() -> None:
    verdict = clear_match((_candidate(shared=17),), _offer(), OK, RULE)  # 17/20 = 0.85

    assert verdict.clear is True
    assert (verdict.similarity, verdict.margin, verdict.location) == (
        850,
        None,
        LocationVerdict.COMPATIBLE,
    )


def test_a_top_candidate_below_the_threshold_waits() -> None:
    verdict = clear_match((_candidate(shared=16),), _offer(), OK, RULE)  # 0.80

    assert verdict.clear is False
    assert verdict.similarity == 800


def test_the_similarity_is_compared_exactly_never_rounded() -> None:
    # 2/3 rounds to 667 per mille, above 0.6667; exactly, it is below.
    offer = _offer(title="w01 w02 w03")
    rule = ClearMatchRule(similarity=Fraction(6667, 10000))

    verdict = clear_match((_candidate(shared=2),), offer, OK, rule)

    assert verdict.similarity == 667
    assert verdict.clear is False


def test_the_setting_is_read_as_written() -> None:
    assert ClearMatchRule.of(0.85, 0.2) == ClearMatchRule(Fraction(17, 20), Fraction(1, 5))


# ---------------------------------------------------------------------------------- margin


def test_a_runner_up_exactly_the_margin_below_still_lets_it_confirm() -> None:
    candidates = (_candidate(), _candidate(2, shared=16, url=RUNNER_URL))  # 1.00 and 0.80

    verdict = clear_match(candidates, _offer(), OK, RULE)

    assert verdict.clear is True
    assert verdict.margin == 200


def test_a_close_runner_up_makes_it_wait() -> None:
    candidates = (_candidate(), _candidate(2, shared=17, url=RUNNER_URL))  # 1.00 and 0.85

    verdict = clear_match(candidates, _offer(), OK, RULE)

    assert verdict.clear is False
    assert verdict.margin == 150


def test_the_top_is_the_lowest_rank_whatever_the_order_given() -> None:
    candidates = (_candidate(2, shared=16, url=RUNNER_URL), _candidate())

    assert clear_match(candidates, _offer(), OK, RULE).clear is True


def test_the_runner_up_is_measured_with_its_location_penalty() -> None:
    # 0.90 in Lyon is 0.54 once penalised: the margin over 1.00 is 0.46.
    runner_up = _candidate(2, shared=18, location="Lyon", url=RUNNER_URL)

    verdict = clear_match((_candidate(), runner_up), _offer(), OK, RULE)

    assert verdict.clear is True
    assert verdict.margin == 460


def test_no_candidate_confirms_nothing() -> None:
    verdict = clear_match((), _offer(), OK, RULE)

    assert verdict.clear is False
    assert verdict.location is LocationVerdict.UNKNOWN


# -------------------------------------------------------------------------------- location


@pytest.mark.parametrize(
    ("offer", "posting"),
    [
        (None, "Paris, France"),
        ("Paris", None),
        ("France", "Paris"),
        ("Paris", "Hybrid"),
        ("Paris", "3 Locations"),
        ("Paris", ""),
    ],
    ids=["offer-missing", "posting-missing", "offer-vague", "posting-vague", "several", "blank"],
)
def test_an_unknown_location_makes_it_wait(offer: str | None, posting: str | None) -> None:
    verdict = clear_match((_candidate(location=posting),), _offer(offer), OK, RULE)

    assert verdict.location is LocationVerdict.UNKNOWN
    assert verdict.clear is False


def test_a_discordant_location_makes_it_wait() -> None:
    verdict = clear_match((_candidate(location="Lyon"),), _offer("Paris"), OK, RULE)

    assert verdict.location is LocationVerdict.DISCORDANT
    assert verdict.clear is False


@pytest.mark.parametrize(
    ("offer", "posting"),
    [
        ("Paris", "Paris, France"),
        ("Île-de-France", "Paris"),
        ("Paris (Hybrid)", "Paris La Défense"),
        ("Remote", "Remote"),
        ("Remote France", "Télétravail, France"),
    ],
)
def test_known_compatible_locations_let_it_confirm(offer: str, posting: str) -> None:
    assert location_verdict(offer, posting) is LocationVerdict.COMPATIBLE


@pytest.mark.parametrize(
    ("offer", "posting", "verdict"),
    [
        ("Remote", "Paris", LocationVerdict.UNKNOWN),
        ("Paris", "Remote - France", LocationVerdict.UNKNOWN),
        ("Remote", "Remote France", LocationVerdict.UNKNOWN),
        ("Remote – US", "Remote France", LocationVerdict.DISCORDANT),
    ],
    ids=["remote-vs-city", "city-vs-remote", "one-qualified", "two-regions"],
)
def test_a_remote_location_agrees_only_with_a_remote_one_of_its_region(
    offer: str, posting: str, verdict: LocationVerdict
) -> None:
    assert location_verdict(offer, posting) is verdict
    assert clear_match((_candidate(location=posting),), _offer(offer), OK, RULE).clear is False


def test_a_location_is_known_when_it_names_a_place_or_remote() -> None:
    assert location_known("Paris") is True
    assert location_known("Télétravail") is True
    assert location_known("France") is False
    assert location_known(None) is False


# ------------------------------------------------------------------------------------ read


@pytest.mark.parametrize(
    "read",
    [
        None,
        read_unreachable(URL, "network_error"),
        read_unparseable(URL, "no_job_posting"),
        read_ok(URL, "   ", URL),
        PostingRead(URL, ReadStatus.OK, description="Text.", apply_url=None),
    ],
    ids=["no-read", "unreachable", "unparseable", "empty", "no-apply-url"],
)
def test_without_a_successful_read_nothing_confirms_itself(read: PostingRead | None) -> None:
    verdict = clear_match((_candidate(),), _offer(), read, RULE)

    assert verdict.read_ok is False
    assert verdict.clear is False


# ------------------------------------------------------------------------------------ veto


@pytest.mark.parametrize(
    ("offer", "posting"),
    [
        ("Senior Data Architect", "Data Architect"),
        ("Data Architect CDD", "Data Architect CDI"),
        ("Data Architect 2", "Data Architect 3"),
        ("Data Architect II", "Data Architect III"),
        ("Data Architect Part-Time", "Data Architect"),
        ("Data Architect Lead", "Data Architect"),
        ("Data Architect", "Data Architect Stagiaire"),
    ],
    ids=["senior", "contract", "arabic-level", "roman-level", "part-time", "lead", "intern"],
)
def test_a_seniority_contract_or_level_difference_vetoes_it(offer: str, posting: str) -> None:
    verdict = clear_match(
        (Candidate(1, posting, "Paris", URL, 900),),
        _offer(title=offer),
        OK,
        ClearMatchRule(similarity=Fraction(1, 2)),
    )

    assert verdict.vetoed is True
    assert verdict.clear is False


def test_the_same_markers_on_both_sides_are_no_veto() -> None:
    title = "Senior Data Architect II CDI H/F/X"

    verdict = clear_match(
        (Candidate(1, "Senior Data Architect II (CDI)", "Paris", URL, 1000),),
        _offer(title=title),
        OK,
        RULE,
    )

    assert verdict.vetoed is False
    assert verdict.clear is True


def test_a_long_title_at_six_of_seven_confirms_unless_the_seventh_word_is_a_veto() -> None:
    offer = _offer(title="Cloud Data Platform Solutions Architect GenAI Europe")
    shared = "Cloud Data Platform Solutions Architect GenAI"  # 6 of 7: 0.857

    assert clear_match((Candidate(1, shared, "Paris", URL, 857),), offer, OK, RULE).clear is True
    vetoed = _offer(title=f"{shared} Senior")
    verdict = clear_match((Candidate(1, shared, "Paris", URL, 857),), vetoed, OK, RULE)
    assert (verdict.similarity, verdict.vetoed, verdict.clear) == (857, True, False)


# --------------------------------------------------------------------------------- content


def test_a_snippet_the_description_does_not_hold_makes_it_wait() -> None:
    read = read_ok(URL, "Accounting role: ledgers, invoices, suppliers.", URL)

    verdict = clear_match((_candidate(),), _offer(), read, RULE)

    assert verdict.support is ContentSupport.MISMATCH
    assert verdict.clear is False


def test_a_snippet_the_description_holds_supports_it() -> None:
    verdict = clear_match((_candidate(),), _offer(), OK, RULE)

    assert verdict.support is ContentSupport.SNIPPET


@pytest.mark.parametrize(
    ("published", "support"),
    [
        ("2026-09-05", ContentSupport.DATE),
        ("2026-11-04T12:00:00Z", ContentSupport.DATE),
        ("2026-09-04", ContentSupport.NONE),
        (None, ContentSupport.NONE),
    ],
    ids=["30-days-before", "30-days-after", "31-days-before", "no-date"],
)
def test_a_thin_snippet_needs_a_publication_day_near_the_first_sighting(
    published: str | None, support: ContentSupport
) -> None:
    read = read_ok(URL, "Any text at all.", URL, published)
    offer = _offer(snippet="We are hiring.")

    verdict = clear_match((_candidate(),), offer, read, RULE)

    assert verdict.support is support
    assert verdict.clear is (support is ContentSupport.DATE)


def test_a_lone_candidate_without_any_signal_never_confirms_itself() -> None:
    read = read_ok(URL, "Any text at all.", URL)

    verdict = clear_match((_candidate(),), _offer(snippet="Acme"), read, RULE)

    assert verdict.margin is None
    assert verdict.clear is False


@pytest.mark.parametrize(
    ("value", "day"),
    [
        ("2026-09-20", "2026-09-20"),
        ("2026-09-20T10:00:00-04:00", "2026-09-20"),
        (1758326400000, "2025-09-20"),
        ("yesterday", None),
        ("2026-02-30", None),
        (True, None),
        (None, None),
    ],
)
def test_a_publication_day_is_read_from_iso_text_or_milliseconds(
    value: object, day: str | None
) -> None:
    assert publication_day(value) == day


# ------------------------------------------------------------------------------- decisions


@pytest.mark.parametrize(
    ("reason", "decision", "actor"),
    [
        (MatchReason.CLEAR_MATCH, Decision.CONFIRMED, "bruno"),
        (MatchReason.CLEAR_MATCH, Decision.REJECTED, "system"),
        (MatchReason.OVERRIDES_CLEAR_MATCH, Decision.REJECTED, "system"),
        (MatchReason.OVERRIDES_CLEAR_MATCH, Decision.CONFIRMED, "bruno"),
    ],
)
def test_a_reason_goes_with_its_one_decision_and_actor(
    reason: MatchReason, decision: Decision, actor: DecisionActor
) -> None:
    with pytest.raises(ValueError, match="goes with"):
        NewMatchDecision(UUID(int=1), URL, 1, "a" * 16, decision, actor, reason=reason)


def test_each_reason_s_own_decision_is_accepted() -> None:
    for reason, (decision, actor) in REASON_OF.items():
        made = NewMatchDecision(UUID(int=1), URL, 1, "a" * 16, decision, actor, reason=reason)
        assert made.reason is reason
