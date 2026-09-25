"""The settings port: Bruno's preferences, one JSON document per key (story 2.5, AD-23).

A key such as ``ui`` names one document; writing it replaces the previous one. The store
validates nothing beyond JSON: each reader validates the document of its own key.
"""

from collections.abc import Mapping
from typing import Protocol

from pydantic import JsonValue


class SettingsRepository(Protocol):
    """Bruno's settings, by key."""

    def read(self, key: str) -> JsonValue | None:
        """The document stored under ``key``, or ``None`` when there is none.

        Raises:
            StoreError: The store could not be read, or the row is not JSON.
        """
        ...

    def write(self, key: str, value: JsonValue) -> None:
        """Store ``value`` under ``key``, replacing any previous document.

        Raises:
            StoreError: It could not be written; nothing was.
        """
        ...

    def update(
        self, key: str, patch: Mapping[str, JsonValue]
    ) -> tuple[JsonValue | None, dict[str, JsonValue]]:
        """Merge ``patch`` into the JSON object under ``key``, in one transaction.

        A missing document, or one that is not a JSON object, is replaced by ``patch``.

        Returns:
            The previous document (``None`` when there was none) and the stored object.

        Raises:
            StoreError: It could not be read or written; nothing was.
        """
        ...
