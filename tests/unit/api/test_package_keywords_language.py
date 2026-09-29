"""Missing keywords and language rejections on the surfaces (story 3.6): routes, page, CLI."""

import argparse
from collections.abc import Iterator
from html import escape
from typing import Any

import pytest
from fastapi.testclient import TestClient

from propulse import observability
from propulse.api.offer_cli import add_offer_parser, run_offer
from propulse.api.offer_client import OfferClient
from propulse.api.package_page import (
    BOTH_REJECTED_TITLE,
    KEYWORDS_HEADING,
    KEYWORDS_NOTE,
    LANGUAGE_REJECTED_TITLE,
    REJECTED_BANNER,
    TONE_HEADING,
    render_package_page,
    render_rejection_page,
)
from propulse.domain.adaptation import Adaptation, Rejection
from propulse.domain.claim_diff import ClaimExtraction, Finding
from propulse.domain.claims import ClaimKind
from propulse.domain.cv import CvDocument
from propulse.domain.llm import LlmRole
from propulse.observability import render_adapted
from propulse.pipeline.stages.adapt import MAX_ATTEMPTS
from tests.fixtures.adaptation import ADAPTED_MARKER, adapted_document
from tests.fixtures.cv.fakes import RecordingSink
from tests.fixtures.package_rig import CLI, Rig
from tests.fixtures.scoring import offer

DEEP = "PostgreSQL"  # in the persona's first position, which _deep() moves down
PAGE = {"X-ProPulse-Client": "page"}
ENGLISH_SUMMARY = (
    f"{ADAPTED_MARKER} Architect of the data platforms that the teams in the group use.",
    "Builds the retrieval systems on managed cloud services for the teams who run them.",
)


@pytest.fixture(autouse=True)
def sink() -> Iterator[RecordingSink]:
    recording = RecordingSink()
    observability.configure(recording)
    yield recording
    observability.configure(None)


@pytest.fixture
def rig() -> Iterator[Rig]:
    built = Rig()
    with built.client:
        yield built


def _english() -> CvDocument:
    return adapted_document().model_copy(update={"summary": ENGLISH_SUMMARY})


def _deep() -> CvDocument:
    """The adapted CV with the first position's ``PostgreSQL`` moved to the second one."""
    doc = adapted_document()
    first, second = doc.experience
    moved = first.model_copy(
        update={"technologies": tuple(t for t in first.technologies if t != DEEP)}
    )
    down = second.model_copy(update={"technologies": (*second.technologies, DEEP)})
    return doc.model_copy(update={"experience": (moved, down)})


def _dirty() -> CvDocument:
    return _deep().model_copy(
        update={"summary": (f"{ADAPTED_MARKER} Passionate architect of retrieval platforms.",)}
    )


def _post_package(rig: Rig) -> Any:  # noqa: ANN401 - an httpx response
    return TestClient(rig.client.app).post("/api/offers/1/package", headers=PAGE)


def _args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    add_offer_parser(parser.add_subparsers(dest="command"))
    return parser.parse_args(argv)


def _printed(capsys: pytest.CaptureFixture[str]) -> list[str]:
    return [line for line in capsys.readouterr().out.splitlines() if not line.startswith("{")]


def _keyword_flagged(rig: Rig, *replies: CvDocument) -> dict[str, Any]:
    """Adapt Offer 1, matched on the deep keyword, with ``replies``; the adapt data."""
    rig.add(matched=(DEEP,))
    rig.gateway.script(*(replies or [_deep()] * MAX_ATTEMPTS))
    response = rig.client.post("/api/offers/1/adapt")
    assert response.status_code == 200
    data: dict[str, Any] = response.json()["data"]
    return data


# ------------------------------------------------------------------------------ missing keywords


def test_the_adapt_route_counts_the_missing_keywords(rig: Rig) -> None:
    data = _keyword_flagged(rig)

    assert (data["status"], data["tone_flags"], data["keyword_flags"]) == ("ok", 0, 1)
    assert DEEP not in str(data)


def test_a_clean_run_answers_no_keyword_flag(rig: Rig) -> None:
    rig.add()
    rig.gateway.script(adapted_document())

    data = rig.client.post("/api/offers/1/adapt").json()["data"]

    assert data["keyword_flags"] == 0


def test_the_page_lists_the_missing_keywords_and_keeps_the_copy_button(
    rig: Rig, sink: RecordingSink
) -> None:
    _keyword_flagged(rig)

    response = rig.client.get("/offers/1/package")

    html = response.text
    assert response.status_code == 200
    assert KEYWORDS_HEADING in html and escape(KEYWORDS_NOTE) in html
    assert f"<li><code>{DEEP}</code></li>" in html
    assert TONE_HEADING not in html
    flags = html.index(KEYWORDS_HEADING)
    assert html.index('<pre id="block">') < flags < html.index('<button id="copy"')
    assert sink.by_event("offer.package_viewed")[0].payload == {
        "tone_violations": 0,
        "missing_keywords": 1,
        "structure_passed": 7,
        "structure_checks": 7,
        "structure_failed": (),
    }
    assert _post_package(rig).json()["ok"] is True
    assert len(rig.exporter.exported) == 1


def test_a_clean_page_shows_no_missing_keywords(rig: Rig) -> None:
    rig.add()
    rig.gateway.script(adapted_document())
    rig.client.post("/api/offers/1/adapt")

    html = rig.client.get("/offers/1/package").text

    assert KEYWORDS_HEADING not in html and "missing-keywords" not in html


def test_a_missing_keyword_is_escaped_on_the_page() -> None:
    adaptation = Adaptation(
        run_key="a" * 16,
        cache_key="a" * 16,
        offer_id=offer().id,
        cv_document=adapted_document(),
        target_language="en",
        cv_version=1,
        prompt_version="p",
        missing_keywords=("<i>C++</i> & co",),
        created_at="2026-09-29T10:00:00.000Z",
    )

    html = render_package_page(offer(), adaptation, "block", r"C:\cv.docx")

    assert "<code>&lt;i&gt;C++&lt;/i&gt; &amp; co</code>" in html
    assert "<i>C++</i>" not in html


def test_offer_adapt_names_both_flag_counts(rig: Rig, capsys: pytest.CaptureFixture[str]) -> None:
    _keyword_flagged(rig, *[_dirty()] * MAX_ATTEMPTS)
    capsys.readouterr()

    client = lambda: OfferClient(TestClient(rig.client.app, headers=CLI))  # noqa: E731
    assert run_offer(_args(["offer", "adapt", "1", "--force"]), client) == 0

    assert _printed(capsys)[0] == "Offer #1 adapted: ok (tone flags: 1, missing keywords: 1)"


@pytest.mark.parametrize(
    ("tone", "keywords", "suffix"),
    [
        (0, 0, ""),
        (2, 0, " (tone flags: 2)"),
        (0, 3, " (missing keywords: 3)"),
        (2, 3, " (tone flags: 2, missing keywords: 3)"),
    ],
)
def test_the_cli_line_shows_only_non_zero_flag_counts(
    tone: int, keywords: int, suffix: str
) -> None:
    lines = render_adapted(4, "ok", "u", cache_hit=False, tone_flags=tone, keyword_flags=keywords)

    assert lines[0] == f"Offer #4 adapted: ok{suffix}"


# ---------------------------------------------------------------------------- language rejection


def test_a_language_rejection_answers_a_failure_naming_the_language(
    rig: Rig, capsys: pytest.CaptureFixture[str]
) -> None:
    rig.add()  # scored with target language fr
    rig.gateway.script(_english())

    response = rig.client.post("/api/offers/1/adapt")

    body = response.json()
    assert response.status_code == 503 and body["error"]["code"] == "adapt_failed"
    assert "the language check (written in English)" in body["error"]["message"]
    assert "/offers/1/package" in body["error"]["message"]
    [rejection] = rig.rejections.rows
    assert rejection.detected_language == "en"
    assert ADAPTED_MARKER not in capsys.readouterr().out


def test_a_language_rejection_is_never_exported(rig: Rig) -> None:
    rig.add()
    rig.gateway.script(_english())
    rig.client.post("/api/offers/1/adapt")

    response = _post_package(rig)

    body = response.json()
    assert response.status_code == 409 and body["error"]["code"] == "language_check_failed"
    assert "failed the language check and cannot be exported" in body["error"]["message"]
    assert "claim check" not in body["error"]["message"]
    assert rig.exporter.exported == []


def test_a_rejection_by_both_checks_answers_the_claim_code_naming_both(rig: Rig) -> None:
    rig.add()
    rig.gateway.script(_english())
    rig.gateway.replies = {**rig.gateway.replies, LlmRole.CLAIM_EXTRACTOR: [ClaimExtraction()]}
    rig.client.post("/api/offers/1/adapt")

    response = _post_package(rig)

    body = response.json()
    assert response.status_code == 409 and body["error"]["code"] == "claim_check_failed"
    assert "the claim check and the language check" in body["error"]["message"]


def test_viewing_a_rejection_records_its_cause_as_codes(rig: Rig, sink: RecordingSink) -> None:
    rig.add()
    rig.gateway.script(_english())
    rig.client.post("/api/offers/1/adapt")

    rig.client.get("/offers/1/package")

    [viewed] = sink.by_event("offer.package_viewed")
    assert viewed.status == "rejected"
    assert viewed.payload == {"claims_failed": False, "detected_language": "en"}


def test_the_page_names_the_detected_language(rig: Rig) -> None:
    rig.add()
    rig.gateway.script(_english())
    rig.client.post("/api/offers/1/adapt")

    response = rig.client.get("/offers/1/package")

    html = response.text
    assert response.status_code == 200
    assert LANGUAGE_REJECTED_TITLE.format(display_no=1) in html
    assert "wrote the adapted CV in English rather than French" in html
    assert REJECTED_BANNER not in html
    assert "Claims your CV does not support" not in html
    assert 'id="copy"' not in html and 'id="copy-command"' in html
    assert ADAPTED_MARKER in html[html.index('<pre id="ungated">') :]


def _rejection(**update: object) -> Rejection:
    return Rejection(
        run_key="a" * 16,
        cache_key="a" * 16,
        offer_id=offer().id,
        cv_document=adapted_document(),
        target_language="fr",
        cv_version=1,
        prompt_version="p",
        created_at="2026-09-29T10:00:00.000Z",
    ).model_copy(update=update)


def test_a_rejection_by_both_checks_shows_both() -> None:
    finding = Finding(kind=ClaimKind.BULLET, text="Invented <b>it</b>", reason="no_source")

    html = render_rejection_page(offer(), _rejection(findings=(finding,), detected_language="en"))

    assert BOTH_REJECTED_TITLE.format(display_no=offer().display_no) in html
    assert "wrote the adapted CV in English rather than French" in html
    assert REJECTED_BANNER in html
    assert "<code>Invented &lt;b&gt;it&lt;/b&gt;</code>" in html


def test_a_claims_only_rejection_keeps_its_title_and_banner() -> None:
    finding = Finding(kind=ClaimKind.BULLET, text="Invented", reason="no_source")

    html = render_rejection_page(offer(), _rejection(findings=(finding,)))

    assert "failed the claim check</title>" in html
    assert REJECTED_BANNER in html and "rather than" not in html
