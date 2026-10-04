"""The mailbox fixtures hold no personal data (story 2.3).

They are derived from the user's real digests in ``samples/``, which is git-excluded and never
committed. No fixture may name him, carry a sign-in token that looks real, or name a company
found in ``samples/``. The checks that read ``samples/`` are marked ``samples``: the default run
excludes them, so it never reads that folder; run them on demand, where ``samples/`` exists
(the user's machine), with ``uv run pytest -m samples --no-cov``.
"""

import email
import email.policy
import re
import subprocess
from email.message import EmailMessage
from pathlib import Path

import pytest

from propulse.adapters.mailbox.linkedin_digest import parse_digest
from tests.fixtures.author import AUTHOR
from tests.unit.adapters.mailbox.fake_imap import FIXTURES

REPO_ROOT = Path(__file__).resolve().parents[4]
SAMPLES = REPO_ROOT / "samples"
SENDERS = frozenset({"jobalerts-noreply@linkedin.com", "jobs-noreply@linkedin.com"})
FORBIDDEN = AUTHOR
TOKEN = re.compile(r"(otpToken|midToken|midSig)=(?!REDACTED)[A-Za-z0-9%_-]{6,}")
FIXTURE_PATHS = sorted(FIXTURES.glob("*.eml"))


def _decoded(path: Path) -> str:
    """Every header and every text part of the fixture, decoded."""
    message = email.message_from_bytes(
        path.read_bytes(), _class=EmailMessage, policy=email.policy.default
    )
    texts = [f"{name}: {value}" for name, value in message.items()]
    for part in message.walk():
        if part.get_content_maintype() == "text":
            content = part.get_content()
            texts.append(content if isinstance(content, str) else "")
    return "\n".join(texts)


def test_there_are_fixtures() -> None:
    assert len(FIXTURE_PATHS) == 13


@pytest.mark.parametrize("path", FIXTURE_PATHS, ids=lambda path: path.name)
def test_no_fixture_names_the_author(path: Path) -> None:
    assert FORBIDDEN.search(path.read_bytes().decode("utf-8", "replace")) is None
    assert FORBIDDEN.search(_decoded(path)) is None


@pytest.mark.parametrize("path", FIXTURE_PATHS, ids=lambda path: path.name)
def test_no_fixture_carries_a_real_looking_token(path: Path) -> None:
    assert TOKEN.search(_decoded(path)) is None


def _sample_companies() -> set[str]:
    companies: set[str] = set()
    for sample in SAMPLES.glob("*.eml"):
        digest = parse_digest(sample.read_bytes(), SENDERS)
        if digest is not None:
            companies.update(card.company for card in digest.cards)
    return companies


@pytest.mark.samples
@pytest.mark.skipif(not SAMPLES.is_dir(), reason="samples/ exists only on the user's machine")
@pytest.mark.parametrize("path", FIXTURE_PATHS, ids=lambda path: path.name)
def test_no_fixture_names_a_company_from_the_samples(path: Path) -> None:
    companies = _sample_companies()
    text = _decoded(path)

    assert companies
    leaked = {
        company
        for company in companies
        if re.search(rf"(?<!\w){re.escape(company)}(?!\w)", text) is not None
    }
    assert leaked == set()


def test_samples_are_never_tracked_by_git() -> None:
    try:
        tracked = subprocess.run(
            ["git", "ls-files", "--", "samples"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        pytest.skip("git is not available here")
    assert tracked.strip() == ""


@pytest.mark.samples
@pytest.mark.skipif(not SAMPLES.is_dir(), reason="samples/ exists only on the user's machine")
def test_every_sample_digest_parses_without_an_unparsed_card() -> None:
    """The leak check above reads companies from parsed cards: a dropped card would narrow it."""
    unparsed: dict[str, int] = {}
    for sample in sorted(SAMPLES.glob("*.eml")):
        digest = parse_digest(sample.read_bytes(), SENDERS)
        if digest is not None and digest.kind == "digest":
            unparsed[sample.name] = digest.unparsed

    assert unparsed
    assert {name: count for name, count in unparsed.items() if count} == {}
