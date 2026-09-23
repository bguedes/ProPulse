"""Driver adapter: the container-side client for the companion loopback protocol.

Imported only by ``propulse.main``. It speaks to the companion over the network and never
imports ``companion``, ``playwright``, ``keyring``, LangGraph or LangChain.
"""
