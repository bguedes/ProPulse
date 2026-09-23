"""LLM adapter: the gateway and its local and cloud providers.

Imported only by ``propulse.main``. It calls model SDKs directly and never through a
LangChain model client, LangGraph, ``keyring``, ``playwright`` or ``companion``.
"""
