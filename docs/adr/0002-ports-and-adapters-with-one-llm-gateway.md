# ADR-0002 — Ports and adapters, with every model call behind one gateway

- **Status:** Accepted
- **Date:** 2026-09-22
- **Binds:** FR-2, FR-4, FR-5, FR-6, FR-12 · **Spine invariants:** AD-1, AD-2, AD-3, AD-4

## Context

ProPulse has to satisfy three requirements that look unrelated and turn out to be the same requirement.

It must run on local inference by default and fall back to a cloud model only where local quality is insufficient — so model access has to be swappable per task.

It must never exceed a hard spending cap of ten euros a month — so every cloud call has to be counted *before* it is issued.

It must be testable to 80% coverage on business logic without a network, and it must keep its data local — so the parts that hold the logic cannot be the parts that hold a network client.

A cap enforced at call sites is not a cap. If eight different modules can each construct a model client, then the spending limit is a convention that holds until the first person forgets it, and the first person to forget it will be the author, six weeks in, at eleven at night.

## Decision

**Ports and adapters, with exactly one object in the system permitted to hold an inference client.**

- `domain/` is pure: entities, scoring rules, the claim comparator, the tone gate, the ATS registry. It imports no other project package and no I/O library.
- `pipeline/` and `ensemble/` orchestrate. They may import `domain`, `ports` and `observability`, and nothing else.
- Every outward capability is declared as a `Protocol` in `ports/` and implemented in `adapters/`. Concrete adapters are constructed only in the composition root and injected.
- All inference goes through `LLMGateway.complete(role, messages, schema, timeout_s)`. The gateway owns provider selection, structured-output enforcement, retries, timeouts, token accounting, cost metering and the audit entry. It returns a validated Pydantic instance or raises. No caller sees raw model text, and no caller chooses a provider.
- Which model serves which role is configuration, not code. A closed `LlmRole` enum maps through `config/models.toml` to a provider, model, effort, timeout, sampling parameters and fallback. A role with no configuration row fails at boot, not at first call.
- The cap is enforced **pre-flight**: the gateway counts input tokens, projects the cost from a pinned price table that also pins the euro-dollar rate, and refuses the call if month-to-date plus the projection would exceed the limit. Local calls cost zero and are never blocked.
- An `import-linter` contract encodes the whole arrangement and runs in CI.

## Alternatives considered

**Call the model SDK directly from each stage.** Simplest to write, and the default shape of most LLM applications. Rejected: it makes the spending cap unenforceable, scatters model names across the codebase, and makes every stage require a network to test.

**A thin helper function instead of a port.** A `call_llm()` utility that stages import. Rejected because a helper is bypassable by definition — nothing stops the next module from importing the SDK directly — and because it has no natural place to hold the ledger, the retry policy and the audit write.

**Enforce the budget out of band**, by watching the provider's usage dashboard or setting an account-level spend cap. Rejected: it reacts after the money is gone, it cannot degrade gracefully to local inference for the affected task, and the user-facing requirement is that the application blocks the action and says so.

**Use a framework abstraction — LangChain's model interface — as the port.** Rejected: it would have pulled a large dependency into the middle of the application to solve a problem a fifteen-line Protocol solves, and it would have invited exactly the bypass this ADR prevents, because a LangChain node holding its own chat model is the idiomatic way to write LangChain.

## Consequences

**Good.** The cap is structurally enforceable, because there is one chokepoint and the CI contract proves nothing else exists. Switching the Judge from a local model to a cloud one after the eval is a one-line configuration change. Business logic is tested against a fake gateway with no network at all.

**Good, later.** When tracing is added in v1.1, the gateway is the single interception point. No tracing abstraction had to be designed in advance.

**Costly.** Dependency injection and a composition root are ceremony a five-day personal project does not obviously need, and the Ensemble pays for it twice: LangGraph's idiomatic style is a node that owns its model, and this decision explicitly forbids that.

**A sharp edge.** The pre-flight projection uses an estimate; the recorded cost comes from the response. The two differ. The gate deliberately errs toward refusing rather than overspending, which means the cap can bite slightly early. That is the correct direction for the error to run.
