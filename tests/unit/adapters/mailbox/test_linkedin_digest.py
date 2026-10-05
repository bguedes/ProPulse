"""The LinkedIn digest parser, contract-tested on every captured fixture (ADR-0003)."""

import email
import email.policy
import unicodedata
from datetime import UTC, date, datetime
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
CONTRACT: dict[str, list[tuple[str, str, str, str]]] = {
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
    "alert_en.eml": [
        (
            "4000000501",
            "Senior Data Architect",
            "Fjord Analytics",
            "Paris, Ile-de-France, France (Hybrid)",
        ),
        ("4000000502", "GenAI Solutions Architect", "Polder Systems", "European Union (Remote)"),
    ],
    "alert_fr_alumni.eml": [
        ("4000000801", "Architecte Solutions Numeriques MSAT", "Genet Pharma", "Ville de Paris"),
        (
            "4000000802",
            "Architecte Solutions Senior, Modeles Ouverts et IA",
            "Houx Calcul",
            "Aisne",
        ),
        ("4000000803", "Architecte Solutions Numeriques MSAT", "Genet Pharma", "Lyon"),
        ("4000000804", "Architecte Systemes Reseaux (h/f)", "Ibis Aero", "Paris"),
        (
            "4000000805",
            "Architecte Logiciel Plateformes H/F",
            "Jonc Defense",
            "Massy, Île-de-France, France",
        ),
    ],
    "saved_jobs_reminder_fr.eml": [
        (
            "4000000901",
            "Architecte Solutions Donnees & IA",
            "Lierre Conseil",
            "Issy-les-Moulineaux, Île-de-France, France",
        ),
        (
            "4000000902",
            "Architecte Plateformes Donnees & IA",
            "Mauve Sante",
            "Paris, Île-de-France, France",
        ),
    ],
    "recommendation_fr_a.eml": [
        ("4000000601", "Architecte Plateformes Donnees & IA", "Ondine Conseil", "75015"),
        ("4000000602", "Architecte Solutions, Nuage France", "Peuplier Services", "Courbevoie"),
        ("4000000603", "Architecte Solutions Senior", "Quenouille Partners", "Paris"),
        (
            "4000000604",
            "ARCHITECTE SOLUTIONS - USINE NUMERIQUE",
            "Roseau Energies",
            "Ville de Paris",
        ),
    ],
    "recommendation_fr_b.eml": [
        (
            "4000000701",
            "Architecte Solutions Senior, Partenaires Conseil",
            "Saule Calcul",
            "France",
        ),
        ("4000000702", "Architecte Solutions Senior", "Tilleul Sauvegarde", "France"),
        ("4000000601", "Architecte Plateformes Donnees & IA", "Ondine Conseil", "75015"),
        (
            "4000000703",
            "Architecte Solutions Senior (Migrations Entrepot de Donnees)",
            "Ulmaire Data",
            "Paris",
        ),
        ("4000000704", "Architecte IA Generative", "Verveine Logiciels", "Issy-les-Moulineaux"),
        ("4000000705", "Consultant Architecte Donnees F/H", "Wisteria Conseil", "Puteaux"),
    ],
}
POSTED = {
    "alert_fr_digest_a.eml": date(2026, 9, 24),
    "alert_fr_digest_b.eml": date(2026, 9, 21),
    "similar_fr_digest.eml": date(2026, 9, 24),
    "alert_en.eml": date(2026, 9, 23),
    "alert_fr_alumni.eml": date(2026, 9, 12),
    "saved_jobs_reminder_fr.eml": date(2026, 9, 13),
    "recommendation_fr_a.eml": date(2026, 9, 11),
    "recommendation_fr_b.eml": date(2026, 9, 23),
}


def test_every_fixture_is_covered_by_a_contract() -> None:
    names = {path.name for path in FIXTURES.glob("*.eml")}

    assert names == {
        *CONTRACT,
        "alert_fr_variant.eml",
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


def _plain(raw: bytes) -> str:
    message = email.message_from_bytes(raw, _class=EmailMessage, policy=email.policy.default)
    part = message.get_body(preferencelist=("plain",))
    assert part is not None
    return str(part.get_content())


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
        f"Architecte B\nSociete B\nLyon\n{_anchor(32, 'VIEW JOB :')}\n"
    )

    digest = parse_digest(_message(body), SENDERS)

    assert digest is not None
    assert [(card.native_id, card.location) for card in digest.cards] == [
        ("31", "Paris"),
        ("32", "Lyon"),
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
        f"{long_title}\nSociete\nParis\n{_anchor(51)}\n-----\n"
        f"Titre\nSociete\nParis\n{_anchor(123456789012345678901)}\n"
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
    body = f"Titre\nSociete\nParis\n{_anchor(61)}\n"

    digest = parse_digest(_message(body), SENDERS)  # 23:30 at -02:00 is the next UTC day

    assert digest is not None
    assert digest.cards[0].posted_date == date(2026, 9, 25)
    assert digest.sent_at == datetime(2026, 9, 25, 1, 30, tzinfo=UTC)


@pytest.mark.parametrize(
    ("header", "expected"),
    [(None, None), ("not a date", None), ("Thu, 24 Sep 2026 10:00:00 -0000", date(2026, 9, 24))],
)
def test_a_missing_or_odd_date_header(header: str | None, expected: date | None) -> None:
    body = f"Titre\nSociete\nParis\n{_anchor(71)}\n"

    digest = parse_digest(_message(body, date_header=header), SENDERS)

    assert digest is not None
    assert digest.cards[0].posted_date == expected
    assert (digest.sent_at is None) == (expected is None)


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


# --------------------------------------------------------------- recommendation digests (2.3a)


@pytest.mark.parametrize(
    ("name", "count"), [("recommendation_fr_a.eml", 4), ("recommendation_fr_b.eml", 6)]
)
def test_a_recommendation_digest_yields_exactly_its_anchored_cards(name: str, count: int) -> None:
    digest = parse_digest(fixture(name), SENDERS)

    assert digest is not None
    assert (len(digest.cards), digest.format_changed) == (count, False)
    footers = _plain(fixture(name)).count("Voir toutes les offres d\u2019emploi:")
    assert footers == count // 2  # one per section, and none of them adds to unparsed
    assert digest.unparsed == 0


def test_a_card_after_a_section_start_keeps_its_own_fields() -> None:
    section = "https://www.linkedin.com/comm/jobs/search-results/?keywords=x&otpToken=SECRET"
    body = (
        "\u00c9largissez votre recherche\n\n"
        "Recommandations bas\u00e9es sur votre activit\u00e9.\n\n"
        f"Offres d\u2019emploi Nuage\n{section}\n\n"
        f"Architecte A\nSociete A\n75015\n{_anchor(101)}\n"
        "---------------------------------------------------------\n  \n\n"
        f"Voir toutes les offres d\u2019emploi: {section}{'&trk=x' * 60}\n\n  \n\n"
        f"Offres d\u2019emploi Hybride\n{section}\n\n"
        f"Architecte B\nSociete B\nParis\nPostulez avec un CV et un profil\n{_anchor(102)}\n"
    )

    digest = parse_digest(_message(body, sender="LinkedIn <jobs-noreply@linkedin.com>"), SENDERS)

    assert digest is not None
    assert digest.unparsed == 0
    assert [(c.native_id, c.title, c.company, c.location) for c in digest.cards] == [
        ("101", "Architecte A", "Societe A", "75015"),
        ("102", "Architecte B", "Societe B", "Paris"),
    ]


@pytest.mark.parametrize(
    "noise", ["Postulez avec un CV et un profil", "Apply with resume & profile"]
)
def test_the_apply_with_resume_line_is_noise(noise: str) -> None:
    body = f"Architecte A\nSociete A\nParis\n{noise}\n{_anchor(111)}\n"

    digest = parse_digest(_message(body), SENDERS)

    assert digest is not None
    assert [(c.title, c.company, c.location) for c in digest.cards] == [
        ("Architecte A", "Societe A", "Paris")
    ]


def test_a_line_holding_a_url_is_never_a_field() -> None:
    body = f"Architecte A\nSociete A\nParis\nVoir aussi http://example.test/x\n{_anchor(121)}\n"

    digest = parse_digest(_message(body), SENDERS)

    assert digest is not None
    assert [c.location for c in digest.cards] == ["Paris"]


def test_a_two_line_card_is_unparsed() -> None:
    body = (
        f"Architecte A\nSociete A\nParis\n{_anchor(131)}\n-----\n"
        f"Architecte B\nSociete B\n{_anchor(132)}\n"
    )

    digest = parse_digest(_message(body), SENDERS)

    assert digest is not None
    assert [card.native_id for card in digest.cards] == ["131"]
    assert digest.unparsed == 1
    assert digest.format_changed


# ------------------------------------------------------ exactly three significant lines (2.3a)


def test_the_location_less_variant_card_is_unparsed_deliberately() -> None:
    digest = parse_digest(fixture("alert_fr_variant.eml"), SENDERS)

    assert digest is not None
    assert [(c.native_id, c.title, c.company, c.location) for c in digest.cards] == [
        ("4000000401", "Architecte Donnees Senior F/H", "Maree Conseil", "Lyon")
    ]
    assert digest.unparsed == 1  # 4000000402 has no location line
    assert digest.format_changed
    assert digest.sent_at == datetime(2026, 9, 22, 6, 10, tzinfo=UTC)


@pytest.mark.parametrize(
    "heading",
    [
        "Offres d’emploi Nuage",
        "Offres d'emploi similaires à Architecte",
        "Votre alerte Emploi pour Architecte",
        "De nouvelles offres d'emploi correspondent",
        "Élargissez votre recherche",
        "Recommandations basées sur votre activité.",
        "Voir toutes les offres d’emploi",
        "Your job alert for Architect",
        "New jobs match your preferences.",
        "Jobs similar to Architect at Example",
        "Jobs for you",
        "Recommended for you",
    ],
)
def test_a_two_line_card_under_a_heading_is_unparsed_not_shifted(heading: str) -> None:
    body = f"{heading}\n\nArchitecte A\nSociete A\n{_anchor(141)}\n"

    digest = parse_digest(_message(body), SENDERS)

    assert digest is not None
    assert (digest.cards, digest.unparsed, digest.format_changed) == ((), 1, True)


@pytest.mark.parametrize("extra", ["Temps plein", "Nouveau", "CDI · Hybride"])
def test_an_unknown_extra_line_makes_the_card_unparsed(extra: str) -> None:
    body = f"Architecte A\nSociete A\nParis\n{extra}\n{_anchor(151)}\n"

    digest = parse_digest(_message(body), SENDERS)

    assert digest is not None
    assert (digest.cards, digest.unparsed) == ((), 1)


@pytest.mark.parametrize(
    "link", ["www.linkedin.com/comm/jobs/search", "linkedin.com/jobs/collections", "HTTP://x.test"]
)
def test_a_line_holding_a_scheme_less_link_is_never_a_field(link: str) -> None:
    body = f"Architecte A\nSociete A\nParis\n{link}\n{_anchor(161)}\n"

    digest = parse_digest(_message(body), SENDERS)

    assert digest is not None
    assert [c.location for c in digest.cards] == ["Paris"]


def test_a_digest_without_a_text_part_keeps_its_date() -> None:
    digest = parse_digest(_message(None), SENDERS)

    assert digest is not None
    assert digest.sent_at == datetime(2026, 9, 25, 1, 30, tzinfo=UTC)


@pytest.mark.parametrize(
    "header", ["Thu, 24 Sep 99999 10:00:00 +0000", "Fri, 31 Dec 9999 23:59:59 -2359"]
)
def test_an_out_of_range_date_header_is_no_date(header: str) -> None:
    body = f"Titre\nSociete\nParis\n{_anchor(171)}\n"

    digest = parse_digest(_message(body, date_header=header), SENDERS)

    assert digest is not None
    assert (digest.sent_at, digest.cards[0].posted_date) == (None, None)


# ------------------------------------------ people, button and saved-job lines (2.3a, pass 2)


@pytest.mark.parametrize(
    "people",
    [
        "1 ancien collègue",
        "3 anciens collègues",
        "2 anciens collegues",
        "1 former colleague",
        "4 former colleagues",
        "5 alumni",
        "12 school alumni",
        "1 ancien élève",
        "1 ancienne élève",
        "3 anciens élèves",
        "2 anciennes élèves",
        "1 relation",
    ],
)
def test_a_people_line_under_the_location_is_noise(people: str) -> None:
    body = f"Architecte A\nSociete A\nParis, Île-de-France, France\n\n{people}\n{_anchor(181)}\n"

    digest = parse_digest(_message(body), SENDERS)

    assert digest is not None
    assert [(c.title, c.company, c.location) for c in digest.cards] == [
        ("Architecte A", "Societe A", "Paris, Île-de-France, France")
    ]


@pytest.mark.parametrize("button", ["Postuler maintenant", "Apply now", "APPLY NOW"])
def test_the_apply_button_line_is_noise(button: str) -> None:
    body = (
        f"Architecte A\nSociete A\nParis\n{_anchor(191)}\n{button}\n"
        "https://www.linkedin.com/comm/jobs/view/191/apply?otpToken=SECRET\n"
        f"Architecte B\nSociete B\nLyon\n{_anchor(192)}\n"
    )

    digest = parse_digest(_message(body), SENDERS)

    assert digest is not None
    assert [(c.native_id, c.title, c.location) for c in digest.cards] == [
        ("191", "Architecte A", "Paris"),
        ("192", "Architecte B", "Lyon"),
    ]


@pytest.mark.parametrize(
    "opening",
    [
        "Plus de 30 nouvelles offres d’emploi correspondent à vos préférences.",
        "Plus de 1 000 nouvelles offres d'emploi correspondent à vos préférences.",
        "More than 30 new jobs match your preferences.",
        "Votre offre d’emploi enregistrée chez Orme Conseil est toujours disponible.",
        "Votre offre d'emploi enregistrée chez Orme Conseil est toujours disponible.",
        "Vos autres offres d’emploi enregistrées",
        "Your saved job at Orme Conseil is still available",
        "Your other saved jobs",
    ],
)
def test_a_header_or_saved_job_line_is_never_a_field(opening: str) -> None:
    body = f"{opening}\nArchitecte A\nSociete A\nParis\n{_anchor(201)}\n"

    digest = parse_digest(_message(body), SENDERS)

    assert digest is not None
    assert [(c.title, c.company, c.location) for c in digest.cards] == [
        ("Architecte A", "Societe A", "Paris")
    ]


@pytest.mark.parametrize(
    "title",
    ["Plus de 10 ans d'experience - Architecte", "Plus de Data Architecte", "More than code"],
)
def test_a_title_merely_starting_with_plus_de_is_still_a_field(title: str) -> None:
    body = f"{title}\nSociete A\nParis\n{_anchor(211)}\n"

    digest = parse_digest(_message(body), SENDERS)

    assert digest is not None
    assert [c.title for c in digest.cards] == [title]
    assert digest.unparsed == 0


def test_the_saved_jobs_reminder_reads_both_cards() -> None:
    digest = parse_digest(fixture("saved_jobs_reminder_fr.eml"), SENDERS)

    assert digest is not None
    assert (digest.kind, len(digest.cards), digest.unparsed) == ("digest", 2, 0)
    assert not any(card.title.startswith(("Votre", "Vos", "Postuler")) for card in digest.cards)


# ---------------------------------------- badges, ages, salaries and header shapes (2.3a, pass 3)


@pytest.mark.parametrize(
    "noise",
    [
        "Promu",
        "Promoted",
        "Sponsorisé",
        "SPONSORED",
        "il y a 2 jours",
        "il y a 1 jour",
        "il y a 5 minutes",
        "il y a 3 heures",
        "il y a 2 semaines",
        "il y a 1 mois",
        "Publié il y a 3 heures",
        "2 days ago",
        "1 minute ago",
        "4 hours ago",
        "1 week ago",
        "3 months ago",
        "Posted 1 week ago",
        "60 000 € - 80 000 €",
        "60 000 € – 80 000 €",
        "€60K – €80K",
        "$120K/yr",
        "£45,000 - £55,000 per year",
        "EUR 70K - EUR 90K",
        "65 000 € par an",
        "90 USD/h",
        "1 school alum",
        "1 alumnus",
        "3 school alumni",
    ],
)
def test_a_known_card_badge_is_noise(noise: str) -> None:
    body = f"Architecte A\nSociete A\nParis\n{noise}\n{_anchor(221)}\n"

    digest = parse_digest(_message(body), SENDERS)

    assert digest is not None
    assert [(c.title, c.company, c.location) for c in digest.cards] == [
        ("Architecte A", "Societe A", "Paris")
    ]


@pytest.mark.parametrize(
    "title",
    [
        "Architecte Solutions - jusqu'à 80 000 €",
        "Senior Architect, $120K base plus equity",
        "60 000 € pour un Architecte",
    ],
)
def test_a_title_holding_an_amount_in_a_sentence_is_still_a_field(title: str) -> None:
    body = f"{title}\nSociete A\nParis\n{_anchor(231)}\n"

    digest = parse_digest(_message(body), SENDERS)

    assert digest is not None
    assert [c.title for c in digest.cards] == [title]


@pytest.mark.parametrize(
    "opening",
    [
        "30 new jobs match your preferences.",
        "1 new job matches your preferences.",
        "1 nouvelle offre d’emploi correspond à vos préférences.",
        "12 nouvelles offres d’emploi correspondent à vos préférences.",
    ],
)
def test_a_counted_header_without_plus_de_is_never_a_field(opening: str) -> None:
    body = f"{opening}\nArchitecte A\nSociete A\nParis\n{_anchor(241)}\n"

    digest = parse_digest(_message(body), SENDERS)

    assert digest is not None
    assert [c.title for c in digest.cards] == ["Architecte A"]


@pytest.mark.parametrize(
    "opening",
    [
        unicodedata.normalize("NFD", "Élargissez votre recherche"),
        "Offres dʼemploi Nuage",
        "Offres d‘emploi Nuage",
        unicodedata.normalize("NFD", "Vos autres offres d’emploi enregistrées"),
    ],
)
def test_an_opening_is_recognised_whatever_its_accents_or_apostrophe(opening: str) -> None:
    body = f"{opening}\nArchitecte A\nSociete A\nParis\n{_anchor(251)}\n"

    digest = parse_digest(_message(body), SENDERS)

    assert digest is not None
    assert [c.title for c in digest.cards] == ["Architecte A"]


def test_a_company_named_like_a_domain_stays_a_field() -> None:
    body = f"Architecte A\nJobs.com\nParis\n{_anchor(261)}\n"

    digest = parse_digest(_message(body), SENDERS)

    assert digest is not None
    assert [c.company for c in digest.cards] == ["Jobs.com"]


def test_a_scheme_less_web_address_is_dropped() -> None:
    body = f"Architecte A\nSociete A\nParis\nwww.example.com/x\n{_anchor(262)}\n"

    digest = parse_digest(_message(body), SENDERS)

    assert digest is not None
    assert [c.location for c in digest.cards] == ["Paris"]


def test_an_unknown_sibling_line_in_the_header_block_is_dropped_with_it() -> None:
    body = (
        "Votre alerte Emploi pour Architecte (France)\n"
        "Gérer vos alertes\n\n"
        f"Architecte A\nSociete A\nParis\n{_anchor(271)}\n"
        f"Architecte B\nSociete B\nLyon\n{_anchor(272)}\n"
    )

    digest = parse_digest(_message(body), SENDERS)

    assert digest is not None
    assert [(c.native_id, c.title) for c in digest.cards] == [
        ("271", "Architecte A"),
        ("272", "Architecte B"),
    ]
    assert digest.unparsed == 0


def test_the_header_block_is_dropped_in_the_first_region_only() -> None:
    body = (
        f"Architecte A\nSociete A\nParis\n{_anchor(281)}\n"
        "Votre alerte Emploi pour Architecte (France)\nGérer vos alertes\n\n"
        f"Architecte B\nSociete B\nLyon\n{_anchor(282)}\n"
    )

    digest = parse_digest(_message(body), SENDERS)

    assert digest is not None
    assert [c.native_id for c in digest.cards] == ["281"]
    assert digest.unparsed == 1  # "Gérer vos alertes" is unknown there: loud, not shifted


def test_a_header_block_without_a_following_block_is_kept() -> None:
    body = f"Votre alerte Emploi pour Architecte\nArchitecte A\nSociete A\nParis\n{_anchor(291)}\n"

    digest = parse_digest(_message(body), SENDERS)

    assert digest is not None
    assert [c.title for c in digest.cards] == ["Architecte A"]


def test_an_unauthenticated_message_keeps_its_date() -> None:
    body = f"Titre\nSociete\nParis\n{_anchor(301)}\n"

    digest = parse_digest(_message(body, auth=()), SENDERS)

    assert digest is not None
    assert (digest.kind, digest.sent_at) == (
        "unauthenticated",
        datetime(2026, 9, 25, 1, 30, tzinfo=UTC),
    )


def test_a_notice_keeps_its_date() -> None:
    digest = parse_digest(_message("Rien a voir ici.\n"), SENDERS)

    assert digest is not None
    assert (digest.kind, digest.sent_at) == ("not_digest", datetime(2026, 9, 25, 1, 30, tzinfo=UTC))


@pytest.mark.parametrize(
    "header",
    [
        "ELARGISSEZ VOTRE RECHERCHE",
        "Elargissez votre recherche",
        "Élargissez votre recherche",
        "Recommandations basées sur votre activité.",
        "RECOMMANDATIONS BASEES SUR VOTRE ACTIVITE",
        "Plus de 30 nouvelles offres d’emploi correspondent à vos préférences.",
    ],
)
def test_quick_fix_qf_1_folds_accents_and_compatibility_spaces_before_matching(
    header: str,
) -> None:
    body = f"{header}\nArchitecte A\nSociete A\nParis\n{_anchor(271)}\n"

    digest = parse_digest(_message(body), SENDERS)

    assert digest is not None
    assert [(c.title, c.company) for c in digest.cards] == [("Architecte A", "Societe A")]


@pytest.mark.parametrize(
    "company", ["Jobs for Youth", "Jobs For You SAS", "Offres d'emploi chez X"]
)
def test_quick_fix_qf_1_a_company_starting_like_a_layout_line_stays_a_field(company: str) -> None:
    body = f"Architecte A\n{company}\nParis\n{_anchor(281)}\n"

    digest = parse_digest(_message(body), SENDERS)

    assert digest is not None
    assert [c.company for c in digest.cards] == [company]
