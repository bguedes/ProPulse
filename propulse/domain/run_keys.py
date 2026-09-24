"""Run keys (AD-8), shared by every stage.

A stage's run key is ``short_hash(stage | offer_id | input_hash | config_version)``, where
``config_version`` folds the prompt version and the output fields of the role's chain. A forced
re-run of inputs already run under a key gets a fresh key of its own, derived from that key
and a nonce, so the run is stored as a new row while the cache key stays the same.
"""

from typing import Final
from uuid import UUID

from propulse.domain.hashing import short_hash

KEY_SEPARATOR: Final = "|"
FORCE_MARKER: Final = "force"


def config_version(prompt_version: str, chain_version: str) -> str:
    """The configuration's short hash: the prompt version and the role's chain rows."""
    return short_hash(KEY_SEPARATOR.join((prompt_version, chain_version)))


def stage_run_key(stage: str, offer_id: UUID, input_hash: str, config: str) -> str:
    """``short_hash(stage | offer_id | input_hash | config_version)`` (AD-8)."""
    return short_hash(KEY_SEPARATOR.join((stage, str(offer_id), input_hash, config)))


def forced_run_key(cache_key: str, nonce: str) -> str:
    """The key of a forced re-run of inputs already run under ``cache_key``."""
    return short_hash(KEY_SEPARATOR.join((cache_key, FORCE_MARKER, nonce)))
