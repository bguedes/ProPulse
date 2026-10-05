# Architecture Decision Records

The load-bearing design choices in ProPulse, each with its context, the decision, the alternatives that were weighed, and what it costs. They are written to be read in order, but each stands alone.

If you only read one, read [ADR-0001](0001-agents-live-in-exactly-one-place.md). It is the decision the rest of the system is shaped around.

| # | Decision | In one line |
| --- | --- | --- |
| [0001](0001-agents-live-in-exactly-one-place.md) | Why agents live in exactly one place | **Amended 2026-10-03:** `langchain-core` is allowed inside the Ensemble, model clients stay banned. The deterministic pipeline covered the whole job; agents earned their place in exactly one problem, and are confined to it by a CI contract |
| [0002](0002-ports-and-adapters-with-one-llm-gateway.md) | Ports and adapters, one LLM gateway | A spending cap enforced at call sites is not a cap, so exactly one object in the system may hold an inference client |
| [0003](0003-offer-discovery-via-job-alert-email-digests.md) | Discovery reads a mailbox, not a job board | There is no public job-search API in 2026; reading your own alert emails is the access pattern that risks neither compliance nor your account |
| [0004](0004-propulse-never-connects-to-a-recruiter-system.md) | ~~Never connect to a recruiter system~~ | **Superseded by 0008.** Kept because its reasoning is what constrains its successor |
| [0005](0005-encryption-key-custody-lives-outside-the-container.md) | Key custody lives outside the container | An OS keychain and a Linux container are incompatible as written; a host-side launcher holds the key and the migration tool is kept away from the plaintext path |
| [0006](0006-local-first-inference-with-a-metered-cloud-fallback.md) | Local-first inference, metered fallback | **Amended by 0009.** Local by default, and every cloud call is gated before it is made, not billed after |
| [0007](0007-structured-cv-with-deterministic-quality-gates.md) | Structured CV, deterministic gates | The central artifact had no defined shape, and two of the Judge's five criteria were facts being scored as opinions |
| [0008](0008-visible-browser-pre-fill-and-the-submit-boundary.md) | A browser may fill the form, only a hand may submit it | **Amended by 0010. Amended 2026-10-04:** a plain native radio or checkbox may be set through one audited helper, controls with inline handlers are declined, and a fill stops when the page itself acts; page scripts are a stated residual risk. **Amended 2026-10-05:** the form hosts are declared in code, job boards are refused first and blocked at the network layer, CAPTCHA, login and account walls stop the driver, and a refused or walled window is closed; and (story 6.5) the field-mapping threshold is an exact reference, label and kind match from an observed list only; and (Epic 9) one `Pré-remplir` action reads then fills, stops for review when the form asks new questions, and asks whether the application was sent when its window closes. A static registry cannot know an employer's custom questions; a watched, visible browser can — and the submit capability is absent from the interface, not guarded by a flag |
| [0009](0009-any-role-may-run-on-a-hosted-model-the-user-chooses.md) | Any role may run on a hosted model the user chooses | **Amended by 0011.** Weak hardware made local-only unworkable; any role may go to a hosted model by explicit choice, under the same cap, and the app lists what leaves the machine at every start |
| [0010](0010-employer-postings-are-read-where-employers-publish-them.md) | Employer postings are read where employers publish them | **Amended 2026-10-04:** ProPulse may propose an entry (a public-board slug probe, or a pasted URL) and the user declares it in one click; only declared entries are read. **Amended 2026-10-05:** a match whose evidence is unambiguous is confirmed by the overnight run, and the user can reject it. Two pastes per offer were one too many; a GET-only fetcher reads declared employers' machine-published postings overnight, the user confirms each match, and LinkedIn stays untouched |
| [0011](0011-traces-stay-on-the-users-machine.md) | Traces stay on the user's machine | **Amended 2026-10-03:** a dropped node no longer marks the root run as failed. Every model call can be traced through the LangSmith SDK in OpenTelemetry mode to a self-hosted Langfuse, opt-in, metadata only by default; the cost is no LangSmith platform features |

## How these are written

Each record states what it cost as plainly as what it bought. A decision with no consequences section is a decision that has not been thought through, and a consequences section with only benefits in it is marketing.

Several of these exist because a decision was made, reviewed, and found wrong. [ADR-0004](0004-propulse-never-connects-to-a-recruiter-system.md) and [ADR-0007](0007-structured-cv-with-deterministic-quality-gates.md) both document an architecture that was drafted, attacked by an adversarial review, and corrected. [ADR-0004](0004-propulse-never-connects-to-a-recruiter-system.md) was then superseded within a day by [ADR-0008](0008-visible-browser-pre-fill-and-the-submit-boundary.md), because a user question exposed a gap the review had not: the design was confidently solving the easy half of the problem. That history is kept rather than tidied away.

## Changing one

A record's original text is never edited. A change is appended to it as a dated amendment, or written as a new record that amends or supersedes it; the changed record's `Status` line says which, and so does its row above. [ADR-0004](0004-propulse-never-connects-to-a-recruiter-system.md) is the example of supersession, kept unedited beside its successor. Two changes have a fixed route. Adding an agent outside the Ensemble needs a new record that supersedes ADR-0001. Adding a network destination needs a new record that amends AD-5, as [ADR-0009](0009-any-role-may-run-on-a-hosted-model-the-user-chooses.md), [ADR-0010](0010-employer-postings-are-read-where-employers-publish-them.md) and [ADR-0011](0011-traces-stay-on-the-users-machine.md) did. Either change is permitted; neither is quiet.

A test, `tests/unit/test_adr_records.py`, fails the build when:

- a record lacks a `Status` line or one of its four sections (Context, Decision, Alternatives considered, Consequences);
- its Consequences carry no labelled cost or risk paragraph (`**Costly.**`, `**Fragile…**` and the like); a passing mention of cost does not count;
- this index does not list it, once and in numeric order, with a one-line summary;
- it is superseded and its `Status` line does not link the successor's file;
- its `Status` line and its row here disagree on its amendments or its successor;
- it has an appended `## Amendment — date` section that its `Status` line does not name;
- it amends another record whose `Status` line does not say "Amended by" it.

## Where the full contract lives

These records carry the reasoning. The enforceable rules they refer to — the numbered invariants `AD-1` through `AD-32` — live in the architecture spine at [`docs/architecture-spine.md`](../architecture-spine.md), alongside the decision log that produced them.
