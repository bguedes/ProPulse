# The Ensemble

The one agentic component of ProPulse ([ADR-0001](../../docs/adr/0001-agents-live-in-exactly-one-place.md), AD-12).
LangGraph and `langchain-core` are imported here and nowhere else; an import-linter contract fails the build otherwise.

## What runs today (story 4.1)

```mermaid
graph LR
  START --> ats
  START --> recruiter
  START --> balanced
  ats --> END
  recruiter --> END
  balanced --> END
```

- Three adapter nodes run concurrently: `ats` (role `ENSEMBLE_ATS`), `recruiter` (`ENSEMBLE_RECRUITER`) and `balanced` (`ENSEMBLE_BALANCED`).
- Each composes its messages with a `langchain-core` `ChatPromptTemplate` from `prompts/<adapter>.md`, and makes one call through the injected LLM gateway. No LangChain chat model exists.
- Each node's timeout is its role's call budget in `config/models.toml` plus a 30-second margin, so the gateway's own deadline ends a slow call first. A node that times out or raises is dropped and never run again (its gateway call retries as its `models.toml` row allows), and the others' candidates are kept.
- Nothing is persisted, gated or judged yet: stories 4.2 and 4.3.

Try it: `uv run python -m companion offer ensemble N` on a hydrated, scored Offer.

## Reading the graph in a trace viewer

To be written in story 4.9: a screenshot of the graph in Langfuse, and the steps to reproduce it.
