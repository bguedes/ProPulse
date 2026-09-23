"""API ring: FastAPI routers, DTOs, the job event stream, the static frontend mount.

It receives its dependencies from ``propulse.main`` and never imports ``propulse.adapters``,
``keyring``, ``playwright``, ``companion`` or a LangChain model client. It never reaches
LangGraph, whether directly or through ``propulse.ensemble``.
"""
