"""The LinkedIn digest parser, contract-tested on every captured fixture (ADR-0003)."""

from datetime import date
from email.message import EmailMessage

import pytest

from propulse.adapters.mailbox.linkedin_digest import (
    LinkedInDigestParser,
    canonical_listing_url,
    parse_digest,
)
from propulse.domain.hashing import short_hash
from propulse.domain.offers import LINKEDIN_SOURCE
from propulse.domain.watcher import FORMAT_CHANGED_ZERO
from tests.unit.adapters.mailbox.fake_imap import FIXTURES, fixture

SENDERS = frozenset({"jobalerts-noreply@linkedin.com", "jobs-noreply@linkedin.com"})
GMAIL_PASS = (
    "mx.google.com; dkim=pass header.i=@linkedin.com; spf=pass smtp.mailfrom=x@linkedin.com; "
    "dmarc=pass (p=REJECT sp=REJECT dis=NONE) header.from=linkedin.com"
)
ALERT = "Alertes LinkedIn Jobs <jobalerts-noreply@linkedin.com>"

# fixture -> (job id, title, company, location), in digest order
CONTRACT: dict[str, list[tuple[str, str, str, str | None]]] = {
    "alert_fr_digest_a.eml": [
        ("4000000101", "Architecte Plateforme Donnees H/F", "Nordlys Conseil", "Ville de Paris"),
        ("4000000102", "Consultant Nuage et IA F/H", "Atelier Quartz", "Paris"),
        ("4000000103", "Ingenieur IA Generative - F/H", "Brume Analytics", "Bezons"),
        ("4000000104", "Responsable Technique IA  F/H", "Cobalt et Fils", "Paris"),
        ("4000000105", "Architecte Avant-Vente Senior", "Helix Numerique", "Paris"),
        ("4000000106", "Architecte Integration F/H", "Lumen Systemes", "Montrouge"),
    ],
    "alert_fr_digest_b.eml": [
        ("4000000301", "Architecte Solutions, Jeunes Pousses — France", "Cedre Digital", "Paris"),
        (
            "4000000302",
            "Architecte Logiciel IA & Nuage H/F",
            "Falaise Partners",
            "Les Clayes-sous-Bois",
        ),
        ("4000000303", "ARCHITECTE SOLUTION LAKEHOUSE H/F", "Grenat Industries", "Paris"),
        (
            "4000000304",
            "Architecte Donnees - Entrepot H/F - Projet",
            "Iris Plateformes",
            "Nanterre",
        ),
        (
            "4000000305",
            "Responsable Solutions Laboratoire & Informatique H/F",
            "Jade Finance",
            "Paris",
        ),
        (
            "4000000306",
            "Architecte Integration - Socle (F/H)",
            "Kermes Energie",
            "Vélizy-Villacoublay",
        ),
    ],
    "similar_fr_digest.eml": [
        ("4000000201", "Architecte Partenaires Senior, Conseil", "Oree Data", "France"),
        ("4000000202", "Architecte Ecosysteme Partenaires", "Pivot Nuage", "France"),
        ("4000000203", "Architecte Intelligence Artificielle", "Rivage Intelligence", "Paris"),
        ("4000000204", "Architecte Applications IA", "Solstice Logiciels", "Issy-les-Moulineaux"),
        (
            "4000000205",
            "Architecte Solutions IA – Croissance Europe (H/F)",
            "Tamaris Tech",
            "Paris",
        ),
        ("4000000206", "Architecte IA Principal", "Vega Services", "Paris"),
        ("4000000207", "Architecte Solutions Conversationnelles", "Zephyr Labs", "Paris"),
        ("4000000208", "Responsable Relation Technique, Labs IA - EMEA", "Oree Data", "Marseille"),
        (
            "4000000209",
            "Architecte Solutions Conversationnelles",
            "Ardoise Group",
            "Neuilly-sur-Seine",
        ),
        ("4000000210", "Architecte IA en Chef", "Boreal Informatique", "Paris"),
    ],
    "alert_fr_variant.eml": [
        ("4000000401", "Architecte Donnees Senior F/H", "Maree Conseil", "Lyon"),
        ("4000000402", "Ingenieur Plateforme IA", "Sable Numerique", None),
    ],
    "alert_en.eml": [
        (
            "4000000501",
            "Senior Data Architect",
            "Fjord Analytics",
            "Paris, Ile-de-France, France (Hybrid)",
        ),
        ("4000000502", "GenAI Solutions Architect", "Polder Systems", "European Union (Remote)"),
    ],
}
POSTED = {
    "alert_fr_digest_a.eml": date(2026, 9, 24),
    "alert_fr_digest_b.eml": date(2026, 9, 21),
    "similar_fr_digest.eml": date(2026, 9, 24),
    "alert_fr_variant.eml": date(2026, 9, 22),
    "alert_en.eml": date(2026, 9, 23),
}


def test_every_fixture_is_covered_by_a_contract() -> None:
    names = {path.name for path in FIXTURES.glob("*.eml")}

    assert names == {
        *CONTRACT,
        "changed_layout.eml",
        "not_linkedin.eml",
        "notice_jobs_noreply.eml",
        "spoofed_alert.eml",
    }


@pytest.mark.parametrize("name", sorted(CONTRACT))
def test_the_parser_honours_each_fixture_contract(name: str) -> None:
    raw = fixture(name)

    digest = parse_digest(raw, SENDERS)

    assert digest is not None
    assert digest.unparsed == 0
    assert not digest.format_changed
    assert digest.problem is None
    assert digest.digest_hash == short_hash(raw)
    found = [(card.native_id, card.title, card.company, card.location) for card in digest.cards]
    assert found == CONTRACT[name]
    for card in digest.cards:
        assert card.source == LINKEDIN_SOURCE
        assert card.listing_url == f"https://www.linkedin.com/jobs/view/{card.native_id}/"
        assert card.posted_date == POSTED[name]
        parts = [part for part in (card.title, card.company, card.location) if part]
        assert card.snippet == " ".join(" · ".join(parts).split())


@pytest.mark.parametrize("name", sorted(CONTRACT))
def test_no_card_keeps_a_token_or_a_tracking_parameter(name: str) -> None:
    digest = parse_digest(fixture(name), SENDERS)

    assert digest is not None
    for card in digest.cards:
        dumped = card.model_dump_json()
        assert "?" not in card.listing_url
        for marker in ("otpToken", "midToken", "trackingId", "trk=", "comm/jobs"):
            assert marker not in dumped


def test_the_similar_jobs_header_line_is_never_a_card() -> None:
    digest = parse_digest(fixture("similar_fr_digest.eml"), SENDERS)

    assert digest is not None
    assert "4000000281" not in [card.native_id for card in digest.cards]  # the header's own job
    assert len(digest.cards) == 10


def test_a_changed_layout_is_a_format_change_with_zero_offers() -> None:
    digest = parse_digest(fixture("changed_layout.eml"), SENDERS)

    assert digest is not None
    assert digest.cards == ()
    assert digest.format_changed
    assert digest.problem == FORMAT_CHANGED_ZERO == "digest format changed, zero Offers parsed"


def test_a_message_from_another_sender_is_ignored() -> None:
    assert parse_digest(fixture("not_linkedin.eml"), SENDERS) is None


def test_the_bound_parser_lowercases_its_senders() -> None:
    parser = LinkedInDigestParser(["JobAlerts-NoReply@LinkedIn.com"])

    digest = parser(fixture("alert_en.eml"))

    assert digest is not None
    assert len(digest.cards) == 2
    assert parser(fixture("similar_fr_digest.eml")) is None


def _message(
    body: str | None,
    *,
    date_header: str | None = "Thu, 24 Sep 2026 23:30:00 -0200",
    sender: str = ALERT,
    auth: tuple[str, ...] = (GMAIL_PASS,),
) -> bytes:
    message = EmailMessage()
    for header in auth:
        message["Authentication-Results"] = header
    message["From"] = sender
    message["Subject"] = "Alert"
    if date_header is not None:
        message["Date"] = date_header
    if body is None:
        message.set_content("<p>html only</p>", subtype="html")
    else:
        message.set_content(body)
    return message.as_bytes()


def _anchor(job: int, label: str = "Voir l’offre d’emploi :") -> str:
    return f"{label} https://www.linkedin.com/comm/jobs/view/{job}/?otpToken=SECRET&trk=x"


def test_an_unreadable_card_is_counted_and_the_others_kept() -> None:
    body = (
        "Votre alerte\n\n"
        f"Architecte Solutions\nOrme Conseil\nParis\n{_anchor(11)}\n"
        "---------------------------------------------------------\n"
        f"12 relations\n{_anchor(12)}\n"
        "---------------------------------------------------------\n"
        f"Seule ligne\n{_anchor(13)}\n"
    )

    digest = parse_digest(_message(body), SENDERS)

    assert digest is not None
    assert [card.native_id for card in digest.cards] == ["11"]
    assert digest.unparsed == 2
    assert digest.format_changed
    assert digest.problem == "digest format changed, 2 cards unparsed"


def test_one_unreadable_card_is_named_in_the_singular() -> None:
    body = f"Architecte\nOrme\nParis\n{_anchor(21)}\n-----\nSeule\n{_anchor(22)}\n"

    digest = parse_digest(_message(body), SENDERS)

    assert digest is not None
    assert digest.problem == "digest format changed, 1 card unparsed"


def test_cards_may_follow_each_other_without_a_separator() -> None:
    body = (
        f"Architecte A\nSociete A\nParis\n{_anchor(31, 'View job:')}\n"
        f"Architecte B\nSociete B\n{_anchor(32, 'VIEW JOB :')}\n"
    )

    digest = parse_digest(_message(body), SENDERS)

    assert digest is not None
    assert [(card.native_id, card.location) for card in digest.cards] == [
        ("31", "Paris"),
        ("32", None),
    ]


def test_an_opening_card_without_a_header_block_keeps_its_fields() -> None:
    body = f"Architecte A\nSociete A\nParis\n\n3 connections\nEasy Apply\n{_anchor(41)}\n"

    digest = parse_digest(_message(body), SENDERS)

    assert digest is not None
    assert [(card.title, card.company) for card in digest.cards] == [("Architecte A", "Societe A")]


def test_an_anchor_without_a_job_id_is_not_an_anchor() -> None:
    body = (
        "Architecte A\nSociete A\nVoir l'offre d'emploi : https://www.linkedin.com/comm/jobs/\n"
        "Voir aussi https://www.linkedin.com/comm/jobs/view/12/\n"
    )

    digest = parse_digest(_message(body), SENDERS)

    assert digest is not None
    assert digest.problem == FORMAT_CHANGED_ZERO


def test_a_message_without_any_job_link_is_not_a_digest() -> None:
    body = "Architecte A\nSociete A\nVoir l'offre d'emploi : https://www.linkedin.com/comm/jobs/\n"

    digest = parse_digest(_message(body), SENDERS)

    assert digest is not None
    assert (digest.kind, digest.cards, digest.format_changed) == ("not_digest", (), False)


def test_the_notice_fixture_is_not_a_digest() -> None:
    digest = parse_digest(fixture("notice_jobs_noreply.eml"), SENDERS)

    assert digest is not None
    assert digest.kind == "not_digest"
    assert digest.problem is None


def test_the_spoofed_fixture_is_unauthenticated_despite_a_forged_header_below() -> None:
    digest = parse_digest(fixture("spoofed_alert.eml"), SENDERS)

    assert digest is not None
    assert (digest.kind, digest.cards, digest.format_changed) == ("unauthenticated", (), False)


@pytest.mark.parametrize(
    "auth",
    [
        (),
        (GMAIL_PASS.replace("dmarc=pass", "dmarc=fail"),),
        (GMAIL_PASS.replace("header.from=linkedin.com", "header.from=linkedin.com.evil.test"),),
        (GMAIL_PASS.replace("mx.google.com", "mx.evil.test"), GMAIL_PASS),
        ("mx.google.com; dkim=pass; spf=pass", GMAIL_PASS),
        ("mx.google.com; spf=pass header.from=linkedin.com dmarc=pass",),
    ],
)
def test_mail_gmail_does_not_vouch_for_is_unauthenticated(auth: tuple[str, ...]) -> None:
    body = f"Titre\nSociete\n{_anchor(81)}\n"

    digest = parse_digest(_message(body, auth=auth), SENDERS)

    assert digest is not None
    assert digest.kind == "unauthenticated"


def test_a_first_card_split_by_a_blank_line_keeps_all_its_fields() -> None:
    body = f"Architecte A\nSociete A\n\nParis\n{_anchor(91)}\n"

    digest = parse_digest(_message(body), SENDERS)

    assert digest is not None
    assert [(c.title, c.company, c.location) for c in digest.cards] == [
        ("Architecte A", "Societe A", "Paris")
    ]


@pytest.mark.parametrize(
    "header",
    [
        "Your job alert for Solutions Architect",
        "New jobs match your preferences.",
        "Jobs similar to Architect at Example",
        "Offres d'emploi similaires \u00e0 Architecte",
        "De nouvelles offres d\u2019emploi correspondent",
    ],
)
def test_a_known_header_block_is_dropped(header: str) -> None:
    body = f"{header}\n\nArchitecte A\nSociete A\nParis\n{_anchor(92)}\n"

    digest = parse_digest(_message(body), SENDERS)

    assert digest is not None
    assert [c.title for c in digest.cards] == ["Architecte A"]


def test_an_overlong_field_or_job_id_makes_the_card_unreadable() -> None:
    long_title = "A" * 301
    body = (
        f"{long_title}\nSociete\n{_anchor(51)}\n-----\n"
        f"Titre\nSociete\n{_anchor(123456789012345678901)}\n"
    )

    digest = parse_digest(_message(body), SENDERS)

    assert digest is not None
    assert digest.cards == ()
    assert digest.unparsed == 2


def test_a_digest_without_a_text_part_is_a_format_change() -> None:
    digest = parse_digest(_message(None), SENDERS)

    assert digest is not None
    assert digest.problem == FORMAT_CHANGED_ZERO


def test_the_posted_date_is_the_date_header_in_utc() -> None:
    body = f"Titre\nSociete\n{_anchor(61)}\n"

    digest = parse_digest(_message(body), SENDERS)  # 23:30 at -02:00 is the next UTC day

    assert digest is not None
    assert digest.cards[0].posted_date == date(2026, 9, 25)


@pytest.mark.parametrize(
    ("header", "expected"),
    [(None, None), ("not a date", None), ("Thu, 24 Sep 2026 10:00:00 -0000", date(2026, 9, 24))],
)
def test_a_missing_or_odd_date_header(header: str | None, expected: date | None) -> None:
    body = f"Titre\nSociete\n{_anchor(71)}\n"

    digest = parse_digest(_message(body, date_header=header), SENDERS)

    assert digest is not None
    assert digest.cards[0].posted_date == expected


@pytest.mark.parametrize(
    "sender",
    ["", "a@example.test, jobalerts-noreply@linkedin.com", "Someone <someone@example.test>"],
)
def test_no_single_allowed_sender_means_no_digest(sender: str) -> None:
    raw = _message("Titre\nSociete\n", sender=sender) if sender else _without_from()

    assert parse_digest(raw, SENDERS) is None


def _without_from() -> bytes:
    message = EmailMessage()
    message.set_content("Titre\n")
    return message.as_bytes()


def test_the_canonical_listing_url_has_no_query() -> None:
    assert canonical_listing_url("42") == "https://www.linkedin.com/jobs/view/42/"
