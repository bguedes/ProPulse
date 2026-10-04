# ADR-0001 — Why agents live in exactly one place in ProPulse

- **Status:** Accepted · **Amended 2026-10-03** ([amendment](#amendment--2026-10-03)): `langchain-core` interfaces are allowed inside the Ensemble; LangChain model clients stay banned everywhere.
- **Date:** 2026-09-22
- **Binds:** FR-5, FR-11 · **Spine invariant:** AD-12
- **Supersedes:** nothing

## Context

ProPulse is an agentic GenAI application. The obvious way to build one in 2026 is to make everything an agent: an agent that watches job boards, an agent that scores offers, an agent that adapts the CV, an agent that drafts answers, an orchestrator agent above them. That architecture is fashionable, it demos well, and it is what most portfolio projects in this space actually ship.

During the discovery phase for ProPulse we ran the opposite experiment. We deleted the agentic stack entirely — on paper — and asked whether the remaining deterministic pipeline still covered the job the application exists to do: turn a job posting into a reviewable application package.

It did. Completely. Watching a mailbox, scoring an offer against a profile, looking up which applicant tracking system a URL belongs to, assembling a package, rendering a document — none of these need an agent. They need a function. Agents were decorative in every one of those places, and decoration in an agent framework costs real money, real latency and real non-determinism.

Exactly one problem survived the deletion. An adapted CV has two hostile readers with contradictory success criteria. The applicant tracking system rewards keyword recall, keyword density, standardised section headers and machine-parseable dates. The human recruiter rewards narrative coherence, personalisation, credibility and a voice that sounds like a person. Optimising hard for one degrades the other, and there is no single prompt that reliably resolves the tension, because the trade-off is different for every offer.

That is a genuine best-of-N-with-an-evaluator problem: generate several candidates from specialised optimisers, then have a judge score them against both criteria and pick or synthesise a winner. It is the one place where an agentic structure is the *answer*, not the aesthetic.

## Decision

**Agents live in exactly one component: the Ensemble (FR-5), and nowhere else in ProPulse.**

- LangGraph may be imported only under `propulse/ensemble/`. An `import-linter` contract enforces this in CI; a violation fails the build.
- The outer pipeline is a plain sequential asynchronous stage runner. It is ordinary Python, fully deterministic, and every stage is idempotent under a run key.
- Inside the Ensemble, three adapter nodes — ATS-optimising, recruiter-optimising, and a balanced variant — run concurrently with per-node timeouts, and a Judge node scores the survivors against five criteria and selects or synthesises a winner.
- The Ensemble nodes do **not** hold model clients of their own. No `ChatOllama`, no `ChatAnthropic`, no LangChain model wrapper anywhere in the codebase. LangGraph supplies the graph, the state and the concurrency; model access is injected as the application's single LLM gateway, so every token the Ensemble spends is metered, capped and audited like every other call.
- Adding an agent anywhere outside this package requires a new ADR that explicitly supersedes this one.

## Alternatives considered

**Agents everywhere.** Every pipeline stage as an autonomous agent with tools. Rejected: the Kill-the-Crown-Jewel exercise showed the deterministic pipeline already covered 100% of the utility job. Agents would have added cost, latency, non-determinism and debugging surface with no user-visible gain. It would also have made the idempotence guarantee (same inputs, same output, re-runnable after a crash) impossible to state, let alone test.

**No agents at all — a single well-engineered prompt for CV adaptation.** Seriously considered, and it remains the fallback under the project's documented Kill Switch. Rejected as the target because it has no answer to the ATS-versus-recruiter contradiction beyond "ask the model to balance them", which is exactly the instruction models follow least reliably, and because it offers no inspectable reasoning for the user to review.

**Agentic orchestration of the whole pipeline with LangGraph as the outer runner.** Tempting, because LangGraph 1.x has genuinely good durable state and would have given crash recovery for free. Rejected because durable state was obtainable more cheaply and more legibly from write-ahead persistence plus deterministic run keys, and because putting the outer pipeline inside a graph would have blurred the very boundary this ADR exists to draw.

## Consequences

**Good.** The expensive, non-deterministic part of the system is one folder, with one README, one set of tests and one place to look when output quality changes. Everything else is testable without a network. The claim that ProPulse is an agentic system is true and precise rather than true and vague.

**Good, for the reader.** Someone evaluating this repository can open one folder and see the entire agentic surface, with the reasoning for its existence in this document. That is the point of drawing the boundary in public.

**Costly.** The Ensemble is the only place agentic experience is demonstrated, so it carries the full weight of that claim and has to be genuinely well built — clean, tested, documented, with the Judge's reasoning inspectable in the user interface rather than buried in a log.

**Constraining, deliberately.** Any future feature that feels like it wants an agent will meet friction. That friction is the intended behaviour of this decision, not a side effect of it.

**A live risk.** If the eval shows the Ensemble does not beat a single well-engineered prompt on the five Judge criteria, the honest response is to ship the single prompt and rewrite this ADR to say so. A portfolio artifact that documents a retreat truthfully is worth more than one that quietly keeps a component that does not earn its cost.

## Amendment — 2026-10-03

The text above is kept as written. The correct course of 2026-10-03 changed one line of it, the ban on every LangChain wrapper, and added tracing. The enforceable rule is [AD-12](../architecture-spine.md#ad-12--langgraph-lives-under-the-ensemble-package-and-nowhere-else), amended the same day.

- **`langchain-core` is allowed inside the Ensemble, and only there.** Its interfaces (prompts, runnables, output parsers) may be imported under `propulse/ensemble/` to compose the nodes. The same `import-linter` contract that confines LangGraph confines `langchain_core`, and a violation still fails the build.
- **No chat model is ever constructed, not even from `langchain-core`.** Ensemble code never builds a chat model (AD-12): no `ChatOllama`, no `ChatAnthropic`, and nothing from `langchain_core.language_models`, which a test forbids the Ensemble to import. The nodes still receive the single LLM gateway by injection ([ADR-0002](0002-ports-and-adapters-with-one-llm-gateway.md)), so every token stays metered, capped and audited.
- **Every other LangChain package stays banned.** Each of them holds or builds a model client. An `import-linter` contract bans them by name, from `langchain` and `langchain_community` to every provider package, and a test fails when any `langchain*` distribution other than `langchain-core` and its own protocol types (`langchain-protocol`) is installed.
- **The Ensemble is traced, and the traces stay on the machine.** `langchain-core` carries the LangSmith SDK (`langsmith`) as a dependency and records every graph run, and the model calls under it, in that SDK's run tree. That route is what [ADR-0011](0011-traces-stay-on-the-users-machine.md) configures: the SDK runs in OpenTelemetry-only mode, exports only to the collector named by `PROPULSE_TRACES_URL`, which must be a host on this machine (a self-hosted Langfuse by default), and has its own API URL pointed at that collector. The collector is the sixth destination class of the AD-5 allowlist, and the destination contract test fails on any other. With tracing off, nothing is exported.

**Why.** Portfolio legibility. A reader who knows LangChain sees its vocabulary where they expect it, in the one folder where agents live, and can follow a run in a trace view. It costs nothing to the single-gateway rule: the part of LangChain that would reach a model on its own is the part that stays banned.

**Cost.** One more dependency surface inside the Ensemble: a fast-moving package to pin, upgrade and keep inside its contract, and one that brings the LangSmith SDK with it, so the tracing configuration of ADR-0011 must keep holding for every upgrade.
