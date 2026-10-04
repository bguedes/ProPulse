# ADR-0009 — Any role may run on a hosted model the user chooses

- **Status:** Accepted · **Amended by** [ADR-0011](0011-traces-stay-on-the-users-machine.md) (2026-10-03): the trace collector joins hosted inference as a sixth destination class.
- **Date:** 2026-09-24
- **Binds:** FR-2, FR-4, FR-5, FR-6, FR-12, FR-13 · **Spine invariants:** AD-2, AD-3, AD-4, AD-5, AD-14
- **Amends:** [ADR-0006](0006-local-first-inference-with-a-metered-cloud-fallback.md)

## Context

[ADR-0006](0006-local-first-inference-with-a-metered-cloud-fallback.md) made local inference the default for every role, and let exactly one role reach the cloud: the Judge, behind a meter. It assumed the user's machine could host a model good enough for everything else.

A bench on the user's Windows desktop, an RTX 3060 with 12 GB, tested that assumption:

- **A dense 27-billion-parameter model spilled onto the CPU and crashed the machine through heat.**
- **A 35-billion mixture-of-experts model spent more than thirty minutes on the CV import and still failed it with its reasoning on.** With reasoning off, it passed in about seven minutes.
- **A 20-billion mixture-of-experts model did the work in about a minute, but its cover letters still borrowed requirements from the posting that the CV does not contain.**

Local inference works on this machine, but only at the edge of what the hardware allows, and not for every role.

Meanwhile, hosted inference has become cheap:

- Several providers serve capable models for a fraction of a euro cent per application.
- Every one of them exposes the same OpenAI-compatible chat endpoint, so one adapter covers all of them.

The user asked for the choice: local models when the hardware allows, hosted models otherwise. That choice includes Anthropic, OpenAI, Google, Mistral, and the lower-cost providers — among them the Chinese ones.

## Decision

**Local stays the default. Any role may be routed to a hosted model, by the user's explicit choice, under the same meter.**

- **One generic hosted provider.** Each role maps, through `models.toml`, to a local provider (Ollama, LM Studio), to Anthropic, or to an **OpenAI-compatible endpoint** declared in `config/providers.toml`. A declaration holds:
  - a name and an HTTPS base URL;
  - a structured-output mode: `strict_schema`, for constrained decoding, or `json_object`, where the schema travels in the prompt and the reply is validated client-side exactly like a strict one;
  - a reasoning-control style: `reasoning_effort`, `enable_thinking` or `thinking`;
  - a one-line note on the provider's data policy.
- **The shipped routing is entirely local.** Routing a role to a hosted endpoint is an edit the user makes. When they do, that role's whole input — the curriculum vitae included — goes to that provider, and nothing from any other role does.
- **What leaves the machine is always visible.** At every start, the first-run gate lists each role routed off-machine with its provider, its model and the provider's data-policy note. Every hosted request writes an audit entry naming the provider and the endpoint host.
- **The cap does not move.** Every hosted request is projected and refused before it is sent if it could cross the monthly ceiling (AD-4). Where a provider offers no way to count tokens, the projection uses a deliberately pessimistic estimate: UTF-8 bytes divided by three, plus five per cent, plus the row's whole output allowance. An underestimate is the one error a pre-flight cap cannot afford.
- **Keys are kept like the database key.** Each endpoint's API key lives in the OS keychain, held by the host companion, and reaches the container only through its process environment (AD-14).
- **Reasoning is configurable on every provider that has it, local ones included.** The bench showed that switching a local reasoning model's thinking off is the difference between failing and passing the CV import.
- **The model for each role is chosen by measurement.** The rule is the cheapest model that passes the deterministic gates at the first attempt in at least nine cases out of ten, and whose recruiter-facing text the user accepts. The model bench runs hosted models on the same tasks to apply it.
- **All providers are admitted on equal terms.** The user decided not to restrict providers by jurisdiction. The documentation states each provider's data policy instead, so the choice is made knowingly. At the time of writing, one of them stores data in the People's Republic of China and allows training on API inputs by default, and two others train on free-tier inputs.

## Alternatives considered

**Keep ADR-0006 as written: local for all but the Judge.** It is the stronger privacy position, and it stays the default. As the only option it fails the user: on weak hardware the pipeline is either slow, or wrong, or crashes the machine.

**One adapter per provider.** It would give full use of each provider's native features, such as schema dialects and caching. Rejected: every provider already speaks the same chat protocol, the differences fit in three configuration fields, and ten adapters would be ten things to maintain for a personal tool.

**An aggregator only, such as OpenRouter.** One key and one bill, and attractive for that reason. Rejected as the only path, because it adds a party that sees every request and hides which backend actually served it. It remains available as one declared endpoint among others.

**Restrict providers by jurisdiction.** It was offered to the user and declined. The architecture stays neutral; the documentation and the start-up listing carry the information instead.

**Pseudonymise the CV before it leaves.** Masking name and contacts, then re-injecting them locally, was offered and declined as not worth the extra stage for this user. It remains a clean later addition, because the gateway is the single place requests are built.

## Consequences

**Good.** ProPulse runs well on any machine. The local-model question no longer blocks the pipeline: every later story can be developed and demonstrated on a hosted model, and moved back to local when a good enough local model exists.

**Good.** Changing a role's model is still one configuration line, and now the bench can justify it with numbers.

**Costly.** The privacy position is no longer "nothing leaves the machine" by construction. It is "nothing leaves the machine unless the user routed it, and the app says so at every start". That is a weaker guarantee, taken knowingly.

**Costly.** The egress allowlist is no longer a fixed list in the code. Its hosted part is whatever `providers.toml` declares. The contract test still asserts that the runtime set equals the declared set, over HTTPS and POST only, but adding a hosted provider is now configuration rather than a new decision record. Every other destination class still needs a decision record to change.

**A dependency on price tables.** Each hosted model needs a pinned row in `pricing.toml` before the app will start. Prices change, so the rows need the same periodic review as the currency rate.
