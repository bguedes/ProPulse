"""The ATS registry: the field list an application form is expected to ask for (story 3.3)."""

import pytest

from propulse.domain.ats import (
    DOMAINS,
    GENERIC,
    LONG_ANSWER_BUDGET,
    REGISTRY,
    REGISTRY_VERSION,
    SHORT_ANSWER_BUDGET,
    AtsTarget,
    AtsType,
    Confidence,
    ExpectedField,
    FieldKind,
    anticipate,
    split_name,
    with_values,
)
from propulse.domain.cv import CvHeader
from propulse.domain.export import first_phone, linkedin_link, profile_link
from propulse.domain.hosts import host_of, is_on

HEADER = CvHeader(
    name="Bruno  Da Silva Guedes",
    contacts=(
        "bruno@example.com | +33 6 12 34 56 78",
        "linkedin.com/in/bruno-1234567",
    ),
)
CV_PATH = "C:\\Users\\bruno\\ProPulse\\offers\\x\\Bruno - CV.docx"
GENERIC_LABELS = (
    "First name",
    "Last name",
    "Email",
    "Phone",
    "CV",
    "LinkedIn",
    "Cover letter / motivation",
    "Why this role",
)


def _by_label(target: AtsTarget) -> dict[str, ExpectedField]:
    return {field.label: field for field in target.fields}


# --------------------------------------------------------------------------- matching


def test_a_known_ats_gives_its_ordered_anticipated_list() -> None:
    target = anticipate("https://boards.greenhouse.io/acme/jobs/1")

    assert (target.ats, target.recognised) == (AtsType.GREENHOUSE, True)
    assert target.source is Confidence.ANTICIPATED
    assert target.registry_version == REGISTRY_VERSION
    assert [field.label for field in target.fields] == [
        spec.label for spec, _ in REGISTRY[AtsType.GREENHOUSE]
    ]
    assert target.fields[0].kind is FieldKind.IDENTITY
    assert all(field.confidence is Confidence.ANTICIPATED for field in target.fields)
    assert all(field.char_budget > 0 and field.value == "" for field in target.fields)


@pytest.mark.parametrize(
    ("url", "ats"),
    [
        ("https://boards.greenhouse.io/acme/jobs/1", AtsType.GREENHOUSE),
        ("https://job-boards.eu.greenhouse.io/acme/jobs/1", AtsType.GREENHOUSE),
        ("https://greenhouse.io/x", AtsType.GREENHOUSE),
        ("https://jobs.lever.co/acme/1", AtsType.LEVER),
        ("HTTPS://Jobs.Lever.co:443/x", AtsType.LEVER),
        ("https://acme.wd3.myworkdayjobs.com/en-US/careers/job/1", AtsType.WORKDAY),
        ("https://wd3.myworkdaysite.com/recruiting/acme/careers/job/1", AtsType.WORKDAY),
        ("https://jobs.smartrecruiters.com/Acme/1", AtsType.SMARTRECRUITERS),
        ("https://jobs.ashbyhq.com/acme/1", AtsType.ASHBY),
        ("https://acme.jobs.personio.de/job/1", AtsType.PERSONIO),
        ("https://acme.jobs.personio.com/job/1", AtsType.PERSONIO),
        ("https://join.com/companies/acme/1", AtsType.JOIN),
        ("jobs.lever.co/acme/1", AtsType.LEVER),
        ("  https://jobs.lever.co/acme/1  ", AtsType.LEVER),
        ("https://jobs.lever.co./acme", AtsType.LEVER),
    ],
)
def test_every_registry_host_is_recognised(url: str, ats: AtsType) -> None:
    target = anticipate(url)

    assert (target.ats, target.recognised) == (ats, True)


def test_every_registry_entry_has_a_host_pattern() -> None:
    matched = {*DOMAINS.values(), AtsType.PERSONIO}

    assert matched == set(REGISTRY)
    assert set(AtsType) == {*REGISTRY, AtsType.UNKNOWN}


@pytest.mark.parametrize(
    "url",
    [
        "https://greenhouse.io.evil.com/x",
        "https://notlever.co/x",
        "https://lever.co.uk/x",
        "https://jobs.personio.de/x",
        "https://personio.de/x",
        "https://evil.com/?next=jobs.lever.co",
        "https://evil.com/boards.greenhouse.io",
    ],
)
def test_a_look_alike_host_is_not_recognised(url: str) -> None:
    assert anticipate(url).recognised is False


def test_an_unknown_host_gives_the_generic_list_every_field_uncertain() -> None:
    target = anticipate("https://careers.acme.fr/job/9")

    assert (target.ats, target.recognised) == (AtsType.UNKNOWN, False)
    assert tuple(field.label for field in target.fields) == GENERIC_LABELS
    assert all(field.uncertain for field in target.fields)
    fields = _by_label(target)
    assert fields["CV"].kind is FieldKind.FILE
    assert fields["LinkedIn"].kind is FieldKind.LINK
    assert fields["Cover letter / motivation"].kind is FieldKind.OPEN_QUESTION
    assert fields["Cover letter / motivation"].char_budget == LONG_ANSWER_BUDGET
    assert fields["Why this role"].kind is FieldKind.OPEN_QUESTION
    assert fields["Why this role"].char_budget == SHORT_ANSWER_BUDGET
    assert len(GENERIC) == len(GENERIC_LABELS)


def test_a_linkedin_listing_url_is_an_unknown_ats() -> None:
    assert anticipate("https://www.linkedin.com/jobs/view/123").ats is AtsType.UNKNOWN


@pytest.mark.parametrize(
    "url",
    [
        None,
        "",
        "   ",
        "https://user:pw@boards.greenhouse.io/x",
        "https://[::1/x",
        "https:///x",
        "mailto:jobs@lever.co",
        "ftp://jobs.lever.co/x",
        "not a url at all",
    ],
)
def test_an_unparsable_url_is_unrecognised_and_nothing_is_raised(url: str | None) -> None:
    target = anticipate(url)

    assert (target.ats, target.recognised) == (AtsType.UNKNOWN, False)
    assert len(target.fields) == len(GENERIC_LABELS)


def test_budgets_follow_the_kind_of_open_question() -> None:
    for entries in (*REGISTRY.values(), GENERIC):
        for spec, _ in entries:
            if spec.kind is FieldKind.OPEN_QUESTION:
                assert spec.budget in {SHORT_ANSWER_BUDGET, LONG_ANSWER_BUDGET}
            assert spec.budget > 0


def test_every_registry_list_asks_for_the_cv_and_an_email() -> None:
    for entries in REGISTRY.values():
        kinds = [spec.kind for spec, _ in entries]
        assert FieldKind.FILE in kinds
        assert FieldKind.CONTACT in kinds
        labels = [spec.label for spec, _ in entries]
        assert len(labels) == len(set(labels))


def test_a_field_is_frozen_and_closed() -> None:
    field = anticipate(None).fields[0]

    with pytest.raises(ValueError, match="frozen"):
        field.label = "x"  # type: ignore[misc]
    with pytest.raises(ValueError, match="extra"):
        ExpectedField.model_validate({"label": "x", "kind": "file", "char_budget": 1, "y": 1})


# --------------------------------------------------------------------------- values


def test_values_come_from_the_cv_header_and_the_export_path() -> None:
    target = with_values(anticipate("https://careers.acme.fr/job/9"), HEADER, CV_PATH)

    fields = _by_label(target)
    assert fields["First name"].value == "Bruno Da Silva"
    assert fields["Last name"].value == "Guedes"
    assert fields["Email"].value == "bruno@example.com"
    assert fields["Phone"].value == "+33 6 12 34 56 78"
    assert fields["LinkedIn"].value == "https://linkedin.com/in/bruno-1234567"
    assert fields["CV"].value == CV_PATH
    assert fields["Cover letter / motivation"].value == ""
    assert fields["Why this role"].value == ""


def test_values_fill_the_full_name_and_leave_a_website_and_a_choice_empty() -> None:
    lever = _by_label(with_values(anticipate("https://jobs.lever.co/a/1"), HEADER, CV_PATH))
    workday = _by_label(
        with_values(anticipate("https://a.wd1.myworkdayjobs.com/x"), HEADER, CV_PATH)
    )

    assert lever["Full name"].value == "Bruno Da Silva Guedes"
    assert lever["Resume/CV"].value == CV_PATH
    assert lever["Website"].value == ""
    assert workday["How did you hear about us?"].value == ""


def test_values_keep_the_rest_of_the_target() -> None:
    target = anticipate("https://boards.greenhouse.io/acme/jobs/1")

    filled = with_values(target, HEADER, CV_PATH)

    assert filled.model_dump(exclude={"fields"}) == target.model_dump(exclude={"fields"})
    assert [f.model_dump(exclude={"value"}) for f in filled.fields] == [
        f.model_dump(exclude={"value"}) for f in target.fields
    ]


def test_a_header_without_contacts_gives_empty_values() -> None:
    target = with_values(anticipate(None), CvHeader(name="Bruno"), "")

    fields = _by_label(target)
    assert (fields["First name"].value, fields["Last name"].value) == ("Bruno", "")
    assert fields["Email"].value == fields["Phone"].value == fields["LinkedIn"].value == ""


def test_a_line_break_in_the_path_cannot_split_a_value() -> None:
    fields = _by_label(with_values(anticipate(None), HEADER, "C:\\a\nb.docx"))

    assert fields["CV"].value == "C:\\a b.docx"


def test_an_unlisted_label_keeps_its_value() -> None:
    field = ExpectedField(label="Salary", kind=FieldKind.CHOICE, char_budget=10, value="x")
    target = AtsTarget(ats=AtsType.UNKNOWN, recognised=False, fields=(field,))

    assert with_values(target, HEADER, CV_PATH).fields == (field,)


@pytest.mark.parametrize(
    ("name", "split"),
    [
        ("Bruno Guedes", ("Bruno", "Guedes")),
        ("Bruno", ("Bruno", "")),
        ("  Jean   Paul  Sartre ", ("Jean Paul", "Sartre")),
        ("GUEDES Bruno", ("Bruno", "GUEDES")),
        ("Bruno GUEDES", ("Bruno", "GUEDES")),
        ("DA SILVA GUEDES Bruno", ("Bruno", "DA SILVA GUEDES")),
        ("Guedes, Bruno", ("Bruno", "Guedes")),
        ("Da Silva Guedes,  Bruno Jean", ("Bruno Jean", "Da Silva Guedes")),
        ("Guedes,", ("Guedes", "")),
        ("BRUNO GUEDES", ("BRUNO", "GUEDES")),
        ("Bruno D Guedes", ("Bruno D", "Guedes")),
        ("", ("", "")),
    ],
)
def test_a_name_splits_at_its_last_space(name: str, split: tuple[str, str]) -> None:
    assert split_name(name) == split


# --------------------------------------------------------------------------- hosts


@pytest.mark.parametrize(
    ("token", "host"),
    [
        ("https://Jobs.Lever.co:443/x", "jobs.lever.co"),
        ("jobs.lever.co?x=1", "jobs.lever.co"),
        ("https://a.b\\c", "a.b"),
        ("https://[::1]:8080/x", "[::1]"),
        ("https://[::1/x", None),
        ("https://u@h.com", None),
    ],
)
def test_the_host_is_parsed_from_the_string(token: str, host: str | None) -> None:
    assert host_of(token) == host


def test_a_suffix_match_needs_a_dot() -> None:
    assert is_on("lever.co", "lever.co")
    assert is_on("jobs.lever.co", "lever.co")
    assert not is_on("notlever.co", "lever.co")


# --------------------------------------------------------------------------- CV values


def test_a_linkedin_field_takes_only_a_linkedin_link() -> None:
    github_only = CvHeader(name="Bruno", contacts=("https://github.com/bruno",))
    both = ("https://github.com/bruno", "LinkedIn: www.linkedin.com/in/bruno")

    fields = _by_label(with_values(anticipate(None), github_only, CV_PATH))

    assert fields["LinkedIn"].value == ""
    assert linkedin_link(github_only.contacts) == ""
    assert linkedin_link(both) == "https://www.linkedin.com/in/bruno"
    assert linkedin_link(("https://notlinkedin.com/in/x",)) == ""
    # The 3.1 clipboard block keeps its fallback to the first URL.
    assert profile_link(github_only.contacts) == "https://github.com/bruno"


@pytest.mark.parametrize(
    ("contact", "phone"),
    [
        ("+33 6 12 34 56 78", "+33 6 12 34 56 78"),
        ("06 12 34 56 78", "06 12 34 56 78"),
        ("(+33) 6 12 34 56 78", "(+33) 6 12 34 56 78"),
        ("Tel: (+33) 6 12 34 56 78.", "(+33) 6 12 34 56 78"),
        ("06.12.34.56.78", "06.12.34.56.78"),
        ("(01) 23-45-67-89", "(01) 23-45-67-89"),
        ("Tel (06 12 34 56 78)", "(06 12 34 56 78)"),
        ("06 12 34 56 78)", "06 12 34 56 78"),
        ("Né le 12.03.1985 | Paris", ""),
        ("2015-2023 freelance", ""),
        ("2015 - 2023", ""),
        ("1985-03-12", ""),
        ("12-03-1985", ""),
        ("Né le 12.03.1985 | 06 12 34 56 78", "06 12 34 56 78"),
        ("Paris 75011", ""),
        ("linkedin.com/in/bruno-1234567", ""),
        ("bruno1234567@example.com", ""),
    ],
)
def test_the_first_phone_number(contact: str, phone: str) -> None:
    assert first_phone([contact]) == phone
