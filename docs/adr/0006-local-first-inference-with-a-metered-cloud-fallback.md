# ADR-0006 — Local-first inference, with a metered cloud fallback

- **Status:** Accepted · **Amended by** [ADR-0009](0009-any-role-may-run-on-a-hosted-model-the-user-chooses.md) (2026-09-24): its one-cloud-role limit is replaced by "any role, by the user's choice"; local-by-default and the pre-flight cap stand.
- **Date:** 2026-09-22
- **Binds:** FR-2, FR-4, FR-5, FR-6, FR-12 · **Spine invariants:** AD-3, AD-4, AD-16, AD-24

## Context

ProPulse processes the user's curriculum vitae, their salary expectations, their reasons for leaving a job and the postings they are interested in. That is among the most sensitive material a person owns, and the product's privacy position is that it stays on the machine.

It also has a hard budget: ten euros a month, total, for cloud inference. Not a target — a ceiling, enforced by the application.

And it has a latency target that makes the whole experience work or not work: a complete application package in under ninety seconds on the user's Apple Silicon laptop, under two minutes on their Windows desktop. Beyond that, the morning routine stops feeling like a check-and-click.

The three pull in the same direction — run locally — with one exception. Judging three candidate documents against five criteria and either picking a winner or synthesising one is the most reasoning-heavy task in the pipeline, and it is the place where a local model is most likely to be inconsistent in a way that matters.

## Decision

**Local inference is the default for every role. A cloud model is permitted for one role, behind a meter.**

- Every task has a named role, and each role maps through configuration to a provider and a model. Seven of the eight roles default to a local model. The Judge is local-first with a cloud fallback.
- **Ollama and LM Studio run natively on the host, never in a container.** The container reaches them over host loopback. This is not a preference: a container on macOS cannot use Metal, so containerising local inference would lose hardware acceleration on exactly the machine the ninety-second target is measured on.
- When the Judge does fall back, it uses a current frontier model with adaptive thinking at medium effort. Measured on a realistic request — roughly seven thousand input tokens for three candidate documents plus the posting and the claim set, and around four thousand output tokens with reasoning billed as output — that is about twelve euro cents per judgment, so the cap permits on the order of eighty judgments a month if nothing else spent a thing.
- **The cap is enforced before the call, not after it.** The gateway projects the cost from a price table that pins both the per-model rates and the euro-dollar rate, and refuses if the projection would breach the ceiling. A refusal degrades the stage; it never crashes the run, and the package still renders from the baseline output.
- Costs are recorded in integer micro-euros, because a local call rounds to zero cents and cents would erase the meter's signal.
- Latency is a configured constraint rather than an aspiration: per-stage timeouts live in a budget file, calls over sixty seconds are tagged for review, and continuous integration fails when median or 95th-percentile time over the evaluation corpus regresses past the platform target.

## Alternatives considered

**Cloud for everything.** Better quality, far simpler, and dead on arrival: it sends the user's curriculum vitae and salary expectations to a third party, which the privacy position forbids, and it would blow a ten-euro monthly ceiling within days of real use.

**Local for everything, no cloud at all.** The purest answer and the preferred outcome. Held open deliberately — the Judge is local-*first*, and the fallback engages only if the evaluation shows local judgments are inconsistent. If they are not, this decision costs nothing and the cloud path is never taken.

**A cheaper cloud model for the Judge.** A smaller model would roughly halve the per-call cost. Rejected as premature: at expected volume — tens of applications a month, not hundreds — the cap is not the binding constraint, and judgment quality is the entire justification for the Ensemble existing. Trading it for headroom that is not needed would be optimising the wrong thing. The role mapping is configuration, so this is a one-line change if volume ever makes it the binding constraint.

**Containerising Ollama for reproducibility.** Tidier, and it would make the quickstart a single command. Rejected on measurement: no Metal access inside a container means the flagship generation step misses its latency target on the primary development machine.

## Consequences

**Good.** In the normal case nothing leaves the machine and the marginal cost is zero. The privacy position is the default behaviour rather than a setting.

**Good.** The cap cannot be exceeded by a single expensive call, because the check happens first. When it does bite, the user gets a clear message and an unblocked path — the package still renders, from the baseline.

**Costly.** The user has to install and run Ollama or LM Studio themselves. The container cannot do it for them, the quickstart has to say so, and a first-run health check has to detect and explain its absence.

**A dependency on measurement.** Whether the Judge can stay local is unresolved and is the single most consequential open question in the project. The architecture is arranged so that the answer changes one configuration line, and so that the question can be answered late without blocking anything else.

**A currency exposure.** The provider bills in dollars; the cap is in euros. The rate is pinned in the price table so that history stays reproducible and the ceiling does not drift with the market, which means the pin needs periodic review.
