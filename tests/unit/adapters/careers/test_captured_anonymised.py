"""Story 7.4: the captured careers fixtures name none of the real employers they came from.

The captures were anonymised before commit (``tests/fixtures/careers/captured/ANONYMISED.md``).
The original company names are listed below as SHA-256 digests. That only keeps this file from
spelling them out: it protects nothing, since short public words are trivially reversed.

Each fixture is read raw, HTML-unescaped and percent-decoded, and a JSON fixture also as its
decoded strings and keys; each reading is NFKD-normalised, lower-cased and cut into Unicode
letter-and-digit runs. A name of four letters or more is looked for inside every run (so a
Workday site or a host that embeds it is found), a three-letter name only as a whole run, and a
name of several words in consecutive runs. The fixtures must also hold no e-mail address and no
phone number, and every URL in the manifest must be on a ``.example`` host or a public ATS API.
"""

import hashlib
import html
import json
import re
import unicodedata
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import unquote, urlsplit

import pytest

from propulse.domain.employers import ATS_API_HOSTS
from tests.unit.adapters.careers.captured import CAPTURED, manifest

WHOLE_RUN_ONLY = 3
"""A name this short matches only a whole run: inside longer runs it would be noise."""
REAL_NAMES: dict[int, frozenset[str]] = {
    3: frozenset({"409a55737b7ee85e461db4d2f50a673023c8aaf6a707a0531c813859adc2a0c0"}),
    6: frozenset(
        {
            "3dba2d2e96e3a37e36af293826144bf2fcf6e54b279558e8f571acf707881cef",
            "9d96d9d5b1addd7e7e6119a23b1e5b5f68545312bfecb21d1cdc6af22b8628b8",
            "7d3194f79e645c42e4396dda38be04766810ec6a00d00aced3ffc2a0a1f1a9ef",
        }
    ),
    7: frozenset(
        {
            "166764bafa8b3695d3a6658345e66c45774e530a91a9025830a732c9bd88b203",
            "2b78da3dc866654e6ea7cb2f654df44746b6f02876acbb2a05726ab3d915e47e",
        }
    ),
    9: frozenset(
        {
            "4d748ebd71af03a7c325a5ecef86e3768b71597ba3c08dc26624bfdbd84a0a34",
            "f55a85b2f2eb0790b99de47ae3e845fb3132aa8a892354ef4acb332a9473eeb9",
        }
    ),
}
"""The single-word company names, by length, a Workday tenant alias among them."""
REAL_PHRASES: dict[int, frozenset[str]] = {
    2: frozenset({"88f54292e9945736d5fadefe22592c3996e637967c1ee81bb2b65ad775ad9665"}),
    3: frozenset({"fb54b462da6e1698e3faec12babe332fbe69cedc7c4c5b1acc873988f3bb4fb5"}),
}
"""The long-form company names, by number of words, the words joined by one space."""
_RUN = re.compile(r"[^\W_]+")
EMAIL = re.compile(r"[\w.%+-]+@[\w-]+(?:\.[\w-]+)*\.[a-z]{2,}", re.IGNORECASE)
PHONE = re.compile(
    r"tel:|\+\d{1,3}[ .-]?\(?\d{1,4}\)?(?:[ .-]\d{2,4}){2,}|\b0[1-9](?:[ .-]\d{2}){4}\b"
)
NOTES = "ANONYMISED.md"
"""What was changed and the procedure: documentation, not a fixture."""
LOCAL_SUFFIX = ".local.md"
"""A local, git-ignored note beside the captures (the capture script's docstring): never read."""
FIXTURES = sorted(
    path
    for path in CAPTURED.rglob("*")
    if path.is_file() and path.name != NOTES and not path.name.endswith(LOCAL_SUFFIX)
)


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _strings(document: object) -> Iterator[str]:
    """Every string, key or value, inside a decoded JSON document."""
    if isinstance(document, str):
        yield document
    elif isinstance(document, dict):
        for key, value in document.items():
            yield str(key)
            yield from _strings(value)
    elif isinstance(document, list):
        for item in document:
            yield from _strings(item)


def readings(text: str, *, is_json: bool = False) -> list[str]:
    """``text`` as written, HTML-unescaped, percent-decoded, and as its JSON strings."""
    unescaped = html.unescape(text)
    found = [text, unescaped, unquote(unescaped)]
    if is_json:
        decoded = "\n".join(_strings(json.loads(text)))
        found += [decoded, unquote(html.unescape(decoded))]
    return found


def _runs(text: str) -> list[str]:
    folded = unicodedata.normalize("NFKD", text).lower()
    plain = "".join(char for char in folded if not unicodedata.combining(char))
    return _RUN.findall(plain)


def hits(text: str, names: dict[int, frozenset[str]], phrases: dict[int, frozenset[str]]) -> int:
    """How many distinct names or phrases of ``text`` hash to one of the digests."""
    runs = _runs(text)
    distinct = set(runs)
    windows = {
        (length, run[start : start + length])
        for length in names
        for run in distinct
        for start in range(len(run) - length + 1)
        if length > WHOLE_RUN_ONLY or len(run) == length
    }
    sequences = {
        (count, " ".join(runs[start : start + count]))
        for count in phrases
        for start in range(len(runs) - count + 1)
    }
    return sum(_digest(window) in names[length] for length, window in windows) + sum(
        _digest(sequence) in phrases[count] for count, sequence in sequences
    )


def _text(path: Path) -> str:
    return path.read_bytes().decode("utf-8")


def test_the_check_finds_a_name_however_it_is_written() -> None:
    names = {9: frozenset({_digest("northwind")}), 3: frozenset({_digest("nwc")})}
    phrases = {2: frozenset({_digest("northwind consulting")})}

    for written in (
        "https://NorthwindCareers.example/x",
        "N&#111;rthwind",
        "%4Eorthwind",
        "Ｎｏｒｔｈｗｉｎｄ",
        "Nörthwind",
        "the NWC office",
        "NORTHWIND  -  Consulting",
    ):
        assert any(hits(reading, names, phrases) for reading in readings(written)), written
    assert all(hits(reading, names, phrases) == 0 for reading in readings("nwcx contoso"))
    assert hits("\n".join(readings('{"k": "N\\u006frthwind"}', is_json=True)), names, {}) > 0


def test_every_captured_file_is_checked() -> None:
    assert {path.suffix for path in FIXTURES} >= {".json", ".xml", ".html"}
    assert "manifest.json" in {path.name for path in FIXTURES}


@pytest.mark.parametrize("path", FIXTURES, ids=lambda path: path.name)
def test_no_captured_fixture_names_a_real_employer(path: Path) -> None:
    assert hits(path.name, REAL_NAMES, REAL_PHRASES) == 0
    for reading in readings(_text(path), is_json=path.suffix == ".json"):
        assert hits(reading, REAL_NAMES, REAL_PHRASES) == 0


@pytest.mark.parametrize("path", FIXTURES, ids=lambda path: path.name)
def test_no_captured_fixture_holds_an_email_address_or_a_phone_number(path: Path) -> None:
    for reading in readings(_text(path), is_json=path.suffix == ".json"):
        assert EMAIL.search(reading) is None
        assert PHONE.search(reading) is None


def test_every_manifest_url_is_on_an_example_host_or_a_public_ats_api() -> None:
    hosts = {urlsplit(entry["url"]).hostname or "" for entry in manifest().values()}

    assert hosts
    assert all(host.endswith(".example") or host in ATS_API_HOSTS for host in hosts), hosts
