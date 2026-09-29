"""The thin slice's domain: shared run keys, the adaptation inputs, the clipboard block."""

import pytest
from pydantic import ValidationError

from propulse.domain import scoring
from propulse.domain.adaptation import AdaptInputs, is_hydrated, keep_header, run_key
from propulse.domain.cv import CvHeader
from propulse.domain.export import (
    ClipboardBlock,
    ExportResult,
    first_email,
    profile_link,
)
from propulse.domain.run_keys import config_version, forced_run_key, stage_run_key
from tests.fixtures.adaptation import adapted_document
from tests.fixtures.cv.persona import faithful_document
from tests.fixtures.scoring import cv_version, offer

EXPORT = ExportResult(
    host_path="C:\\Users\\bruno\\ProPulse\\offers\\x\\cv.docx", file_hash="a" * 16
)


def test_the_scoring_run_key_is_the_shared_one_under_its_stage_name() -> None:
    item = offer()
    config = config_version("a" * 16, "b" * 16)

    assert scoring.run_key(item.id, "c" * 16, config) == stage_run_key(
        "score", item.id, "c" * 16, config
    )
    assert scoring.config_version is config_version
    assert scoring.forced_run_key is forced_run_key


def test_the_adapt_run_key_follows_every_input_the_language_included() -> None:
    item = offer()
    english = AdaptInputs.of(item, target_language="en", cv=cv_version())
    config = config_version("a" * 16, "b" * 16)
    key = run_key(item.id, english.input_hash(), config)

    assert len(key) == 16
    assert key == run_key(
        item.id, AdaptInputs.of(item, target_language="en", cv=cv_version()).input_hash(), config
    )
    french = AdaptInputs.of(item, target_language="fr", cv=cv_version())
    assert key != run_key(item.id, french.input_hash(), config)
    newer_cv = AdaptInputs.of(item, target_language="en", cv=cv_version(2))
    assert key != run_key(item.id, newer_cv.input_hash(), config)
    assert key != run_key(item.id, english.input_hash(), config_version("c" * 16, "b" * 16))
    assert key != stage_run_key("score", item.id, english.input_hash(), config)


def test_adapt_inputs_need_the_offer_text() -> None:
    with pytest.raises(ValueError, match="no description"):
        AdaptInputs.of(offer(description=None), target_language="en", cv=cv_version())


@pytest.mark.parametrize(
    ("hydration", "description", "expected"),
    [
        ("pasted", "Full text.", True),
        ("driven", "Full text.", True),
        ("snippet_only", "Full text.", False),
        ("pasted", None, False),
        ("pasted", "   ", False),
    ],
)
def test_an_offer_is_hydrated_with_its_full_text_only(
    hydration: str, description: str | None, expected: bool
) -> None:
    item = offer(description=description).model_copy(update={"hydration": hydration})

    assert is_hydrated(item) is expected


def test_the_header_is_kept_verbatim() -> None:
    kept = keep_header(adapted_document(rewrite_header=True), faithful_document())

    assert kept.header == faithful_document().header
    assert kept.summary == adapted_document().summary


def test_the_block_has_the_ad15_form_and_ends_with_the_host_path() -> None:
    header = CvHeader(
        name="Alex  Example",
        contacts=(
            "+33 6 00 00 00 00",
            "Email: alex@example.com",
            "https://alex.example.com",
            "LinkedIn: linkedin.com/in/alex-example,",
        ),
    )

    block = ClipboardBlock.of(header, EXPORT.host_path)

    assert block.text() == (
        "--- Name ---\nAlex Example\n"
        "--- Email ---\nalex@example.com\n"
        "--- LinkedIn URL ---\nhttps://linkedin.com/in/alex-example\n"
        "--- Adapted CV filepath ---\nC:\\Users\\bruno\\ProPulse\\offers\\x\\cv.docx"
    )


def test_a_missing_value_is_an_empty_line_under_its_label() -> None:
    block = ClipboardBlock.of(
        CvHeader(name="Alex Example", contacts=("+49 30 0",)), EXPORT.host_path
    )

    lines = block.text().split("\n")

    assert lines[2:6] == ["--- Email ---", "", "--- LinkedIn URL ---", ""]
    assert lines[-1] == EXPORT.host_path


def test_without_linkedin_the_first_url_is_the_profile_link() -> None:
    contacts = ("Web: https://alex.example.com/cv.", "http://second.example.com")

    assert profile_link(contacts) == "https://alex.example.com/cv"
    assert profile_link(("no link here",)) == ""
    assert first_email(("no email", "x <a.b+c@mail.example.org>")) == "a.b+c@mail.example.org"


def test_a_value_cannot_break_the_block_lines() -> None:
    block = ClipboardBlock.of(CvHeader(name="Alex\nExample"), EXPORT.host_path)

    assert block.name == "Alex Example"
    with pytest.raises(ValidationError):
        ClipboardBlock.model_validate({"name": "x"})


def test_a_profile_link_skips_emails_and_enclosing_punctuation() -> None:
    contacts = ("alex@linkedin.com", "(www.linkedin.com/in/alex)", "<https://x.example.com>")

    assert profile_link(contacts) == "https://www.linkedin.com/in/alex"
    assert profile_link(("[HTTP://LinkedIn.com/in/alex];",)) == "HTTP://LinkedIn.com/in/alex"
    assert profile_link(("<https://x.example.com>",)) == "https://x.example.com"
    assert profile_link(("alex@example.com",)) == ""


@pytest.mark.parametrize(
    ("contact", "expected"),
    [
        ("notlinkedin.com/in/alex", ""),
        ("https://example.com/?ref=linkedin.com", "https://example.com/?ref=linkedin.com"),
        ("example.com/linkedin.com/in/alex", ""),
        ("LinkedIn:linkedin.com/in/alex", "https://linkedin.com/in/alex"),
        ("LinkedIn:https://www.linkedin.com/in/alex", "https://www.linkedin.com/in/alex"),
        ("fr.linkedin.com/in/alex", "https://fr.linkedin.com/in/alex"),
        ("linkedin.com:443/in/alex", "https://linkedin.com:443/in/alex"),
        ("https://www.linkedin.com./in/alex", "https://www.linkedin.com./in/alex"),
        ("LINKEDIN.COM/in/alex", "https://LINKEDIN.COM/in/alex"),
        ("https://linkedin.com.evil.example/in/alex", "https://linkedin.com.evil.example/in/alex"),
        ("alex@linkedin.com", ""),
        ("mailto:alex@linkedin.com", ""),
        ("https://alex@linkedin.com/in/alex", ""),
        ("https://[::1/in/alex", ""),
    ],
)
def test_a_profile_link_is_on_linkedin_only_by_its_parsed_host(contact: str, expected: str) -> None:
    assert profile_link((contact,)) == expected


def test_a_linkedin_link_wins_over_an_earlier_url_whose_query_names_linkedin() -> None:
    contacts = ("https://example.com/?ref=linkedin.com", "LinkedIn:linkedin.com/in/alex")

    assert profile_link(contacts) == "https://linkedin.com/in/alex"


def test_the_host_path_keeps_its_spacing_and_loses_only_line_breaks() -> None:
    path = "/Users/bruno/Library/Application Support/Pro  Pulse/cv.docx"

    assert ClipboardBlock.of(CvHeader(name="A"), path).cv_path == path
    broken = ClipboardBlock.of(CvHeader(name="A"), "/data/a\r\nb\tc")
    assert broken.cv_path == "/data/a b\tc"
