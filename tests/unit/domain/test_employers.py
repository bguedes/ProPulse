"""The careers hosts are derived from the registry, never written separately (ADR-0010)."""

from dataclasses import replace

import pytest

from propulse.domain.employers import (
    ATS_API_HOSTS,
    EMPTY_REGISTRY,
    AtsKind,
    Employer,
    EmployerRegistry,
    employer_hosts,
    entry_hash,
    permitted_hosts,
)

THALES = Employer(
    name="Thales",
    aliases=("Thales",),
    kind=AtsKind.PHENOM,
    sitemaps=(
        "https://careers.thalesgroup.com/fr/fr/sitemap_index.xml",
        "https://Careers.ThalesGroup.com/global/en/sitemap_index.xml",
    ),
)
ACCENTURE = Employer(
    name="Accenture",
    aliases=("Accenture",),
    kind=AtsKind.WORKDAY,
    host="accenture.wd103.myworkdayjobs.com",
    tenant="accenture",
    sites=("AccentureCareers",),
)


def test_the_three_public_ats_api_hosts() -> None:
    assert {"boards-api.greenhouse.io", "api.lever.co", "api.ashbyhq.com"} == ATS_API_HOSTS


def test_a_sitemap_entry_adds_its_sitemap_hosts_once_lower_cased() -> None:
    assert employer_hosts(THALES) == {"careers.thalesgroup.com"}


def test_a_workday_entry_adds_its_tenant_host() -> None:
    assert employer_hosts(ACCENTURE) == {"accenture.wd103.myworkdayjobs.com"}


@pytest.mark.parametrize("kind", [AtsKind.GREENHOUSE, AtsKind.LEVER, AtsKind.ASHBY])
def test_a_board_entry_adds_no_host(kind: AtsKind) -> None:
    acme = Employer(name="Acme", aliases=("Acme",), kind=kind, board="acme")

    assert employer_hosts(acme) == frozenset()
    assert permitted_hosts([acme]) == ATS_API_HOSTS


def test_the_permitted_hosts_are_the_registry_hosts_plus_the_api_hosts() -> None:
    registry = EmployerRegistry(employers=(THALES, ACCENTURE))

    assert registry.permitted_hosts == ATS_API_HOSTS | {
        "careers.thalesgroup.com",
        "accenture.wd103.myworkdayjobs.com",
    }


def test_an_empty_registry_permits_only_the_api_hosts() -> None:
    assert EMPTY_REGISTRY.employers == ()
    assert EMPTY_REGISTRY.permitted_hosts == ATS_API_HOSTS


def test_the_entry_hash_is_stable_and_changes_with_any_edit() -> None:
    assert entry_hash(THALES) == entry_hash(replace(THALES))
    assert entry_hash(THALES) != entry_hash(replace(THALES, aliases=("Thales", "Thales Group")))
    assert entry_hash(ACCENTURE) != entry_hash(replace(ACCENTURE, sites=("A", "B")))
