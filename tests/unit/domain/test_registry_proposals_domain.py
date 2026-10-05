"""Story 8.6a's domain: slugs, the denylist, the board check, retries, keyed hashes, the merge."""

from datetime import timedelta
from uuid import UUID

import pytest

from propulse.config.careers import DEFAULT_DENYLIST, DEFAULT_DENYLIST_EXACT
from propulse.domain.employers import AtsKind, Employer, EmployerRegistry
from propulse.domain.registry_proposals import (
    BOARD_NAME_MISMATCH,
    DEFAULT_BACKOFF,
    MAX_BACKOFF,
    MAX_SLUGS,
    UNVERIFIED_SINGLE_MATCH,
    Declaration,
    DeclarationAction,
    Denylist,
    MatchedPosting,
    ProbeOutcome,
    Provenance,
    RetryCutoffs,
    StoredProbe,
    active_entries,
    backoff_delay,
    board_is_the_company,
    board_label,
    board_url,
    company_hash,
    derive_slugs,
    excluded_companies,
    is_denylisted,
    is_probeable,
    latest_rejections,
    merge_registry,
    offers_of,
    on_a_job_board,
    pending_probes,
    probe_due,
    probe_run_key,
    proposed_entry,
)
from tests.fixtures.registry import NOW, stamp

MATCH = MatchedPosting(
    UUID(int=1), "Solutions Architect", "Paris", "https://jobs.lever.co/m/1", 800
)
OTHER_MATCH = MatchedPosting(
    UUID(int=2), "Data Architect", "Paris", "https://jobs.lever.co/m/2", 700
)
CUTOFFS = RetryCutoffs(
    not_found_before=stamp(NOW - timedelta(days=30)),
    unreachable_before=stamp(NOW - timedelta(hours=6)),
)
DENYLIST = Denylist(DEFAULT_DENYLIST, DEFAULT_DENYLIST_EXACT)
SECRET = b"\x01" * 32


@pytest.mark.parametrize(
    ("company", "slugs"),
    [
        ("Mistral AI", ("mistralai", "mistral-ai")),
        ("Société Générale", ("societegenerale", "societe-generale")),
        ("Johnson & Johnson", ("johnsonjohnson", "johnson-johnson")),
        ("Boston Consulting Group (BCG)", ("bostonconsulting", "boston-consulting")),
        ("Datadog, Inc.", ("datadog",)),
        ("Dataiku SAS", ("dataiku",)),
        ("Capgemini France", ("capgemini",)),
        ("L'Oréal", ("loreal",)),
        ("L’Oréal Groupe", ("loreal",)),
        ("Hugging Face", ("huggingface", "hugging-face")),
        ("ÉLÉMENT", ("element",)),
        ("The Trade Desk", ("thetradedesk", "the-trade-desk")),
        ("  Adventure   Works ", ("adventureworks", "adventure-works")),
    ],
)
def test_slugs_are_derived_from_the_company_name_alone(
    company: str, slugs: tuple[str, ...]
) -> None:
    assert derive_slugs(company) == slugs


def test_the_first_token_alone_is_tried_only_for_a_one_token_name() -> None:
    assert "mistral" not in derive_slugs("Mistral AI")  # "Mistral" is someone else's board
    assert derive_slugs("Datadog") == ("datadog",)


def test_at_most_the_configured_number_of_slugs_and_never_more_than_two() -> None:
    assert derive_slugs("Mistral AI", 1) == ("mistralai",)
    assert len(derive_slugs("Mistral AI", 10)) == MAX_SLUGS
    assert derive_slugs("Mistral AI", 0) == ()


@pytest.mark.parametrize("company", ["AI", "X", "  ", "&&"])
def test_a_short_company_yields_no_slug(company: str) -> None:
    assert derive_slugs(company) == ()
    assert not is_probeable(company, DENYLIST)


@pytest.mark.parametrize(
    "company", ["Jobgether", "jobgether", "Randstad Digital", "Robert Half", "LinkedIn", "Talent"]
)
def test_a_denylisted_company_is_not_probeable(company: str) -> None:
    assert not is_probeable(company, DENYLIST)


def test_an_ambiguous_name_is_refused_only_whole() -> None:
    for name in ("Spring", "Turing", "Talent", "Malt", "spring"):
        assert is_denylisted(name, DENYLIST)
    for name in ("Spring Health", "Springfield Robotics", "Turing Labs", "Malt Whisky Co"):
        assert not is_denylisted(name, DENYLIST)
    assert is_denylisted("Welcome to the Jungle", DENYLIST)
    assert is_denylisted("Michael Page International", DENYLIST)
    assert not is_denylisted("Mistral AI", DENYLIST)
    assert is_probeable("Mistral AI", Denylist())


def test_a_named_board_must_carry_the_companys_name() -> None:
    assert board_is_the_company("Mistral AI", "Mistral AI", (MATCH,)) == (True, None)
    assert board_is_the_company("Mistral AI", "mistral ai SAS", (MATCH,)) == (True, None)
    assert board_is_the_company("Mistral AI", "Mistral Wind", (MATCH, OTHER_MATCH)) == (
        False,
        BOARD_NAME_MISMATCH,
    )


def test_an_unnamed_board_must_match_two_offers() -> None:
    assert board_is_the_company("Mistral AI", None, (MATCH,)) == (False, UNVERIFIED_SINGLE_MATCH)
    assert board_is_the_company("Mistral AI", None, (MATCH, MATCH)) == (
        False,
        UNVERIFIED_SINGLE_MATCH,
    )  # one offer twice is still one offer
    assert board_is_the_company("Mistral AI", None, (MATCH, OTHER_MATCH)) == (True, None)


def _probe(outcome: ProbeOutcome, at: str, matches: tuple[MatchedPosting, ...] = ()) -> StoredProbe:
    return StoredProbe(
        company="Mistral AI",
        company_key="mistral ai",
        kind=AtsKind.LEVER,
        slug="mistral",
        outcome=outcome,
        cause=None,
        matches=matches,
        run_key="0" * 16,
        id=UUID(int=7),
        probed_at=at,
    )


def test_a_board_never_probed_is_due() -> None:
    assert probe_due(None, CUTOFFS, stamp(NOW))


def test_a_not_found_waits_thirty_days() -> None:
    assert not probe_due(
        _probe(ProbeOutcome.NOT_FOUND, stamp(NOW - timedelta(days=29))), CUTOFFS, stamp(NOW)
    )
    assert probe_due(
        _probe(ProbeOutcome.NOT_FOUND, stamp(NOW - timedelta(days=31))), CUTOFFS, stamp(NOW)
    )


def test_an_unreachable_waits_the_retry_delay() -> None:
    recent = _probe(ProbeOutcome.UNREACHABLE, stamp(NOW - timedelta(hours=5)))
    assert not probe_due(recent, CUTOFFS, stamp(NOW))
    assert probe_due(
        _probe(ProbeOutcome.UNREACHABLE, stamp(NOW - timedelta(hours=7))), CUTOFFS, stamp(NOW)
    )


def test_a_board_without_match_waits_for_a_newer_digest_offer() -> None:
    probed = _probe(ProbeOutcome.BOARD_WITHOUT_MATCH, stamp(NOW - timedelta(days=60)))

    assert not probe_due(probed, CUTOFFS, stamp(NOW - timedelta(days=61)))
    assert probe_due(probed, CUTOFFS, stamp(NOW - timedelta(days=1)))


def test_a_proposed_board_is_never_probed_again() -> None:
    proposed = _probe(ProbeOutcome.PROPOSED, stamp(NOW - timedelta(days=365)), (MATCH,))

    assert not probe_due(proposed, CUTOFFS, stamp(NOW))


def test_a_back_off_honours_retry_after_up_to_a_week() -> None:
    assert backoff_delay(None) == DEFAULT_BACKOFF
    assert backoff_delay(120) == timedelta(seconds=120)
    assert backoff_delay(10**9) == MAX_BACKOFF
    assert backoff_delay(-5) == timedelta()


ENTRY = Employer(name="Mistral AI", aliases=("Mistral AI",), kind=AtsKind.LEVER, board="mistral")


def _declaration(
    action: DeclarationAction,
    number: int,
    entry: Employer | None = ENTRY,
    *,
    company: str = "Mistral AI",
    probe_id: UUID | None = None,
    entry_id: UUID | None = None,
) -> Declaration:
    return Declaration(
        action=action,
        provenance=Provenance.PROBE,
        company=company,
        entry=entry,
        probe_id=probe_id,
        entry_id=entry_id,
        id=UUID(int=number),
        decided_at=stamp(NOW + timedelta(minutes=number)),
    )


def test_an_accepted_entry_is_active_until_a_revocation_names_it() -> None:
    accepted = _declaration(DeclarationAction.ACCEPTED, 1)
    other = _declaration(DeclarationAction.ACCEPTED, 2)
    revoked = _declaration(DeclarationAction.REVOKED, 3, entry_id=accepted.id)

    assert active_entries([accepted, other]) == (accepted, other)
    assert active_entries([accepted, other, revoked]) == (other,)


def test_an_excluded_or_revoked_company_is_never_searched_again() -> None:
    accepted = _declaration(DeclarationAction.ACCEPTED, 1)
    revoked = _declaration(DeclarationAction.REVOKED, 2, entry_id=accepted.id)
    excluded = _declaration(DeclarationAction.EXCLUDED, 3, None, company="Litware SAS")

    assert excluded_companies([accepted]) == frozenset()
    assert excluded_companies([accepted, revoked, excluded]) == {"mistral ai", "litware sas"}


def test_a_decided_or_excluded_proposal_is_no_longer_pending() -> None:
    probe = _probe(ProbeOutcome.PROPOSED, stamp(NOW), (MATCH,))
    rejected = _declaration(DeclarationAction.REJECTED, 1, probe_id=probe.id)
    excluded = _declaration(DeclarationAction.EXCLUDED, 2, None)

    assert pending_probes([probe], []) == (probe,)
    assert pending_probes([probe], [rejected]) == ()
    assert pending_probes([probe], [excluded]) == ()
    assert pending_probes([_probe(ProbeOutcome.NOT_FOUND, stamp(NOW))], []) == ()
    assert latest_rejections([rejected]) == {"mistral ai": rejected.decided_at}


THALES_FILE = Employer(
    name="Thales",
    aliases=("Thales", "Mistral AI"),
    kind=AtsKind.PHENOM,
    sitemaps=("https://careers.thalesgroup.com/sitemap.xml",),
)


def test_the_merge_keeps_the_file_and_adds_the_active_accepted_entries() -> None:
    file = EmployerRegistry((Employer(name="Thales", aliases=("Thales",), kind=AtsKind.PHENOM),))
    accepted = _declaration(DeclarationAction.ACCEPTED, 1)

    merged = merge_registry(file, [accepted])

    assert merged.registry.employers == (*file.employers, ENTRY)
    assert merged.app_entries == (accepted,)
    assert merged.shadowed == ()
    assert merged.registry.employer_for("mistral ai") == ENTRY


def test_on_a_name_or_alias_collision_the_file_wins_and_the_entry_is_shadowed() -> None:
    accepted = _declaration(DeclarationAction.ACCEPTED, 1)

    merged = merge_registry(EmployerRegistry((THALES_FILE,)), [accepted])

    assert merged.registry.employers == (THALES_FILE,)
    assert merged.shadowed == (accepted,)


def test_an_accepted_entry_on_a_board_the_file_declares_is_shadowed() -> None:
    file_board = Employer(name="MAI", aliases=("MAI",), kind=AtsKind.LEVER, board="Mistral")
    accepted = _declaration(DeclarationAction.ACCEPTED, 1)

    merged = merge_registry(EmployerRegistry((file_board,)), [accepted])

    assert merged.shadowed == (accepted,)
    assert merged.app_entries == ()


def test_two_accepted_entries_for_one_company_keep_the_first() -> None:
    first = _declaration(DeclarationAction.ACCEPTED, 1)
    second = _declaration(DeclarationAction.ACCEPTED, 2)

    merged = merge_registry(EmployerRegistry(), [first, second])

    assert merged.app_entries == (first,)
    assert merged.shadowed == (second,)


def test_an_accepted_entry_on_a_job_board_is_never_merged() -> None:
    board = Employer(
        name="Jobs",
        aliases=("Jobs",),
        kind=AtsKind.GENERIC,
        sitemaps=("https://www.linkedin.com/jobs/sitemap.xml",),
    )

    assert on_a_job_board(board) == "linkedin.com"
    merged = merge_registry(
        EmployerRegistry(), [_declaration(DeclarationAction.ACCEPTED, 1, board)]
    )
    assert merged.registry.employers == ()


def test_a_proposed_entry_is_the_company_its_kind_and_its_slug() -> None:
    probe = _probe(ProbeOutcome.PROPOSED, stamp(NOW), (MATCH,))

    assert proposed_entry(probe) == Employer(
        name="Mistral AI", aliases=("Mistral AI",), kind=AtsKind.LEVER, board="mistral"
    )
    assert board_label(AtsKind.LEVER, "mistral") == "jobs.lever.co/mistral"
    assert board_url(AtsKind.GREENHOUSE, "acme") == "https://boards.greenhouse.io/acme"
    assert board_url(AtsKind.ASHBY, "acme") == "https://jobs.ashbyhq.com/acme"
    assert board_url(AtsKind.WORKDAY, "acme") is None


def test_an_entry_names_the_offers_of_its_company_however_spelled() -> None:
    companies = [(UUID(int=1), "MISTRAL AI"), (UUID(int=2), "Thales"), (UUID(int=3), "Mistral-AI")]

    assert offers_of(ENTRY, companies) == (UUID(int=1),)


def test_a_company_is_named_by_a_keyed_hash() -> None:
    assert company_hash("Mistral AI", SECRET) == company_hash("mistral  ai", SECRET)
    assert company_hash("Mistral AI", SECRET) != company_hash("Mistral AI", b"\x02" * 32)
    assert len(company_hash("Mistral AI", SECRET)) == 16
    key = probe_run_key(stamp(NOW))
    assert len(key) == 16
    assert all(char in "0123456789abcdef" for char in key)
