"""Resolution's pure rules (story 8.3b): alias match, title similarity, location, ranking."""

from uuid import UUID

import pytest

from propulse.domain.careers import NO_POSTING_URLS, IndexResult, IndexStatus, PostingRef
from propulse.domain.employers import AtsKind, Employer, EmployerRegistry
from propulse.domain.offers import Offer
from propulse.domain.resolution import (
    FLOOR_PER_MILLE,
    MAX_CANDIDATES,
    RESOLVE_STAGE,
    RESOLVE_VERSION,
    Candidate,
    ResolutionStatus,
    location_compatible,
    normalise_name,
    rank_candidates,
    resolution_input_hash,
    resolution_outcome,
    resolution_run_key,
    similarity_per_mille,
    title_similarity,
    title_tokens,
)
from propulse.domain.run_keys import stage_run_key

OFFER_ID = UUID("01920000-0000-7000-8000-000000000001")
THALES = Employer(
    name="Thales",
    aliases=("Thales", "Thales Group"),
    kind=AtsKind.PHENOM,
    sitemaps=("https://careers.thalesgroup.com/fr/fr/sitemap_index.xml",),
)
BCG = Employer(
    name="BCG",
    aliases=("Boston Consulting Group (BCG)",),
    kind=AtsKind.PHENOM,
    sitemaps=("https://careers.bcg.com/global/en/sitemap_index.xml",),
)
REGISTRY = EmployerRegistry((THALES, BCG))


def _offer(
    title: str = "Architecte IA H/F", company: str = "Thales", location: str | None = "Paris"
) -> Offer:
    return Offer(
        id=OFFER_ID,
        display_no=1,
        source="linkedin",
        native_id="123",
        title=title,
        company=company,
        location=location,
        listing_url="https://www.linkedin.com/jobs/view/123",
        snippet="text",
        fingerprint="0" * 16,
        hydration="snippet_only",
        first_seen_at="2026-10-02T06:00:00.000Z",
    )


def _posting(title: str, location: str | None = None, number: int = 1) -> PostingRef:
    return PostingRef(title, location, f"https://careers.thalesgroup.com/fr/fr/job/{number}/x")


# ---------------------------------------------------------------------------- aliases


@pytest.mark.parametrize(
    "company",
    ["Thales", "THALES", "  thales ", "Thales Group", "Thales  group", "Thales Group."],
)
def test_a_company_matches_an_alias_once_normalised(company: str) -> None:
    assert REGISTRY.employer_for(company) is THALES


def test_punctuation_is_dropped_from_an_alias() -> None:
    assert REGISTRY.employer_for("Boston Consulting Group BCG") is BCG
    assert normalise_name("Boston Consulting Group (BCG)") == "boston consulting group bcg"


@pytest.mark.parametrize("company", ["Databricks", "Thales Alenia", "", "   ", "()"])
def test_a_company_no_alias_matches_has_no_employer(company: str) -> None:
    assert REGISTRY.employer_for(company) is None


def test_an_empty_registry_matches_nothing() -> None:
    assert EmployerRegistry().employer_for("Thales") is None


# ---------------------------------------------------------------------------- titles


def test_stopwords_single_letters_and_accents_are_ignored() -> None:
    assert title_tokens("Architecte IA H/F") == {"architecte", "ia"}
    assert title_tokens("Ingénieur·e Données (CDI) - F/H/D") == {"ingenieur", "donnees"}
    assert title_tokens("Head of Data & AI") == {"head", "data", "ai"}


def test_the_matrix_title_is_a_perfect_match() -> None:
    assert title_similarity("Architecte IA H/F", "Architecte IA") == 1.0


def test_similarity_is_the_jaccard_index() -> None:
    assert title_similarity("Senior Data Architect", "Data Architect") == pytest.approx(2 / 3)
    assert title_similarity("Data Architect", "Sales Manager") == 0.0


def test_a_title_without_tokens_is_never_similar() -> None:
    assert title_similarity("H/F", "H/F") == 0.0


# ---------------------------------------------------------------------------- locations


@pytest.mark.parametrize(
    ("offer", "posting"),
    [
        (None, "Toulouse"),
        ("Paris", None),
        ("Paris", "Paris"),
        ("Paris, Île-de-France, France", "Paris"),
        ("Île-de-France", "Paris"),
        ("Paris", "Ville de Paris"),
        ("Remote", "Toulouse"),
        ("Toulouse (hybrid)", "Paris - remote"),
        ("France", "Toulouse"),
        ("Paris (On-site)", "Paris"),
        ("Paris", "2 Locations"),
    ],
)
def test_compatible_locations(offer: str | None, posting: str | None) -> None:
    assert location_compatible(offer, posting)


@pytest.mark.parametrize(
    ("offer", "posting"),
    [
        ("Paris", "Toulouse"),
        ("Paris, Île-de-France, France", "Toulouse, Occitanie, France"),
        ("Lyon (hybrid)", "Paris (on site)"),
    ],
)
def test_incompatible_locations(offer: str, posting: str) -> None:
    assert not location_compatible(offer, posting)


# ---------------------------------------------------------------------------- ranking


def test_match_found() -> None:
    url = "https://careers.thalesgroup.com/fr/fr/job/1/x"
    candidates = rank_candidates(_offer(), (_posting("Architecte IA"),))

    assert candidates == (Candidate(1, "Architecte IA", None, url, 1000),)


def test_a_location_mismatch_lowers_a_candidate_below_a_matching_one() -> None:
    title = "Senior Data Architect Cloud Platform Azure Lead"
    offer = _offer(title=title)
    mismatched = _posting(title, "Toulouse", 1)  # 1.0 x 0.6
    near = _posting(f"{title} Expert Principal Staff", "Paris", 2)  # 7 of 10: 0.7

    assert similarity_per_mille(offer, mismatched) == 600
    assert similarity_per_mille(offer, near) == 700
    ranked = rank_candidates(offer, (mismatched, near))

    assert [(c.rank, c.url, c.similarity) for c in ranked] == [
        (1, near.url, 700),
        (2, mismatched.url, 600),
    ]


def test_a_title_match_in_the_matrix_location_mismatch_is_kept_at_600() -> None:
    [candidate] = rank_candidates(_offer(), (_posting("Architecte IA", "Toulouse"),))

    assert candidate.similarity == 600
    assert candidate.location == "Toulouse"


def test_below_the_floor_nothing_is_kept() -> None:
    offer = _offer(title="Architecte Data Cloud Senior")
    weak = _posting("Architecte Sécurité Réseau")  # 1 shared of 6: 0.17

    assert rank_candidates(offer, (weak,)) == ()


def test_the_floor_is_inclusive() -> None:
    words = [f"word{n:02d}" for n in range(1, 22)]
    offer = _offer(title=" ".join(words[:9]))
    at_floor = _posting(" ".join(words[:20]), None, 1)  # 9 of 20: 0.45
    under = _posting(" ".join(words), None, 2)  # 9 of 21: 0.43

    assert FLOOR_PER_MILLE == 450
    assert similarity_per_mille(offer, at_floor) == 450
    assert [c.url for c in rank_candidates(offer, (at_floor, under))] == [at_floor.url]


def test_at_most_three_candidates_best_first_ties_in_index_order() -> None:
    postings = tuple(_posting("Architecte IA", None, n) for n in range(1, 6))

    ranked = rank_candidates(_offer(), postings)

    assert len(ranked) == MAX_CANDIDATES
    assert [c.rank for c in ranked] == [1, 2, 3]
    assert [c.url for c in ranked] == [p.url for p in postings[:3]]


# ---------------------------------------------------------------------------- outcome


def _index(status: IndexStatus, cause: str | None = None) -> IndexResult:
    return IndexResult("Thales", (), status, cause)


def test_candidates_win_over_a_failing_source() -> None:
    candidate = Candidate(1, "Architecte IA", None, "https://x/job/1", 1000)

    status, cause = resolution_outcome(_index(IndexStatus.UNREACHABLE, "http_error"), (candidate,))

    assert (status, cause) == (ResolutionStatus.CANDIDATES_FOUND, "http_error")


@pytest.mark.parametrize("index_status", [IndexStatus.UNREACHABLE, IndexStatus.UNPARSEABLE])
def test_an_unreachable_employer_without_candidates(index_status: IndexStatus) -> None:
    status, cause = resolution_outcome(_index(index_status, "network_error"), ())

    assert (status, cause) == (ResolutionStatus.EMPLOYER_UNREACHABLE, "network_error")


@pytest.mark.parametrize(
    ("index_status", "index_cause"),
    [(IndexStatus.OK, None), (IndexStatus.EMPTY, NO_POSTING_URLS)],
)
def test_not_found_on_the_employer_site(index_status: IndexStatus, index_cause: str | None) -> None:
    status, cause = resolution_outcome(_index(index_status, index_cause), ())

    assert status is ResolutionStatus.NOT_FOUND_ON_EMPLOYER_SITE
    assert cause == index_cause


# ---------------------------------------------------------------------------- run key


def test_the_run_key_is_the_stage_key_of_company_title_and_location() -> None:
    offer = _offer()

    assert resolution_run_key(offer) == stage_run_key(
        RESOLVE_STAGE, OFFER_ID, resolution_input_hash(offer), RESOLVE_VERSION
    )
    assert resolution_run_key(offer) == resolution_run_key(_offer())
    assert resolution_run_key(offer) != resolution_run_key(_offer(location=None))
    assert resolution_run_key(offer) != resolution_run_key(_offer(title="Architecte Data"))


# ---------------------------------------------------------------------------- review fixes


def test_an_accent_stripped_company_matches_an_accented_alias() -> None:
    societe = Employer(
        name="SG",
        aliases=("Société Générale",),
        kind=AtsKind.PHENOM,
        sitemaps=("https://careers.societegenerale.com/sitemap.xml",),
    )

    assert EmployerRegistry((societe,)).employer_for("Societe Generale") is societe
    assert normalise_name("Société Générale") == "societe generale"


def test_a_similarity_just_under_the_floor_is_not_rounded_past_it() -> None:
    words = [f"word{n:02d}" for n in range(1, 13)]
    # 3 of 4 shared, x 0.6 for the location: exactly 0.45, kept
    exact = _offer(title=" ".join(words[:3]), location="Paris")
    kept = _posting(" ".join(words[:4]), "Toulouse", 1)
    assert [c.similarity for c in rank_candidates(exact, (kept,))] == [450]
    # 1349 / 3000 = 0.44967, which rounds to 450 per mille but is under the floor
    title_only = _offer(title=" ".join(f"t{n:03d}" for n in range(1349)))
    under = _posting(" ".join(f"t{n:03d}" for n in range(3000)))

    assert similarity_per_mille(title_only, under) == 450
    assert rank_candidates(title_only, (under,)) == ()


@pytest.mark.parametrize("remote", ["Télétravail", "teletravail", "Paris (télétravail partiel)"])
def test_teletravail_is_a_remote_marker(remote: str) -> None:
    assert location_compatible(remote, "Toulouse")
    assert location_compatible("Toulouse", remote)
