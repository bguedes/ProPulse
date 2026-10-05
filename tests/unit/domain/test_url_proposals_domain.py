"""Story 8.6b: the entry a pasted apply URL proposes, derived from the URL alone."""

from uuid import UUID

import pytest

from propulse.domain.employers import AtsKind, Employer, EmployerRegistry
from propulse.domain.ids import uuid7
from propulse.domain.registry_proposals import (
    Declaration,
    DeclarationAction,
    Provenance,
    merge_registry,
)
from propulse.domain.url_proposals import (
    MAX_SITEMAPS,
    UrlProposal,
    accepted_hosts,
    board_from_url,
    propose_from_url,
    reversed_decision,
    usable_sitemaps,
    with_recorded_sitemaps,
)
from propulse.domain.url_targets import UrlRefusal, UrlRefused

ACCENTURE_URL = (
    "https://accenture.wd103.myworkdayjobs.com/en-US/AccentureCareers/job/Paris/"
    "Solution-Architect_R00261234"
)
AVANADE_URL = (
    "https://avanade.wd1.myworkdayjobs.com/Avanade_Careers/job/Paris-France/AI-Architect_JR12345"
)
TOTAL_URL = "https://jobs.totalenergies.com/fr_FR/careers/JobDetail/Architecte-Solution/71234"
HERMES_URL = (
    "https://fa-etvl-saasfaprod1.fa.ocs.oraclecloud.com/hcmUI/CandidateExperience/fr/sites/"
    "CX_1/job/12345"
)
THALES = Employer(
    name="Thales",
    aliases=("Thales", "Thales Group"),
    kind=AtsKind.PHENOM,
    sitemaps=("https://careers.thalesgroup.com/fr/fr/sitemap_index.xml",),
)
REGISTRY = EmployerRegistry((THALES,))


def _accepted(entry: Employer, at: str = "2026-10-05T09:00:00.000Z") -> Declaration:
    return Declaration(
        action=DeclarationAction.ACCEPTED,
        provenance=Provenance.URL,
        company=entry.name,
        entry=entry,
        id=uuid7(),
        decided_at=at,
    )


# ------------------------------------------------------------------------- the proposal


def test_the_proposal_is_named_after_the_offers_company() -> None:
    proposal = propose_from_url(f"  {ACCENTURE_URL} ", "  Accenture   France ", REGISTRY)

    assert isinstance(proposal, UrlProposal)
    assert proposal.url == ACCENTURE_URL
    assert proposal.entry == Employer(
        name="Accenture France",
        aliases=("Accenture France",),
        kind=AtsKind.WORKDAY,
        host="accenture.wd103.myworkdayjobs.com",
        tenant="accenture",
        sites=("AccentureCareers",),
    )


def test_a_generic_proposal_declares_its_host_and_no_sitemap_yet() -> None:
    proposal = propose_from_url(TOTAL_URL, "TotalEnergies", REGISTRY)

    assert isinstance(proposal, UrlProposal)
    assert proposal.entry == Employer(
        name="TotalEnergies",
        aliases=("TotalEnergies",),
        kind=AtsKind.GENERIC,
        host="jobs.totalenergies.com",
    )


@pytest.mark.parametrize(
    ("url", "company"),
    [
        (TOTAL_URL, "Thales Group"),  # the company is declared, on another site
        ("https://careers.thalesgroup.com/fr/fr/job/123", "Thalès Avionics"),  # the host is
    ],
)
def test_a_declared_company_or_host_proposes_nothing(url: str, company: str) -> None:
    refused = propose_from_url(url, company, REGISTRY)

    assert refused == UrlRefused(UrlRefusal.DECLARED, url.split("/")[2])


def test_an_offer_without_a_company_proposes_nothing() -> None:
    refused = propose_from_url(TOTAL_URL, " - ", REGISTRY)

    assert isinstance(refused, UrlRefused) and refused.reason is UrlRefusal.NO_COMPANY


def test_a_board_url_proposes_its_board_unless_declared() -> None:
    url = "https://jobs.ashbyhq.com/mistral/9f1b2c3d"
    declared = EmployerRegistry(
        (Employer(name="Mistral", aliases=("Mistral",), kind=AtsKind.ASHBY, board="mistral"),)
    )

    proposal = board_from_url(url, "Mistral AI", REGISTRY)

    assert proposal is not None
    assert proposal.entry == Employer(
        name="Mistral AI", aliases=("Mistral AI",), kind=AtsKind.ASHBY, board="mistral"
    )
    assert board_from_url(url, "Mistral AI", declared) is None
    assert board_from_url(TOTAL_URL, "TotalEnergies", REGISTRY) is None  # not a board


# ---------------------------------------------------------------------- recorded sitemaps


def test_only_https_sitemaps_on_the_entrys_own_host_are_kept() -> None:
    host = "jobs.totalenergies.com"
    listed = [
        f"https://{host}/sitemap.xml",
        f"https://{host}/sitemap.xml",
        f"http://{host}/plain.xml",
        "https://cdn.example.net/sitemap.xml",
        f"https://{host}/s.xml#frag",
        f"https://{host}:8443/s.xml",
        f"https://{host}/jobs-sitemap.xml",
    ]

    assert usable_sitemaps(host, listed) == (
        f"https://{host}/sitemap.xml",
        f"https://{host}/jobs-sitemap.xml",
    )
    many = [f"https://{host}/s{n}.xml" for n in range(MAX_SITEMAPS + 5)]
    assert len(usable_sitemaps(host, many)) == MAX_SITEMAPS


def test_a_generic_entry_reads_its_latest_recorded_sitemaps() -> None:
    generic = _accepted(
        Employer(
            name="TotalEnergies",
            aliases=("TotalEnergies",),
            kind=AtsKind.GENERIC,
            host="jobs.totalenergies.com",
        )
    )
    workday = _accepted(
        Employer(
            name="Accenture",
            aliases=("Accenture",),
            kind=AtsKind.WORKDAY,
            host="accenture.wd103.myworkdayjobs.com",
            tenant="accenture",
            sites=("AccentureCareers",),
        )
    )
    recorded = {
        generic.id: (
            "https://jobs.totalenergies.com/sitemap.xml",
            "https://elsewhere.example/sitemap.xml",
        ),
        workday.id: ("https://accenture.wd103.myworkdayjobs.com/sitemap.xml",),
    }

    merged = with_recorded_sitemaps((generic, workday), recorded)

    assert merged[0].entry is not None
    assert merged[0].entry.sitemaps == ("https://jobs.totalenergies.com/sitemap.xml",)
    assert merged[1] == workday  # a Workday entry reads its sites, not robots.txt's sitemaps
    assert with_recorded_sitemaps((generic,), {}) == (generic,)


def test_the_accepted_hosts_since_a_day_are_listed_for_the_checklist() -> None:
    older = _accepted(
        Employer(name="Old", aliases=("Old",), kind=AtsKind.GENERIC, host="careers.old.example"),
        "2026-09-01T00:00:00.000Z",
    )
    board = _accepted(
        Employer(name="Board", aliases=("Board",), kind=AtsKind.LEVER, board="board"),
        "2026-10-05T10:00:00.000Z",
    )
    newer = _accepted(
        Employer(name="New", aliases=("New",), kind=AtsKind.GENERIC, host="careers.new.example"),
        "2026-10-05T11:00:00.000Z",
    )
    revoked_entry = _accepted(
        Employer(name="Gone", aliases=("Gone",), kind=AtsKind.GENERIC, host="careers.gone.example"),
        "2026-10-05T12:00:00.000Z",
    )
    revocation = Declaration(
        action=DeclarationAction.REVOKED,
        provenance=Provenance.URL,
        company="Gone",
        entry=revoked_entry.entry,
        entry_id=revoked_entry.id,
        id=uuid7(),
        decided_at="2026-10-05T13:00:00.000Z",
    )
    rows = (older, board, newer, revoked_entry, revocation)

    listed = accepted_hosts(rows, since="2026-10-03")

    assert [(row.host, row.employer, row.revoked_at) for row in listed] == [
        ("careers.new.example", "New", None),
        ("careers.gone.example", "Gone", "2026-10-05T13:00:00.000Z"),  # accepted and revoked
    ]
    assert [row.host for row in accepted_hosts(rows)] == [
        "careers.old.example",
        "careers.new.example",
        "careers.gone.example",
    ]


def test_an_accepted_entry_on_a_file_entrys_host_is_shadowed() -> None:
    same_host = _accepted(
        Employer(
            name="Thales Avionics",
            aliases=("Thales Avionics",),
            kind=AtsKind.GENERIC,
            host="careers.thalesgroup.com",
        )
    )

    merged = merge_registry(REGISTRY, (same_host,))

    assert merged.registry == REGISTRY
    assert merged.shadowed == (same_host,)
    assert UUID(int=0) != same_host.id


def test_a_unicode_url_is_proposed_with_its_ascii_host_and_url() -> None:
    proposal = propose_from_url(
        "https://société-générale.fr/offres/42", "Société Générale", REGISTRY
    )

    assert isinstance(proposal, UrlProposal)
    assert proposal.url == "https://xn--socit-gnrale-eebbcb.fr/offres/42"
    assert proposal.entry.host == "xn--socit-gnrale-eebbcb.fr"
    assert usable_sitemaps(
        "société-générale.fr", ("https://xn--socit-gnrale-eebbcb.fr/sitemap.xml",)
    ) == ("https://xn--socit-gnrale-eebbcb.fr/sitemap.xml",)


def test_a_shared_workday_host_already_declared_proposes_nothing() -> None:
    declared = EmployerRegistry(
        (
            Employer(
                name="Hermès",
                aliases=("Hermès",),
                kind=AtsKind.WORKDAY,
                host="wd3.myworkdaysite.com",
                tenant="hermes",
                sites=("Hermes_Careers",),
            ),
        )
    )
    url = "https://wd3.myworkdaysite.com/recruiting/acme/External/job/Paris/X_1"

    assert isinstance(propose_from_url(url, "Acme", EmployerRegistry()), UrlProposal)
    refused = propose_from_url(url, "Acme", declared)
    assert isinstance(refused, UrlRefused) and refused.reason is UrlRefusal.DECLARED


def _decision(action: DeclarationAction, company: str, at: str) -> Declaration:
    return Declaration(
        action=action,
        provenance=Provenance.PROBE,
        company=company,
        entry=None
        if action is DeclarationAction.EXCLUDED
        else Employer(name=company, aliases=(company,), kind=AtsKind.LEVER, board="x"),
        id=uuid7(),
        decided_at=at,
    )


def test_declaring_again_names_the_exclusion_or_revocation_it_reverses() -> None:
    excluded = _decision(DeclarationAction.EXCLUDED, "Acme", "2026-10-01")
    accepted = _decision(DeclarationAction.ACCEPTED, "Acme", "2026-10-02")
    revoked = _decision(DeclarationAction.REVOKED, "Acme", "2026-10-03")

    assert reversed_decision((excluded,), "ACME") == "excluded"
    assert reversed_decision((excluded, accepted), "Acme") is None
    assert reversed_decision((excluded, accepted, revoked), "Acme") == "revoked"
    assert reversed_decision((), "Acme") is None
