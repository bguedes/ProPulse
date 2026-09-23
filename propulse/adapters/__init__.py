"""Adapters ring: everything that touches the outside world, behind a port.

Only ``propulse.main``, the composition root, may import this package. Adapters never
import LangGraph, a LangChain model client, ``keyring``, ``playwright`` or ``companion``.
"""
