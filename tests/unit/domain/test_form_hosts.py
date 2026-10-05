"""The employer-ATS allowlist (story 6.2): exact form hosts, the Workday patterns, boards first."""

import ast
import inspect

import pytest

from propulse.domain import form_hosts
from propulse.domain.ats import AtsType, ats_of
from propulse.domain.employers import ATS_API_HOSTS
from propulse.domain.form_hosts import (
    FORM_FAMILIES,
    FORM_HOSTS,
    KNOWN_IDENTITY_HOSTS,
    FormHostVerdictKind,
    form_family_of,
    form_host_verdict,
    is_identity_host,
)
from propulse.domain.job_boards import JOB_BOARD_DOMAINS

WORKDAY_INSTANCES = (
    "acme.wd5.myworkdayjobs.com",
    "northwind-group.wd103.myworkdayjobs.com",
    "a1.wd1.myworkdayjobs.com",
    "wd3.myworkdaysite.com",
    "wd12.myworkdaysite.com",
)
LOOK_ALIKES = (
    "boards.greenhouse.io.evil.example",
    "evilgreenhouse.io",
    "greenhouse.io",
    "www.greenhouse.io",
    "boards-api.greenhouse.io",
    "api.greenhouse.io",
    "jobs-lever.co",
    "lever.co",
    "api.lever.co",
    "www.lever.co",
    "hire.lever.co",
    "api.ashbyhq.com",
    "www.ashbyhq.com",
    "ashbyhq.com",
    "api.smartrecruiters.com",
    "www.smartrecruiters.com",
    "careers.smartrecruiters.com",
    "x.wd5.myworkdayjobs.com.example",
    "wd5.myworkdayjobs.com",
    "acme.wd5.myworkdayjobs.co",
    "acme.wd5000.myworkdayjobs.com",
    "acme.wdx.myworkdayjobs.com",
    "a.b.wd5.myworkdayjobs.com",
    "acme_x.wd5.myworkdayjobs.com",
    "www.myworkday.com",
    "acme.myworkdaysite.com",
    "wd5.myworkdaysite.com.example",
    "join.com",
    "acme.join.com",
    "acme.jobs.personio.de",
    "acme.jobs.personio.com",
    "careers.thales.example",
    "jobs.example.com",
    "",
)


def _admitted(host: str, scheme: str = "https", port: int | None = None) -> bool:
    return form_host_verdict(scheme, host, port).kind is FormHostVerdictKind.ADMITTED


@pytest.mark.parametrize("host", [*FORM_HOSTS, *WORKDAY_INSTANCES])
def test_every_declared_form_host_and_workday_instance_is_admitted_over_https(host: str) -> None:
    assert _admitted(host)
    assert _admitted(host, port=443)


@pytest.mark.parametrize("host", LOOK_ALIKES)
def test_look_alikes_api_marketing_and_other_ats_hosts_are_refused(host: str) -> None:
    verdict = form_host_verdict("https", host, None)

    assert verdict.kind is FormHostVerdictKind.REFUSED
    assert verdict.job_board is None


@pytest.mark.parametrize(
    ("scheme", "port"),
    [("http", None), ("http", 80), ("https", 8443), ("https", 80), ("ftp", None)],
)
def test_only_https_on_the_default_port_is_admitted(scheme: str, port: int | None) -> None:
    assert not _admitted("boards.greenhouse.io", scheme, port)
    assert not _admitted("acme.wd5.myworkdayjobs.com", scheme, port)


@pytest.mark.parametrize(
    "host",
    ["Boards.Greenhouse.IO", "jobs.lever.co.", "ACME.WD5.MYWORKDAYJOBS.COM", " jobs.ashbyhq.com"],
)
def test_matching_is_case_folded_and_ignores_a_trailing_dot(host: str) -> None:
    assert _admitted(host)
    assert _admitted("boards.greenhouse.io", "HTTPS")


def test_the_families_are_exactly_adr_0008s_five() -> None:
    assert {
        AtsType.GREENHOUSE,
        AtsType.LEVER,
        AtsType.ASHBY,
        AtsType.SMARTRECRUITERS,
        AtsType.WORKDAY,
    } == FORM_FAMILIES
    assert {AtsType.JOIN, AtsType.PERSONIO, AtsType.UNKNOWN}.isdisjoint(FORM_FAMILIES)
    assert set(FORM_HOSTS.values()) | {AtsType.WORKDAY} == FORM_FAMILIES


@pytest.mark.parametrize("host", [*FORM_HOSTS, *WORKDAY_INSTANCES])
def test_every_allowlisted_host_is_its_family_according_to_the_ats_registry(host: str) -> None:
    family = form_family_of(host)

    assert family is not None
    assert ats_of(host) is family
    assert family in FORM_FAMILIES


def test_the_careers_fetchers_api_hosts_are_never_admitted() -> None:
    assert ATS_API_HOSTS  # the check is not vacuous
    assert not any(_admitted(host) for host in ATS_API_HOSTS)


@pytest.mark.parametrize("domain", JOB_BOARD_DOMAINS)
def test_every_job_board_is_refused_by_name_first(domain: str) -> None:
    for host in (domain, f"www.{domain}", f"jobs.{domain}"):
        verdict = form_host_verdict("https", host, None)
        assert verdict.kind is FormHostVerdictKind.JOB_BOARD
        assert verdict.job_board == domain
        assert not verdict.admitted


@pytest.mark.parametrize(
    ("host", "board"),
    [
        ("indeed.com.au", "indeed.com.au"),
        ("www.stepstone.de", "stepstone.de"),
        ("glassdoor.co.uk", "glassdoor.co.uk"),
    ],
)
def test_board_brands_under_a_country_domain_are_refused_by_name(host: str, board: str) -> None:
    verdict = form_host_verdict("https", host, None)

    assert (verdict.kind, verdict.job_board) == (FormHostVerdictKind.JOB_BOARD, board)


def test_a_job_board_is_named_whatever_the_scheme_or_port() -> None:
    verdict = form_host_verdict("http", "www.linkedin.com", 8080)

    assert (verdict.kind, verdict.job_board) == (FormHostVerdictKind.JOB_BOARD, "linkedin.com")


@pytest.mark.parametrize(
    "host",
    [
        *KNOWN_IDENTITY_HOSTS,
        "acme.okta.com",
        "acme.eu.auth0.com",
        "acme.onelogin.com",
        "acme.b2clogin.com",
        "acme.ciamlogin.com",
        "acme.auth.eu-west-1.amazoncognito.com",
        "auth.pingone.com",
        "sso.pingidentity.com",
        "Accounts.Google.com.",
    ],
)
def test_sign_in_providers_are_named_and_never_admitted(host: str) -> None:
    assert is_identity_host(host)
    assert not _admitted(host)


@pytest.mark.parametrize("host", ["boards.greenhouse.io", "google.com", "notokta.com", ""])
def test_other_hosts_are_not_sign_in_providers(host: str) -> None:
    assert not is_identity_host(host)


def test_the_verdict_takes_nothing_but_scheme_host_and_port_and_imports_no_io() -> None:
    assert list(inspect.signature(form_host_verdict).parameters) == ["scheme", "host", "port"]
    tree = ast.parse(inspect.getsource(form_hosts))
    imported = {
        node.module if isinstance(node, ast.ImportFrom) else alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import | ast.ImportFrom)
        for alias in node.names
    }
    standard = {"re", "collections.abc", "dataclasses", "enum", "typing"}
    assert {
        name for name in imported if name and not name.startswith("propulse.domain.")
    } <= standard
    assert "propulse.domain.employers" not in imported  # the registry is never read
    names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    assert names.isdisjoint({"open", "environ", "getenv"})
