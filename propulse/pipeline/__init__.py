"""Pipeline ring: the job runner, the stages, ``StageResult``, run-key derivation, prompts.

It may import only ``propulse.domain``, ``propulse.ports`` and ``propulse.observability``,
and never an I/O library, ``propulse.ensemble`` or LangGraph. It reaches the Ensemble only
through a port that the composition root injects.
"""
