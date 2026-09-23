# ADR-0004 — ProPulse never connects to a recruiter system

- **Status:** Superseded by [ADR-0008](0008-visible-browser-pre-fill-and-the-submit-boundary.md) on 2026-09-22
- **Date:** 2026-09-22
- **Binds:** FR-3, FR-7, FR-8 · **Spine invariants:** AD-5, AD-6, AD-7, AD-15

> **Superseded the same day it was written.** The user pointed out that a static registry cannot know an employer's custom open questions — the expensive ones — so a registry-only field list makes the drafted-answer feature hollow. The objection was correct. [ADR-0008](0008-visible-browser-pre-fill-and-the-submit-boundary.md) replaces the absolute "no connection" position with "no *hidden* connection, and never a submit": a visible browser, watched by the user, may read and fill an employer's form on an allowlisted host. The record below is kept unedited, because the reasoning it contains is still the reasoning that constrains ADR-0008 — the scope limits, the exclusion of LinkedIn, and the refusal to submit all descend from it.

## Context

The product has one non-negotiable rule: ProPulse never submits an application. Every action that sends information toward a recruiter originates from an explicit human action, and the final submit happens on the recruiter's own site, performed by the human.

That rule is easy to state and easy to erode. The first draft of this architecture eroded it within a day — not by adding a submit button, but by adding an *enricher*: a component that would fetch the full job description from the employer's applicant tracking system, because the email digest only carries a snippet and the CV adaptation needs the whole posting.

Two independent reviews caught it. The product constraints say, in plain words, that the application makes no active connection to the recruiter's site, and the field-anticipation requirement lists live inspection of that site as out of scope. Fetching a job description is not submitting an application — but it is a connection to the recruiter's system, and once one legitimate reason to open that connection exists, the boundary is a judgement call rather than a fact. Judgement calls erode. Facts do not.

There was also a practical problem underneath the principled one. Digest emails link through tracking redirects, so resolving a listing to the employer's real apply URL would itself have required following a chain of requests to the platform — the thing the previous decision exists to avoid.

## Decision

**ProPulse opens no connection to any recruiter system, applicant tracking system or job board, for any purpose, by any verb.**

The network surface is a closed table of three destinations, asserted by a contract test in CI:

| Destination | Purpose | Owner |
| --- | --- | --- |
| Host loopback, port 11434 | local inference | `adapters/llm/local` |
| `api.anthropic.com` | cloud inference | `adapters/llm/cloud` |
| The configured IMAP host | offer discovery | `adapters/mailbox` |

No HTTP or socket client may be constructed anywhere else. Adding a row is an ADR-level change.

The consequences for the pipeline are concrete:

- **Ingestion is two-phase.** Discovery is automatic and yields snippet-level data, which is enough to score and rank. **Hydration is a paste:** on an offer the user has decided to pursue, they paste the full text and the apply URL they landed on. The application fetches nothing.
- **Applicant tracking system detection reads a string.** The apply URL the user pasted is parsed for its host and looked up in a static registry that maps host patterns to a canonical field list and per-field character budgets. The URL is never dereferenced. No document object model is inspected, no large language model infers a field list.
- **Selecting an offer costs nothing.** Generation is a separate, explicit action, so browsing the morning's list never spends money and never touches anything.
- **Output leaves through two sinks only:** a file in the export directory, and the browser's clipboard interface, invoked by the user.

## Alternatives considered

**Fetch the description from the employer's applicant tracking system, behind a host allowlist.** What the first draft did. Rejected on review: it contradicts a stated hard constraint, and the distinction it relies on — reading a posting is fine, reading a form is not — is exactly the kind of distinction that survives in a document and dies in a codebase.

**Amend the product requirements to permit a read-only fetch.** Offered to the user as a real option on 2026-09-22, with the trade-off stated plainly: better flow, one more adapter, an allowlist to maintain, and a hard constraint downgraded to a negotiable one. Declined, in favour of the paste.

**Infer the field list with a language model from the pasted text.** Would remove the registry's brittleness. Deferred: it costs money per application against a tight cap, it is non-deterministic where the current answer is exact, and the registry covers the applicant tracking systems actually encountered. Revisit with real frequency data.

**Score on the snippet and skip full descriptions entirely.** Rejected: keyword recall against the posting is the core of what the CV adaptation does. A package generated from a snippet would look complete and be hollow, which is worse than refusing to generate one.

## Consequences

**Good.** The hard rule is now a property of the codebase rather than a promise in a document. A contract test can prove it. A reader can verify it in one table. There is no compliance surface to monitor, because there is no connection to monitor.

**Good.** A whole adapter, a host allowlist, robots.txt handling, redirect resolution and a category of maintenance disappeared from the first release.

**Costly, and the user pays it.** One paste per pursued offer, in a product whose entire thesis is removing micro-friction. The mitigation is that it happens only on offers already chosen — two or three a morning, not thirty — on a page already open, and that the automatic part of the ritual, the overnight collection and ranking, is untouched.

**Honest about its limit.** Whether one paste is acceptable is answerable only by living with it. If it is not, the path forward is an explicit amendment to this decision and to the product constraints — not a quiet exception.
