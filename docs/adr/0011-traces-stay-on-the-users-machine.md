# ADR-0011 — Traces stay on the user's machine

- **Status:** Accepted · **Amended 2026-10-03** ([amendment](#amendment--2026-10-03-story-42)): each Ensemble adapter runs in its own chain subgraph, so a dropped node no longer marks the root run `ERROR`.
- **Date:** 2026-10-03
- **Binds:** FR-5, FR-9b, NFR observability · **Spine invariants:** AD-1, AD-2, AD-5, AD-12, AD-14, AD-32
- **Amends:** [ADR-0009](0009-any-role-may-run-on-a-hosted-model-the-user-chooses.md) (a sixth destination class beside hosted inference), and through it the AD-5 allowlist

## Context

Every model call already leaves one JSON line on stdout and one audit row: provider, model, latency, cost and the hashes of what went in and came out (FR-9b, AD-18). That is enough to audit spend. It is not enough to debug a pipeline, and it shows nothing in an interview. The PRD planned full observability "via Langsmith or equivalent" for v1.1, and flagged it as a portfolio artifact in its own right.

Two things moved it forward. The Ensemble (Epic 4) is about to be built, and a LangGraph graph with three concurrent adapters, a gate and a Judge is hard to debug from log lines. And the user wants to show that graph in interviews, in a real trace viewer.

The obvious tool is LangSmith. Its hosted platform would receive every prompt, which here means the user's CV, the postings he applies to and the answers he drafts. That contradicts the product's first promise: the data stays on his machine, and anything that leaves it does so by his explicit, per-role choice (ADR-0009). He already runs a self-hosted Langfuse in Docker on the same machine. Langfuse ingests OpenTelemetry at `/api/public/otel`, and the LangSmith SDK can export OpenTelemetry only, with no LangSmith account (`LANGSMITH_OTEL_ENABLED`, `LANGSMITH_OTEL_ONLY`).

## Decision

**Tracing is opt-in. The LangSmith SDK runs in OpenTelemetry-only mode and exports OTLP over HTTP to one collector the user names, by default his self-hosted Langfuse at `http://host.docker.internal:3000/api/public/otel`. No LangSmith account, API key or hosted endpoint is ever used.**

- **Off means absent.** Without `PROPULSE_TRACES_URL`, nothing from `langsmith` or `opentelemetry` is imported, no object is built and no thread starts. With the URL but without both Langfuse keys, tracing stays off and one `tracing.misconfigured` warning names the remedy. One exception to "nothing is imported", recorded in story 4.1: the first Ensemble run imports `langgraph`, which loads the `langsmith` and `opentelemetry` modules even with tracing off; nothing from them is constructed and nothing is sent.
- **One destination, declared, on this machine.** The collector is a sixth AD-5 destination class: exactly the host of `PROPULSE_TRACES_URL`, OTLP over HTTP `POST` to `<url>/v1/traces`, owned by `adapters/tracing`. Only a host on this machine is accepted (`localhost`, a loopback address or `host.docker.internal`); any other leaves tracing off with a `tracing.misconfigured` warning, so the credential and the spans never cross the network. The LangSmith client's own API URL is set to the collector, and so is `LANGSMITH_ENDPOINT` while the session runs (its previous value and any LangSmith key come back at shutdown), so nothing can reach LangSmith's platform even by accident. The contract test asserts that the runtime set equals the declared one. The start banner names the collector beside the hosted roles.
- **Keys in the keychain.** The Langfuse public and secret keys are two new AD-14 items, `propulse/langfuse-public-key` and `propulse/langfuse-secret-key`, stored with `companion key set langfuse`. The companion passes them by name only, in the stdin override, and only when tracing is asked for. The `Authorization: Basic` header is built in memory and never written to a file, a log or a span.
- **One span per gateway call.** The gateway stays ignorant of tracing. It gains an optional hook that receives a frozen record of each call. In the composition root, and only when tracing is on, the gateway is wrapped by the SDK's `traceable`: each call becomes one `llm` span named by its role, nested under any active LangSmith run, so the Ensemble's graph spans (story 4.1) will contain the model calls.
- **Metadata unless the user asks for text (AD-32).** By default a span carries the role, provider, model, endpoint host, latency, tokens, cost, cache hit, attempts, fallback, status, run key, and the input and output hashes, which are the same hashes the audit log holds. It never carries offer, posting, CV or answer text. `PROPULSE_TRACES_CONTENT=1` adds the messages and the output, for demos on the anonymised corpus.
- **A tracing failure never fails a stage.** Every failure is counted, the first included. The first one in a process also emits `tracing.export_failed`, naming the error type only, and the total is emitted at shutdown as `tracing.export_failures`. Shutdown takes at most five seconds, under Compose's stop grace, even with the collector down.

## Alternatives considered

**LangSmith's hosted platform.** It is the most direct interview story and brings datasets and online evaluations. It was declined because every trace would carry the user's CV and applications to a third party by default, which contradicts the promise ADR-0009 kept when it let data leave only by an explicit per-role choice.

**Langfuse's own SDK and LangChain callback handler.** Its graph view is native, and it is the documented path. It would put a second tracing vocabulary in the codebase, and it does not show LangSmith SDK work, which the user wants visible. It is kept as the named fallback: if story 4.9 finds the OpenTelemetry graph view unreadable, the Ensemble alone switches to the callback handler, wired in the composition root, and this record is amended. The gateway spans stay on the OpenTelemetry path.

**OpenTelemetry directly, without the LangSmith SDK.** This is the most vendor-neutral option and adds one dependency fewer. It was declined because the SDK's run tree is what makes LangGraph and `langchain-core` runs nest without hand-written context plumbing, which is the point of story 4.1.

**Keep the JSON logs only.** They cost nothing new. They show neither the graph nor the timing of concurrent nodes, and story 4.1 would be built blind.

## Consequences

**Good.** Every score and adaptation call can be inspected in a real trace viewer on the user's own machine, with no data leaving it. Story 4.1 gets a working debugger before its first node exists. The wire format is OpenTelemetry, so another collector is a URL change.

**Good.** The gateway is untouched in behaviour. Tracing is a wrapper applied in one place, and a test proves that with tracing off neither SDK is even imported.

**Costly.** Two dependencies (`langsmith[otel]`, `opentelemetry-exporter-otlp-proto-http`) and their transitive packages join the image, used only when tracing is on. A new import-linter contract confines them to `adapters/tracing` and, from story 4.1, the Ensemble.

**Costly, and named.** This does not demonstrate the LangSmith platform: no hosted datasets, online evaluations or annotation queues. The Ensemble's evaluation (story 4.7) runs on the repository's own harness instead. Those platform features remain v1.1.

**Fragile in two places.** The OTel-only switches belong to an SDK that changes quickly, so they are pinned and tested. Langfuse's rendering of LangSmith's OpenTelemetry attributes may be poorer than its native view; story 4.9 settled it: Langfuse shows the graph, the three concurrent nodes, the dropped node and the nested model calls, so the fallback was not needed. It found one SDK defect on the way, in `langsmith` 0.14.4: a long run's span is marked `OK` when it opens, and OpenTelemetry then ignores the `ERROR` asked at its end. The tracing adapter's exporter puts the error status back on a span that is `OK` or unset and whose last event is an exception (`adapters/tracing/status.py`). A canary test exports through the plain SDK path and fails once the SDK keeps the status itself; the workaround is then removed, with the canary.

**Known limitation.** When a node is dropped, the `ensemble` root run shows `ERROR` too: LangGraph 1.2.12 raises the handled node error again when the run ends, and the Ensemble folds it into the result (story 4.1). The dropped node and its error handler's run say what happened; the root's status is not a failure of the Ensemble.

## Amendment — 2026-10-03 (story 4.2)

The known limitation above is resolved. LangGraph 1.2.12 ends a run after a superstep in which several nodes ran and one of them went to its error handler; in a flat graph that also stopped the other adapters' gates. Since story 4.2 each adapter runs in its own chain subgraph (`<adapter>_chain`, holding `<adapter>_graph`, holding `<adapter>` and `<adapter>_gate`), where each superstep runs one node, so a drop stays in its chain and the `ensemble` root keeps its status. A canary test (`tests/unit/ensemble/test_langgraph_canary.py`) pins the upstream behaviour and fails once LangGraph changes it, when the subgraphs can be reconsidered.
