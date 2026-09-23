"""UUIDv7 identifiers (RFC 9562), because Python 3.13 has no ``uuid.uuid7``.

Layout: 48 bits of Unix time in milliseconds, the version nibble ``7``, 12 bits ``rand_a``,
the RFC variant ``0b10`` and 62 bits ``rand_b``. The 74 random bits are treated as one
counter within a millisecond (RFC 9562 section 6.2, method 2): a second id in the same
millisecond, or after the clock stepped back, increments the previous one, so ids made by
this process are strictly increasing. When the counter overflows, the timestamp advances by
one millisecond.
"""

import secrets
import threading
import time
import uuid
from typing import Final

_RANDOM_BITS: Final = 74
_RAND_B_BITS: Final = 62
_RAND_A_MASK: Final = (1 << 12) - 1
_RAND_B_MASK: Final = (1 << _RAND_B_BITS) - 1
_RANDOM_LIMIT: Final = 1 << _RANDOM_BITS
_MAX_UNIX_MS: Final = (1 << 48) - 1
_VERSION: Final = 0x7
_VARIANT: Final = 0b10
_NS_PER_MS: Final = 1_000_000


class _Sequence:
    """The last ``(milliseconds, random)`` pair handed out, behind a lock."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._last_ms = -1
        self._last_random = 0

    def next(self, unix_ms: int) -> tuple[int, int]:
        """Return the pair for the next id, strictly greater than the previous one.

        Raises:
            ValueError: The counter overflowed in the last representable millisecond.
        """
        with self._lock:
            if unix_ms > self._last_ms:
                ms, random = unix_ms, secrets.randbits(_RANDOM_BITS)
            else:
                ms, random = self._last_ms, self._last_random + 1
                if random >= _RANDOM_LIMIT:
                    if ms >= _MAX_UNIX_MS:
                        raise ValueError("the UUIDv7 timestamp would exceed 48 bits")
                    ms, random = ms + 1, secrets.randbits(_RANDOM_BITS)
            self._last_ms, self._last_random = ms, random
            return ms, random


_SEQUENCE: Final = _Sequence()


def uuid7(unix_ms: int | None = None) -> uuid.UUID:
    """Make a UUIDv7 that sorts after every id this process made before.

    Args:
        unix_ms: The timestamp in Unix milliseconds; the system clock by default.

    Returns:
        A version 7, RFC 9562 variant UUID.

    Raises:
        ValueError: ``unix_ms`` is negative or does not fit in 48 bits, or the counter
            overflowed in the last representable millisecond.
    """
    now = time.time_ns() // _NS_PER_MS if unix_ms is None else unix_ms
    if not 0 <= now <= _MAX_UNIX_MS:
        raise ValueError("unix_ms must fit in 48 unsigned bits")
    ms, random = _SEQUENCE.next(now)
    rand_a = (random >> _RAND_B_BITS) & _RAND_A_MASK
    rand_b = random & _RAND_B_MASK
    value = (ms << 80) | (_VERSION << 76) | (rand_a << 64) | (_VARIANT << 62) | rand_b
    return uuid.UUID(int=value)
