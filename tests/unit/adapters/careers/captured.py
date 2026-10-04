"""The captured careers fixtures (story 8.5), and the changed shapes derived from them.

``tests/fixtures/careers/captured/`` holds what ``scripts/capture_careers_fixtures.py`` read
from the live sources, anonymised before commit (story 7.4, ``ANONYMISED.md``): fictitious
employers on ``.example`` hosts, with a ``manifest.json`` naming each file's URL. Their
registry entries are :data:`REGISTRY`. Each ``changed_*`` function derives, from one captured
file, the shape a site that changed would answer: the same answer with the one thing its
reader relies on renamed or removed.
"""

import json
import re
from functools import cache
from pathlib import Path

from propulse.domain.careers import FetchResult, FetchStatus
from propulse.domain.employers import AtsKind, Employer
from propulse.domain.resolution import Candidate

CAPTURED = Path(__file__).resolve().parents[3] / "fixtures" / "careers" / "captured"
EMPTY_URLSET = (
    b'<?xml version="1.0" encoding="UTF-8"?>'
    b'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"></urlset>'
)
NORTHWIND_HOST = "northwind.wd103.myworkdayjobs.example"
REGISTRY: dict[str, Employer] = {
    entry.name: entry
    for entry in (
        Employer(
            name="Contoso Group",
            aliases=("Contoso Group",),
            kind=AtsKind.SUCCESSFACTORS,
            sitemaps=("https://careers.contoso.example/sitemap.xml",),
        ),
        Employer(
            name="Northwind Consulting",
            aliases=("Northwind Consulting",),
            kind=AtsKind.WORKDAY,
            host=NORTHWIND_HOST,
            tenant="northwind",
            sites=("NorthwindCareers", "NorthwindLeadershipCareers"),
        ),
        Employer(
            name="Fabrikam Advisory",
            aliases=("Fabrikam Advisory",),
            kind=AtsKind.PHENOM,
            sitemaps=("https://careers.fabrikam.example/global/en/sitemap_index.xml",),
        ),
        Employer(
            name="Tailspin Systems",
            aliases=("Tailspin Systems",),
            kind=AtsKind.PHENOM,
            sitemaps=("https://careers.tailspin.example/fr/fr/sitemap_index.xml",),
        ),
    )
}
"""The fictitious employers the anonymised captures belong to, as registry entries."""
_JOB_SEGMENT = re.compile(rb"/job/")
_LD_BLOCK = re.compile(rb"<script[^>]*application/ld\+json[^>]*>.*?</script>", re.DOTALL | re.I)
_BODY = re.compile(rb"<body\b[^>]*>.*</body>", re.DOTALL | re.I)


@cache
def manifest() -> dict[str, dict[str, str]]:
    """Each captured file's entry: its ``url``, and its ``board`` for a board list."""
    files: dict[str, dict[str, str]] = json.loads((CAPTURED / "manifest.json").read_bytes())[
        "files"
    ]
    return files


def body(name: str) -> bytes:
    """The captured file ``name``."""
    return (CAPTURED / name).read_bytes()


def url(name: str) -> str:
    """The URL ``name`` was read from."""
    return manifest()[name]["url"]


def board(kind: AtsKind) -> Employer:
    """A registry-free entry for the public board captured for ``kind``."""
    slug = manifest()[f"{kind.value}_board.json"]["board"]
    return Employer(name=slug, aliases=(slug,), kind=kind, board=slug)


def ok(at: str, data: bytes, content_type: str = "text/html; charset=utf-8") -> FetchResult:
    """A read of ``at`` that answered ``data``."""
    return FetchResult(at, FetchStatus.OK, body=data, final_url=at, content_type=content_type)


def candidate(at: str) -> Candidate:
    """A candidate whose URL is ``at``."""
    return Candidate(1, "captured", None, at, 900)


def _json(name: str) -> object:
    document: object = json.loads(body(name))
    return document


def _dump(document: object) -> bytes:
    return json.dumps(document).encode("utf-8")


def changed_sitemap(name: str) -> bytes:
    """A sitemap whose URLs no longer have a ``/job/`` segment: no URL reads as a posting."""
    return _JOB_SEGMENT.sub(b"/opening/", body(name))


def changed_page_ld(name: str) -> bytes:
    """A posting page whose JSON-LD no longer names ``JobPosting``."""
    return body(name).replace(b'"JobPosting"', b'"WebPage"')


def changed_page_shell(name: str) -> bytes:
    """A posting page rendered client-side: no JSON-LD, an empty ``<body>``."""
    return _BODY.sub(b"<body></body>", _LD_BLOCK.sub(b"", body(name)))


def renamed(name: str, old: str, new: str, *, inside: str | None = None) -> bytes:
    """A JSON answer with each object's key ``old`` renamed ``new``.

    Args:
        name: The captured file.
        old: The key renamed.
        new: Its new name.
        inside: The top-level key of the list whose objects are changed; ``None`` for the
            answer itself, or each object of a top-level list.
    """
    document = _json(name)

    def rename(entry: object) -> object:
        if not isinstance(entry, dict):
            return entry
        return {(new if key == old else key): value for key, value in entry.items()}

    if inside is not None and isinstance(document, dict):
        items = document.get(inside)
        changed = [rename(item) for item in items] if isinstance(items, list) else items
        return _dump({**document, inside: changed})
    if isinstance(document, list):
        return _dump([rename(item) for item in document])
    return _dump(rename(document))


def without(name: str, *keys: str, inside: str | None = None) -> bytes:
    """A JSON answer whose objects (at ``inside``, or the answer itself) lack ``keys``."""
    document = _json(name)

    def strip(entry: object) -> object:
        if not isinstance(entry, dict):
            return entry
        return {key: value for key, value in entry.items() if key not in keys}

    if inside is not None and isinstance(document, dict):
        items = document.get(inside)
        return _dump({**document, inside: [strip(item) for item in items or []]})
    return _dump(strip(document))
