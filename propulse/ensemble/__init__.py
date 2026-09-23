"""Ensemble ring: the single agentic stage and the only home of LangGraph (AD-12).

It may import only ``propulse.domain``, ``propulse.ports`` and ``propulse.observability``,
plus ``langgraph``, and never an I/O library, ``propulse.pipeline`` or a LangChain model
client. Nodes receive the LLM gateway by injection. Only ``propulse.main`` may reach this
package once it carries LangGraph; the pipeline sees it through a port.
"""
