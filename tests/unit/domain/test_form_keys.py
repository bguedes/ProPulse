"""The form key and the readability of an apply URL (story 6.4): per family, and the refusals."""

import pytest

from propulse.domain.ats import AtsType
from propulse.domain.form_keys import (
    FormKey,
    FormReadability,
    UnreadableReason,
    form_key,
    form_readability,
)


@pytest.mark.parametrize(
    ("url", "key"),
    [
        (
            "https://boards.greenhouse.io/acme/jobs/4012?gh_src=mail#app",
            FormKey(AtsType.GREENHOUSE, "acme", "jobs/4012"),
        ),
        (
            "HTTPS://Job-Boards.EU.Greenhouse.io/Acme/jobs/4012/",
            FormKey(AtsType.GREENHOUSE, "acme", "jobs/4012"),
        ),
        (
            "https://boards.greenhouse.io/embed/job_app?for=acme&token=4012&b=x",
            FormKey(AtsType.GREENHOUSE, "acme", "jobs/4012"),
        ),
        (
            "https://jobs.lever.co/acme/5a1b-22c3/apply?lever-source=x",
            FormKey(AtsType.LEVER, "acme", "5a1b-22c3"),
        ),
        ("https://jobs.eu.lever.co/acme/5a1b-22c3", FormKey(AtsType.LEVER, "acme", "5a1b-22c3")),
        (
            "https://jobs.ashbyhq.com/acme/77e0-ab/application",
            FormKey(AtsType.ASHBY, "acme", "77e0-ab"),
        ),
        (
            "https://jobs.smartrecruiters.com/AcmeGroup/743999-senior-architect",
            FormKey(AtsType.SMARTRECRUITERS, "acmegroup", "743999"),
        ),
        (
            "https://acme.wd3.myworkdayjobs.com/en-US/Careers/job/Paris/Architect_JR12/apply",
            FormKey(AtsType.WORKDAY, "acme", "Careers/job/Paris/Architect_JR12"),
        ),
        (
            "https://acme.wd3.myworkdayjobs.com/Careers/job/Paris/Architect_JR12/applyManually",
            FormKey(AtsType.WORKDAY, "acme", "Careers/job/Paris/Architect_JR12"),
        ),
        (
            "https://wd3.myworkdaysite.com/en-US/recruiting/acme/Careers/job/Paris/Architect_JR12",
            FormKey(AtsType.WORKDAY, "acme", "Careers/job/Paris/Architect_JR12"),
        ),
    ],
)
def test_each_family_keys_its_form(url: str, key: FormKey) -> None:
    assert form_key(url) == key


def test_two_urls_of_one_form_share_their_key() -> None:
    first = form_key("https://jobs.lever.co/acme/5a1b?source=mail")
    assert first == form_key("https://jobs.lever.co/acme/5a1b/apply/")
    assert first is not None
    assert first.hash == form_key("https://jobs.lever.co/acme/5a1b").hash  # type: ignore[union-attr]
    assert first.text == "lever|acme|5a1b"


def test_two_postings_of_one_employer_never_share_one() -> None:
    assert form_key("https://jobs.lever.co/acme/one") != form_key("https://jobs.lever.co/acme/two")


@pytest.mark.parametrize(
    "url",
    [
        None,
        "",
        "not a url",
        "https://www.linkedin.com/jobs/view/1",
        "https://fr.indeed.com/viewjob?jk=1",
        "https://boards.greenhouse.io.evil.example/acme/jobs/1",
        "https://evilgreenhouse.io/acme/jobs/1",
        "https://jobs-lever.co/acme/1",
        "https://x.wd5.myworkdayjobs.com.example/Careers/job/1",
        "https://wd5.myworkdayjobs.com/Careers/job/1",
        "http://jobs.lever.co/acme/1",
        "https://jobs.lever.co:8443/acme/1",
        "https://user@jobs.lever.co/acme/1",
        "https://boards-api.greenhouse.io/v1/boards/acme/jobs/1",
        "https://api.lever.co/v0/postings/acme/1",
        "https://join.com/companies/acme/1",
        "https://acme.jobs.personio.de/job/1",
        "https://boards.greenhouse.io/acme",
        "https://boards.greenhouse.io/acme/departments/1",
        "https://boards.greenhouse.io/embed/job_app?for=acme",
        "https://jobs.lever.co/acme",
        "https://jobs.lever.co/acme/1/extra/apply",
        "https://jobs.ashbyhq.com/acme",
        "https://jobs.smartrecruiters.com/AcmeGroup",
        "https://acme.wd3.myworkdayjobs.com/Careers",
        "https://wd3.myworkdaysite.com/Careers/job/1",
        "https://jobs.lever.co/acme/a b",
    ],
)
def test_no_key_off_the_allowlist_or_without_a_form(url: str | None) -> None:
    assert form_key(url) is None


@pytest.mark.parametrize(
    ("url", "readability"),
    [
        ("https://jobs.lever.co/acme/1", FormReadability(readable=True)),
        (None, FormReadability(readable=False, reason=UnreadableReason.NO_APPLY_URL)),
        ("   ", FormReadability(readable=False, reason=UnreadableReason.NO_APPLY_URL)),
        (
            "https://www.linkedin.com/jobs/view/1",
            FormReadability(
                readable=False, reason=UnreadableReason.JOB_BOARD, board="linkedin.com"
            ),
        ),
        (
            "https://careers.acme.example/job/1",
            FormReadability(readable=False, reason=UnreadableReason.NOT_ALLOWLISTED),
        ),
        (
            "https://boards.greenhouse.io/acme",
            FormReadability(readable=False, reason=UnreadableReason.NOT_ALLOWLISTED),
        ),
    ],
)
def test_readability(url: str | None, readability: FormReadability) -> None:
    assert form_readability(url) == readability


def test_a_job_board_behind_a_user_part_is_still_named() -> None:
    assert form_readability("https://someone@www.linkedin.com/jobs/view/1") == FormReadability(
        readable=False, reason=UnreadableReason.JOB_BOARD, board="linkedin.com"
    )
    assert form_key("https://someone@www.linkedin.com/jobs/view/1") is None
