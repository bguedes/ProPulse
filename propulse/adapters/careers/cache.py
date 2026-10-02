"""The careers fetcher's sitemap cache: plain files under ``<data_dir>/cache/careers/``.

Only public sitemaps are cached, never a posting. Each entry is two files named by a hash of its
URL: the body, and a JSON sidecar holding the URL, the ``ETag``, the ``Last-Modified`` value and
when it was fetched. Both are written to a temporary file then moved into place, so a crash
leaves the previous entry or none. An unreadable or malformed entry is a miss, never an error.
"""

import hashlib
import json
import os
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Final

BODY_SUFFIX: Final = ".body"
META_SUFFIX: Final = ".json"
KEY_LENGTH: Final = 32


@dataclass(frozen=True)
class CachedSitemap:
    """One cached sitemap.

    Attributes:
        url: The URL it was asked for.
        body: The body last received with a 200.
        etag: Its ``ETag``, if the host sent one.
        last_modified: Its ``Last-Modified``, if the host sent one.
        fetched_at: When it was last fetched or revalidated, timezone-aware.
    """

    url: str
    body: bytes
    etag: str | None
    last_modified: str | None
    fetched_at: datetime

    def is_fresh(self, now: datetime, ttl: timedelta) -> bool:
        """Whether it may be served without a request: fetched less than ``ttl`` before ``now``.

        An entry dated in the future is stale: the clock moved, so it is revalidated.
        """
        age = now - self.fetched_at
        return timedelta(0) <= age < ttl

    def conditional_headers(self) -> dict[str, str]:
        """``If-None-Match`` and ``If-Modified-Since`` for a revalidation."""
        headers: dict[str, str] = {}
        if self.etag:
            headers["If-None-Match"] = self.etag
        if self.last_modified:
            headers["If-Modified-Since"] = self.last_modified
        return headers


def _key(url: str) -> str:
    return hashlib.sha256(url.encode("utf-8")).hexdigest()[:KEY_LENGTH]


def _write_atomically(path: Path, data: bytes) -> None:
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_bytes(data)
    os.replace(temporary, path)


def validator_or_none(value: object) -> str | None:
    """``value`` when it can be sent back as a validator: a non-empty ASCII string.

    httpx encodes request headers as ASCII, so a non-ASCII ``ETag`` or ``Last-Modified`` is
    dropped rather than kept to fail the revalidation.
    """
    return value if isinstance(value, str) and value and value.isascii() else None


class SitemapCache:
    """Reads and writes cached sitemaps in one directory, created on the first write."""

    def __init__(self, directory: Path) -> None:
        """Bind the cache to ``directory``."""
        self._directory = directory

    @property
    def directory(self) -> Path:
        """Where the entries live."""
        return self._directory

    def _paths(self, url: str) -> tuple[Path, Path]:
        key = _key(url)
        return self._directory / f"{key}{BODY_SUFFIX}", self._directory / f"{key}{META_SUFFIX}"

    def load(self, url: str) -> CachedSitemap | None:
        """The entry for ``url``, or ``None`` when absent, unreadable or malformed."""
        body_path, meta_path = self._paths(url)
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            body = body_path.read_bytes()
        except (OSError, ValueError):  # absent, unreadable, or not JSON
            return None
        if not isinstance(meta, dict) or meta.get("url") != url:
            return None
        try:
            fetched_at = datetime.fromisoformat(str(meta.get("fetched_at")))
        except ValueError:
            return None
        if fetched_at.tzinfo is None:
            return None
        return CachedSitemap(
            url=url,
            body=body,
            etag=validator_or_none(meta.get("etag")),
            last_modified=validator_or_none(meta.get("last_modified")),
            fetched_at=fetched_at,
        )

    def store(self, entry: CachedSitemap) -> None:
        """Write ``entry``, body first, replacing any previous one.

        Raises:
            OSError: The directory or a file could not be written.
        """
        self._directory.mkdir(parents=True, exist_ok=True)
        body_path, meta_path = self._paths(entry.url)
        meta = {
            "url": entry.url,
            "etag": entry.etag,
            "last_modified": entry.last_modified,
            "fetched_at": entry.fetched_at.isoformat(),
        }
        _write_atomically(body_path, entry.body)
        _write_atomically(meta_path, json.dumps(meta, sort_keys=True).encode("utf-8"))
