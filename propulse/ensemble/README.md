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

> Screenshot to come: `docs/img/ensemble-trace.png`, the demo trace below as Langfuse shows it (to be added by Bruno).

A reproducible demo traces one Ensemble run to your own Langfuse. It runs the real graph, prompts and LLM gateway on an anonymised Offer and the synthetic persona's CV ("Alex Example"); only the model is scripted, so no model is called and nothing of yours is read. The `ats` adapter is scripted to hang past its node timeout, so a dropped node shows up.

1. Run Langfuse on this machine (its web on `http://localhost:3000`), and create a project's API keys there.
2. Store them in the OS keychain: `uv run python -m companion key set langfuse`.
3. Point the demo at the collector, if it is not Langfuse's default `http://localhost:3000/api/public/otel`: set `PROPULSE_TRACES_URL`. Only a collector on this machine is accepted, and the demo, which runs on the host, reads `host.docker.internal` as `localhost`.
4. Run `uv run python scripts/demo_ensemble_trace.py`. It prints each adapter's outcome and the trace id.
5. Check what Langfuse received: `uv run python scripts/demo_ensemble_trace.py --check <trace id>`. It reads the trace's observations from Langfuse's public API (`/api/public/v2/observations`, the real-time read path of Langfuse v4) and prints a pass/fail table.

What to look for in Langfuse, under Traces:

- One trace named `ensemble`: the graph run.
- Under it, three runs started together: `ats`, `recruiter` and `balanced`, one per adapter node. Their bars overlap on the timeline: the nodes run at once.
- In each node, one generation named after its role (`ENSEMBLE_ATS`, `ENSEMBLE_RECRUITER`, `ENSEMBLE_BALANCED`): the gateway call, with its provider, model, latency, tokens, cost and hashes.
- `ats` in error, with the status message `NodeDropped('timeout')`, and beside it `__error_handler__ats`, the run that recorded the drop. Its generation ends later: the gateway call ran on to its own end after the node was dropped.
- The `ensemble` run in error too: LangGraph 1.2.12 raises the handled timeout again when the run ends, and the Ensemble folds it (see `graph.py`). The two other candidates are kept.

The spans carry metadata and hashes only, never CV or Offer text; the check asserts it. `PROPULSE_TRACES_CONTENT=1` (or `--content`) adds the prompts and the outputs to the spans, which is safe here only because the demo's data is anonymised; pass `--content` to the check as well, which then skips the text check.
