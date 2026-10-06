"""Driver adapter: the container-side client for the companion loopback protocol.

Imported only by the composition root. It speaks to the companion over the network and never
imports ``companion``, ``playwright``, ``keyring``, LangGraph or LangChain.
"""

from propulse.adapters.driver.client import DRIVER_TIMEOUT_SECONDS, CompanionFormDriver
from propulse.adapters.driver.status import CompanionStatusClient

__all__ = ["DRIVER_TIMEOUT_SECONDS", "CompanionFormDriver", "CompanionStatusClient"]
