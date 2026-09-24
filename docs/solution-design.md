# ProPulse — Solution Design

*Companion to the architecture spine. Written 2026-09-22.*

This document is the readable account of how ProPulse is built. It does not restate the decisions — those live in the [Architecture Decision Records](adr/README.md), with their context and their cost — and it does not restate the rules, which live in the [architecture spine](architecture-spine.md) as numbered invariants `AD-1` through `AD-28`. It fills the space between them: the runtime views, the data model, the failure behaviour, the test strategy, and the order in which this gets built.

| If you want | Read |
| --- | --- |
| Why it is shaped this way | [`docs/adr/`](adr/README.md) — seven records, start with 0001 |
| The enforceable contract | The architecture spine — 28 invariants, each with what it binds and what it prevents |
| How it works end to end | This document |
| What it is for | The [product requirements document](prd.md) |

---

## 1. What ProPulse is

A single-user, locally deployed application that collects job postings, ranks them against a profile, and turns a chosen posting into a reviewable application package — an adapted curriculum vitae, drafted answers to the questions the target form will ask, and a labelled block ready to paste.

On an employer's applicant tracking system it goes one step further: a visible browser window, which the user watches, opens the application form and fills it. Then it stops. **It never submits.** The submit capability is absent from the driver's interface rather than guarded by a flag, and the final click is the user's, on the recruiter's own domain. [ADR-0008](adr/0008-visible-browser-pre-fill-and-the-submit-boundary.md) explains how that boundary is held, and [ADR-0004](adr/0004-propulse-never-connects-to-a-recruiter-system.md) — which it supersedes — explains the stricter position it grew out of.

It has one agentic component, and [ADR-0001](adr/0001-agents-live-in-exactly-one-place.md) explains why it is exactly one.

---

## 2. Runtime view — one morning

The primary flow, with the boundary between what runs unattended and what costs money.

**Overnight, unattended.** The in-process scheduler wakes the Watcher twice a day. It connects to the configured mailbox over IMAP, reads new job-alert digests, and parses each into a raw offer: source, native identifier, title, company, location, posted date, listing URL, snippet. Duplicates are rejected on the source-plus-native-identifier key. New offers are persisted encrypted, each assigned a monotonic display number — the dossier file number the interface shows.

The Scorer then runs locally over each new offer, producing a relevance score in `[0, 100]` and a short human-readable rationale, both persisted. Scoring reads only snippet-level data, which is deliberate: it is enough to rank, and ranking is all that happens before a human is involved.

**Morning, at the desk.** The dashboard renders the left rail: today's offers, sorted by score descending, with the score band, the aging flag and the hydration state all computed server-side (`AD-17`). Selecting an offer loads its detail into the main pane. **Selecting costs nothing** — no generation starts, no model runs, no money moves. Arrowing through ten offers is free.

**Hydration.** On an offer worth pursuing, the brief offers to hydrate it. When the apply URL's host is on the employer-ATS allowlist, the form driver opens a visible browser, reads the public posting and reads the live application form — so the field list is **observed**, with the employer's own custom questions included, rather than guessed from a template. Otherwise the brief falls back to a paste affordance: the user pastes the posting text and the apply URL, and the static registry supplies an anticipated field list with its warning. Either way the result is the same shape, distinguished by a confidence marker, and the brief says which source produced it. An observed list is remembered against the applicant tracking system and employer, so a second application on the same form needs no browser.

**Generation.** An explicit action starts an asynchronous job and returns immediately. The brief subscribes to the job's event stream and renders skeleton sections; each stage transition arrives as an event carrying the stage name, its status and the annotation line the interface shows. The stream is a view, not the state — every stage persists its result before returning it, so a reload or a reconnect replays from the store and loses nothing.

The stages run in this order:

1. **Field anticipation** — from the registry lookup, no model call.
2. **CV adaptation (baseline)** — deterministic preparation plus a bounded local rewrite, producing a structured document.
3. **Claim and tone gate** — a schema-constrained extraction, then two pure comparators. Failure retries up to three times, then surfaces the offending claim or phrase.
4. **The Ensemble** — three specialised adapters concurrently, each output gated, then the Judge.
5. **Package assembly** — the winning document, the field list, the scoring and Judge rationales.
6. **Answer drafting** — one drafted answer per open question the registry expects, each tone-gated.

Median target is 90 seconds on Apple Silicon, 120 on the Windows desktop, with per-stage timeouts summing under the budget. The one-off CV import (onboarding) sits outside this budget: each of its gateway calls gets the `CV_IMPORTER` chain's own budget from `models.toml`, `timeout_s × (1 + max_retries)` summed over the row and its fallbacks, rather than a fixed per-stage timeout.

**Review.** The brief renders section by section from the stage results. Every generated element is marked with the provider and model that produced it. The user can expand the Ensemble comparison to see the three candidates, the per-criterion scorelines and the Judge's verdict, and can override the selection — an event recorded in the audit log with its from and to. In-place edits are persisted on a 600 ms debounce, stored against the application rather than inside the stage artifact, so a later regeneration cannot silently erase them.

**Freeze.** One server-side operation, and the freeze point. It flushes pending edits, renders the document to a file, assembles the labelled clipboard block, and writes an immutable snapshot — all in one transaction under one package version. Everything downstream reads the snapshot, never live state, so the file on disk and whatever reaches the form always describe the same version.

**Submission, two paths.** On an allowlisted host, the driver opens the form in a visible window and types the frozen package into the controls it can map with confidence — leaving anything it is unsure of empty and saying so, because a wrong mapping types a right answer into a wrong box. Then it stops and hands the window over. The user reads the completed form and clicks Submit. Everywhere else — LinkedIn-only offers, unknown hosts, an authentication wall, a CAPTCHA — the clipboard path carries it: the server returns the labelled block, the browser writes it to the clipboard, and the user pastes field by field. Both paths end the same way, with a human reading the form and clicking the button.

**After.** The user marks the application submitted. The status transitions server-side through a validated transition table, the audit log records it, and the snapshot appears in history.

---

## 3. Container and process view

One container. One process. One database file.

```
Host (Windows 11 or macOS 14+)
├── companion           the one host process: key custody, the Playwright form
│                       driver, the Compose wrapper, a token-guarded loopback port
├── Ollama / LM Studio  native, GPU or Metal, port 11434
├── his browser         127.0.0.1 — owns the clipboard write
├── driven browser      visible, on an employer ATS form, watched
├── ./data              host bind mount, not a named volume
└── Docker Compose (single service, bound to loopback)
    └── FastAPI + static React bundle + in-process scheduler
```

The host side grew for one reason each time, and the reason is always the same shape: something that cannot work from inside a Linux container. Keys, because a container cannot reach the OS keychain. Inference, because a container on macOS has no Metal. A browser, because a container renders to a display nobody can see. Rather than three scripts, they are one companion process, which also means one place where the security boundary sits.

Four deliberate arrangements, each with a reason that is not obvious:

**Local inference is not containerised** because a container on macOS has no Metal, and the 90-second target is measured on that machine. The container reaches the host over loopback with a value that resolves identically on both platforms.

**The data directory is a bind mount and not a volume** because the clipboard carries a file path the user's file picker has to open. The application holds both its own root and the host prefix, and translates once, in one module.

**The port binds to loopback** because there is no login screen. Those two facts are one decision: making the application reachable from another host would require adding authentication in the same change.

**The companion's port is loopback *and* token-guarded**, because unlike the application it can act outside the machine — it drives a browser and it holds the database key. A loopback port with no authentication is open to everything else running as the user, so the companion mints a fresh token at every start and rejects anything without it. Its protocol is a closed set of four named operations; there is no generic navigate-or-execute call, because a general-purpose remote-control surface is what turns a companion into a liability.

The frontend is built at image-build time and served by FastAPI from the same origin — no second server, no CORS configuration, and `localhost` is a secure context so the clipboard interface is available.

---

## 4. The Ensemble

The one agentic component, and the reason the repository is worth opening.

**Input.** The gated baseline document, the posting, the canonical claim set, the profile.

**Three adapter nodes, concurrently**, each with a timeout from the budget file:

- *ATS* — optimises keyword recall and density, standardised section headers, machine-parseable dates.
- *Recruiter* — optimises narrative coherence, personalisation, credibility, voice.
- *Balanced* — a pre-optimised-for-both candidate, so the Judge has a middle option rather than only two extremes.

A node that times out is dropped rather than retried, because a retry inside a latency budget is how a budget gets missed.

**The gate, before the Judge.** Every candidate passes claim fidelity and the tone floor. A candidate carrying a claim absent from the canonical set, or missing a claim marked required, is discarded. A candidate breaching the banned-phrase list, the mean-sentence-length rule or the em-dash rule is discarded. The Judge never sees them.

**The Judge** scores the survivors on the criteria that are genuinely judgment — keyword recall, narrative coherence, voice fit — plus section-header regularity, which is computed deterministically from the document structure rather than scored. It selects a winner or synthesises one; a synthesis is a generation, so it passes the gate again before it is persisted.

**Degradation.** Two or more survivors is the normal path. One is `degraded`. Zero falls back to the baseline document with an inline banner. The brief always renders something usable.

**Inspectability is a requirement, not a nicety.** The candidates, the per-criterion scorelines and the Judge's one-line verdict are persisted and shown in the interface. The reasoning is the artifact.

---

## 5. Data model

Entities, and who owns each one's lifecycle.

| Entity | Owner | Notes |
| --- | --- | --- |
| `Offer` | the discover stage | Deduplicated on source plus native id; a content fingerprint is the secondary key, defined now for later cross-source work |
| `AtsTarget` | the registry lookup | Derived from the pasted apply URL's host |
| `Application` | the pipeline, created at first hydrate | Never by the frontend, never at discovery |
| `ApplicationPackage` | the package assembler | One active per application |
| `PackageSnapshot` | Copy Package | Immutable, versioned; the record of what was actually sent |
| `CvCandidate`, `JudgeDecision`, `JudgeScoreline` | the Ensemble | Persisted, including rationales — the interface and history both read them after the fact |
| `OpenAnswer` | the answer drafter | Editable; edits stored separately |
| `HumanEdit` | the user | Against the application, outside stage artifacts, so cache invalidation cannot destroy it |
| `StatusTransition` | the domain transition table | Exposed as named actions, never a settable field |
| `StageResult` | the job runner | Keyed by run key; the substrate for idempotence and crash recovery |
| `AuditEntry` | the single emitter | Fixed core envelope plus an open payload |
| `Profile`, `CanonicalClaimSet`, `CvDocument` (master) | onboarding | Versioned; a snapshot records which version produced it |
| `Settings` | the settings surface | Overrides the configuration files for the tunable subset |

Two shapes deserve emphasis because getting them wrong was the largest risk the review found.

**`CvDocument` is structured, not prose** — typed sections, experience entries with employer, role, dates, technologies and discrete bullets. Every generator produces one, the extractor reads one, the renderer renders one to both `.docx` (the default, most reliably parsed by applicant tracking systems) and `.pdf`. They cannot disagree because they share a source.

**Every cross-boundary object has exactly one owning Pydantic model**, named in a table in the spine. Frontend types are generated from the OpenAPI schema. A hand-written duplicate of a server type is a review failure.

---

## 6. Cross-cutting behaviour

**Cost.** Every inference call goes through one gateway; the gateway is the only object holding an inference client. Before a cloud call it counts tokens, projects the cost from a pinned price table that also pins the currency rate, and refuses if the projection would breach the monthly ceiling. Local calls cost zero and are never blocked. Any role may instead be routed, by the user's explicit choice, to a hosted model — Anthropic or any OpenAI-compatible endpoint declared in `config/providers.toml` — under the same meter; where a provider cannot count tokens, the projection is a deliberate overestimate, and every role that leaves the machine is listed at start ([ADR-0009](adr/0009-any-role-may-run-on-a-hosted-model-the-user-chooses.md)). A cache hit records zero and points at the original call, so replays never inflate the meter. Costs are stored in integer micro-euros.

**Errors and degradation.** Adapters raise typed exceptions. The job runner is the single place that converts one into a stage result. Three statuses with fixed, interface-binding meanings: `ok` is complete and trustworthy; `degraded` has a usable artifact from a fallback path and renders with a banner naming it; `failed` has no artifact and renders the banner alone. None of the three blocks the other sections, the export, or Copy Package.

**Audit.** One emitter, one call, two destinations — structured JSON to stdout and an encrypted row. The core envelope is fixed so the log is queryable by component, offer and date range; an open payload carries event-specific detail such as a Judge override. Posting text, document content and drafted answers never reach stdout — only hashes. Ninety-day rolling retention, older rows compacted into a dated encrypted archive.

**Crash recovery.** Every artifact is persisted before it is returned, so there is nothing on screen that is not on disk. On relaunch the store is scanned for applications mid-generation or generated but never actioned, and a restore banner offers each one Resume, Discard or Export. Resume renders from the persisted artifacts — no regeneration, no second spend. Stage results are addressed by a deterministic run key, so a resumed job skips what already completed.

**Soft delete.** Discarded work is hidden for thirty days, then hard-deleted, rows and blobs. No key rotation accompanies it: there is one database key, and the interface note describing per-blob rotation was amended to match.

---

## 7. Security and privacy

The full reasoning is in [ADR-0005](adr/0005-encryption-key-custody-lives-outside-the-container.md). In summary:

- The whole database is encrypted with SQLCipher. The key is applied as the first statement on every pooled connection, on the one engine every session and every migration shares.
- Three secrets, three named keychain items, one host-side component permitted to read them. No environment file holds a secret; the example file ships with no values.
- A start without the key fails fast with a named remedy. There is no plaintext path — including through the migration tool, which is where one would otherwise have reappeared.
- The user's curriculum vitae, profile and voice samples are encrypted entities, not files at a known path.
- The evaluation corpus lives in the host data directory. The repository ships the harness and anonymised fixtures only, because the repository is public.
- The threat model is stated: disk or backup compromise. A local attacker already running as the user can read the key from the container environment, and that is out of scope by decision rather than by omission.
- The form driver never fills a credential field, never creates an account, never answers or bypasses a CAPTCHA, and stops with a named status at an authentication wall. It cannot submit — the operation does not exist on its interface. Every drive writes an audit entry naming the host and the fields touched.

---

## 8. Frontend

React, Vite and Tailwind, rendering the locked interface direction — serif on cream, dossier register, one accent colour held back for signal. The direction cannot be reached by re-skinning a component library that assumes rounded corners and drop shadows, so primitives are composed against the design tokens directly.

The contract with the server is narrow by design. The frontend computes no business rule: no score banding, no aging arithmetic, no confidence thresholds, no status vocabulary. It styles from server-computed fields and renders what it is given. Types are generated from the schema.

Keyboard operation is a primary path, not a fallback — the accessibility floor makes it a requirement, so focus behaviour and the keyboard map are covered by component tests rather than assumed.

---

## 9. Testing and continuous integration

One workflow, seven gates:

| Gate | What it protects |
| --- | --- |
| `ruff`, `mypy --strict` | The code conventions, on domain, pipeline and ensemble |
| `import-linter` | The dependency rings, and the confinement of LangGraph and of every model client |
| Destination contract test | The closed network table — the hard rule, as a test |
| Single migration head | The schema, and the keyed-engine discipline |
| `pytest` at 80% on business logic | Scoring, parsing, comparators, the Ensemble |
| Ensemble quality over the corpus | The flagship claim |
| Latency over the same corpus | The median and 95th-percentile targets |

Unit and integration tests touch no network. The inference port is satisfied by a fake gateway; the mailbox port by captured digest fixtures. That is the practical return on the ports arrangement: the whole pipeline is testable on a plane.

---

## 10. Build order

The invariants fall into build units cleanly, and the order is driven by what unblocks the first end-to-end run.

1. **Foundations** — the companion and key custody, its token-guarded protocol, the keyed store, migrations at boot, the settings table, the log emitter and audit projection, the composition root. Nothing else can be built honestly first, because everything writes through these.
2. **Discovery** — the mailbox adapter with fixtures, the discover stage, dedup, the offer list.
3. **The gateway** — provider adapters, role routing, structured output, the cost ledger and the pre-flight cap. Then the Scorer, which is the first real consumer.
4. **Hydration and the field list** — the paste flow and the registry first, because they are the fallback and they unblock everything downstream without a browser.
5. **Baseline adaptation and the gates** — `CvDocument`, the claim comparator, the tone gate, the renderer.
6. **The Ensemble** — the graph, the three adapters, the Judge, the comparison surface.
7. **Package and export** — assembly, answer drafting, the freeze point, the clipboard block and file export.
8. **The form driver** — the visible browser, form introspection, field mapping with its confidence threshold, the submit guard, and the failure paths for authentication walls and multi-page flows. Deliberately last of the functional units, because everything before it is a complete product without it.
9. **Surfaces** — the brief, history, the audit viewer, settings, onboarding, restore.
10. **Portfolio** — the README and quickstart, the decision records, the evaluation harness.

Steps 1 through 7 are the path to the first real submission, by clipboard. Step 8 removes the pasting. That ordering is deliberate: it puts the most expensive and least certain unit after the point where the product already works, so an overrun costs a feature rather than the release.

---

## 11. The Kill Switch

A documented failure mode with a rehearsed response, which is itself part of what this repository is meant to show.

If after five working days of intensive effort no end-to-end run has completed — a posting collected, a package generated, one real application submitted — scope is cut in this order: **the form driver drops first**, and the clipboard path carries the release with no rework, because step 8 was built last precisely so it could be removed; then cross-platform support drops to Windows only; then the Ensemble drops to single-prompt adaptation; then the brief drops to terminal output; then the portfolio cluster drops to a placeholder.

The driver is first to go because it is the newest, the least certain, and the only one whose absence costs convenience rather than capability. Promoting it into this release added an honest two to three days to a five-to-seven day budget, which is the kind of decision that needs a rehearsed retreat rather than optimism.

Three things are protected under any cut, because they are not scope: the rule that ProPulse never submits, the local-only storage rule, and the spending cap.

If the switch fires, the honest artifact is a one-page note saying what was cut and why — and a decision record rewritten to say the Ensemble was attempted and cut, which is a more credible document than one that quietly keeps a component that did not earn its cost.

---

## 12. Open questions

Four, each with the thing that keeps it answerable late.

- **Whether the Judge can run locally.** The single most consequential unknown. Role routing is configuration, so the answer changes one line.
- **The evaluation corpus and its regression thresholds.** Needs ten annotated postings to exist. Blocking for the quality claim, not for building.
- **Digest format drift.** The layout is undocumented and changes without notice. The parser is fixture-tested and must fail loudly rather than return an empty list that looks like a quiet morning. A recurring maintenance story owns it.
- **Field-mapping reliability.** The driver must map a canonical field — "salary expectation", "why us" — onto a control whose label is whatever the employer wrote. This is the part most likely to be quietly wrong, and a wrong mapping types a right answer into a wrong box, which is worse than leaving it empty. Below a confidence threshold the driver declines the field and says so. Where that threshold sits is unresolved and needs real forms to settle.
- **How many offers the driver can actually reach.** Employer applicant tracking systems are in scope and LinkedIn is not, so coverage depends on how often a posting resolves to a public form. Instrument it from the first week; if the answer is low, the clipboard path is doing most of the work and the driver's cost has to be re-argued.
