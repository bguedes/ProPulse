"""The one short-hash helper: blake2s, lowercase hex, truncated to 16 characters.

Stdout and the audit envelope carry these hashes instead of offer text, CV content or drafted
answers.
"""

import hashlib
from typing import Final

SHORT_HASH_LENGTH: Final = 16
_ENCODING: Final = "utf-8"


def short_hash(data: str | bytes) -> str:
    """Hash ``data`` with blake2s and keep the first 16 hex characters.

    Args:
        data: The content to fingerprint; a ``str`` is encoded as UTF-8 first.

    Returns:
        16 lowercase hexadecimal characters.
    """
    raw = data.encode(_ENCODING) if isinstance(data, str) else data
    return hashlib.blake2s(raw).hexdigest()[:SHORT_HASH_LENGTH]
