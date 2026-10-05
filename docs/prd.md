---
title: ProPulse — Personal AI Job-Search Automation
status: final
created: 2026-09-21
updated: 2026-09-21
---

# PRD: ProPulse — Personal AI Job-Search Automation
*Internal codename: JobMesh. Working title — confirm.*

> **Amended 2026-09-22 by `bmad-architecture`, on the user's decision.** Submission model **A2 (visible-browser pre-fill) is promoted from v1.1 into the MVP**, scoped to employer ATS hosts only — LinkedIn Easy Apply is explicitly excluded. The reason: a static ATS pattern registry cannot know an employer's *custom* open questions, which are exactly the fields FR-6 exists to draft, so FR-3 and FR-6 were solving only the easy half of the problem.
>
> **The hard rule is unchanged and is not negotiable: ProPulse never submits.** What changes is the scope of the prohibition — from "no connection to a recruiter's system" to "**no *hidden* connection, and never a Submit**". A visible browser window Bruno watches may read a public posting and read and fill an employer's form; the Submit click remains his, on their domain.
>
> Affected below: §4.2 FR-3 Out of Scope, §4.4 FR-8, §5 Non-Goals, §6.1, §Constraints/Safety, §External Platform Compliance, Open Question 1. Each is marked inline. The binding contract is `docs/architecture-spine.md` (`AD-5`, `AD-6`, `AD-7`, `AD-29`, `AD-30`) and [ADR-0008](adr/0008-visible-browser-pre-fill-and-the-submit-boundary.md), which supersedes ADR-0004.

## 0. Document Purpose

This PRD specifies **ProPulse**, a personal, locally-deployed AI job-search automation app whose sole primary user is its author, Bruno Guedes (data / cloud / GenAI solution architect, Paris region, France; works in French and English). Two audiences read this document: (a) Bruno-as-PM/dev, who will iterate through BMAD Solutioning and Implementation phases using this PRD as the binding scope contract; and (b) a hypothetical GenAI-recruiter or engineer who lands on the ProPulse GitHub repository and needs, in one document, the full "why and what" of the app before opening the architecture doc. The PRD is anchored by the Glossary in §3 — every Feature (§4), User Journey (§2.3), and Success Metric (§7) uses those terms verbatim. Assumptions are tagged inline as `[ASSUMPTION]` and consolidated in §9. This PRD builds directly on a prior brainstorming session (a session synthesis and a MoSCoW feature backlog) and does not duplicate it.

## 1. Vision

ProPulse compresses the distance between "Bruno sees a promising Offer" and "Bruno has submitted a strong Application" from an hour of accumulated micro-friction down to a rapid check-and-click. It does this by chaining a deterministic pipeline (source watch → relevance scoring → target-form anticipation → package generation) into a single reviewable **Application Brief** that Bruno approves or rejects in seconds — while Bruno himself remains the one who performs the final submission on the recruiter's own site. ProPulse never submits on his behalf. It removes every gram of friction *up to* the point of consent, and no further.

The flagship technical bet is the resolution of a real, structural tension in modern hiring: every Application Package must simultaneously satisfy two hostile audiences — the **ATS** (keyword density, standardized formatting) and the human **Recruiter** (narrative, tone, personalization). Naive optimization for one degrades the other. ProPulse solves this with a single, justified agentic component — an **Ensemble** of specialized adapters and a **Judge** — while keeping every other stage of the pipeline deterministic. This "deterministic pipeline plus one agentic component" stance is itself the senior design signal ProPulse is built to demonstrate.

Because the app is also its author's public GenAI portfolio piece, every design choice serves three concurrent Jobs-To-Be-Done: (a) reduce Bruno's applied-search friction; (b) present, on a public GitHub repository, a legible, inspectable, senior-level GenAI system that directly answers the "not enough experience with agentic development" feedback Bruno has received from real recruiters; and (c) provide **Closure** — a first-class treatment of the emotional cost of silent rejections, deferred to v1.1 but structurally acknowledged from day one. No competing job-search AI addresses (c). It is ProPulse's long-term moat.

## 2. Target User

### 2.1 Jobs To Be Done

- **JTBD-1 (Utility, primary).** *Eliminate the wall of inertia between seeing an Offer and being a candidate.* The pain is not any single step but the compounding stack of four micro-steps (find canonical CV → prompt an LLM to adapt it → follow the apply link → fill fields on a form Bruno has never seen) that adds up to procrastination. Motivational pain, not technical difficulty, is what ProPulse must defeat — and it defeats it through friction reduction, not through motivational tricks.
- **JTBD-2 (Portfolio).** *Turn the act of building the app into the CV artifact Bruno needs.* Bruno has been rejected on GenAI roles (notably the Mistral "Prototypeur GenAI" archetype) with the concrete feedback "not enough agentic experience." Shipping ProPulse, publicly and cleanly, *literally is* the answer to that feedback. Every architectural choice with portfolio implications (agentic component justified by an ADR, observability, clean repo, LangChain/LangGraph visible in the stack) is a JTBD-2 choice.
- **JTBD-3 (Closure, v1.1).** *Make silent rejections learnable and survivable.* After a silent rejection on a dream role, Bruno wants to know why — not necessarily to act on it, but to sleep better. Real feedback is unobtainable in ~95% of cases, so ProPulse will provide closure by **inference** (the Silence Inference feature, deferred to v1.1). Structurally acknowledged in v1 (the Journey Evidence Store is a v1.1 dependency) but not delivered in MVP.

### 2.2 Non-Users (v1)

- **Other job seekers.** ProPulse is a single-tenant, single-user app. It is not a SaaS, not a product, not multi-tenant. No account system, no per-user isolation, no onboarding flow. If a second person wants ProPulse, they fork the repo and configure it for themselves.
- **Recruiters, hiring managers, HR SaaS integrators.** No inbound-facing surface exists.
- **Career coaches, resume-writing services, gamified job-hunt communities.** ProPulse deliberately excludes motivational and behavioral-design mechanics (see §5).

### 2.3 Key User Journeys

**UJ-1. Bruno's morning Application ritual.**
Bruno, coffee in hand at his desk in the Paris region, opens ProPulse's local dashboard. Already authenticated (single-user local app, no login screen). Overnight the Watcher has pulled fresh LinkedIn Offers; Relevance Scoring has ranked them; two Offers scored above his threshold. He clicks the top one and lands on its **Application Brief**: the Offer summary, the fit rationale, the Ensemble-selected adapted CV preview, drafted answers to the open-ended questions the target form will ask, and the list of fields the target form expects (name, email, LinkedIn URL, salary expectation, availability, "why us"). Bruno skims the CV — it looks right, the keyword mix is credible, the recruiter-facing summary paragraph reads like him. He reads the two open-answer drafts, edits one word in the salary answer. He clicks **Copy Package** — every field, in order, is placed on his clipboard as a labeled block. He opens the recruiter's site in his browser and pastes each field into the target form, attaches the CV file the app has just exported, and clicks Submit on the recruiter's own site. Total elapsed time: under five minutes. **Climax:** the moment he sees the Application Brief already contains a plausible salary-expectation answer he hadn't planned. **Resolution:** the Application is logged as `submitted-manually` in the local history; Bruno moves to Offer #2.
**Edge case:** the target form uses a custom ATS ProPulse hasn't seen. The Brief flags "field list may be incomplete — please verify on submission site." Bruno proceeds anyway; the flow degrades gracefully to "adapted CV + cover-letter draft only."

**UJ-2. A GenAI recruiter opens the ProPulse GitHub repository.**
A recruiter (or a GenAI engineer) clicks a link Bruno pasted into a job-application cover letter or LinkedIn message. They land on the ProPulse README. In two minutes they understand what the app does and that it is an agentic GenAI system, not a script. They see the architecture doc linked prominently; they open the ADR titled "Why agents live in exactly one place." They read a page. They understand that Bruno has explicitly chosen a deterministic pipeline over an agents-everywhere fashion, and that the one agentic component solves a concrete problem (ATS × recruiter reconciliation) with a best-of-N Ensemble and a Judge. They open the `ensemble/` folder and see clean, tested, readable Python. **Climax:** the moment they realize this is exactly the senior-level design judgment they screen candidates for. **Resolution:** they message Bruno on LinkedIn. This journey is entirely enabled by the Portfolio cluster of features (§4).

**UJ-3. Sunday evening after a silent rejection (v1.1 flavor — not MVP).**
Bruno's top-choice application from three weeks ago has now gone dark for the standard silent-rejection interval. He opens ProPulse and clicks **Analyze Silence** on that Application entry. The Silence Inference feature (v1.1) walks him through the plausible mode of death: ATS keyword miss on a specific term the Ensemble under-weighted for that Offer, or an experience-bar mismatch on years-in-role, or a market-timing signal in the Company Research. He gets a plausible narrative and one concrete adjustment for future applications. **Climax:** the moment he closes the app knowing enough to move on. **Resolution:** he sleeps. *Flagged here to make Closure structurally visible in v1; the mechanism itself is deferred to v1.1 (see §6.2).*

## 3. Glossary

*Every FR, UJ, and SM uses these terms verbatim. Adding a synonym anywhere in the PRD is a discipline violation.*

- **Offer** — A single job posting collected from a Source. Deduplicated across Sources. Has a Score, a target ATS type (if detected), and zero or more associated Application Packages.
- **Source** — A watched channel from which Offers are collected. MVP = LinkedIn only. v1.1+ = Welcome to the Jungle, Indeed, Glassdoor, etc.
- **Watcher** — The deterministic component that periodically polls Sources and produces raw Offers.
- **Relevance Score / Score** — A numeric ranking (per Offer) reflecting fit against Bruno's canonical profile and stated criteria. Produced by the Scorer component.
- **Application** — The record of Bruno pursuing an Offer. One Application per (Offer, attempt). Has a status (`identified`, `package-ready`, `submitted-manually`, `silent`, `interview`, `rejected`, `offer-received`).
- **Application Package** — The set of artifacts generated by ProPulse for one Application: adapted CV, drafted open-answers, cover letter (v1.1), and any auxiliary text needed by the target form. One Application has exactly one active Application Package.
- **Application Brief** — The single-screen surface presenting an Application Package to Bruno for review. Aggregates Offer summary, Score rationale, adapted CV preview, drafted answers, target-form field list, and the Copy Package action.
- **ATS** — Applicant Tracking System. The automated first-pass filter on many recruiter sites (e.g., Workday, Greenhouse, SmartRecruiters, Lever). Hostile audience #1 in the core paradox.
- **Recruiter** — The human reader of an Application Package on the recruiter side. Hostile audience #2. May be an HR screener, a hiring manager, or a founder.
- **CV Adaptation** — The deterministic-plus-LLM transformation of Bruno's canonical CV into an Offer-specific adapted CV. Baseline step feeding the Ensemble.
- **Ensemble** — The single agentic component: a best-of-N pattern with multiple specialized adapter agents (each optimizing for a different audience) plus a Judge that scores and picks or synthesizes the winning CV. Justified by an ADR; explicitly the only place where agents earn their place in ProPulse.
- **Judge** — The agent within the Ensemble that scores candidate CVs against dual criteria (ATS + Recruiter) and produces the final selection.
- **Human-in-the-Loop** — The structural, non-negotiable requirement that no external-facing action (any information leaving ProPulse toward a recruiter or ATS) may occur without an explicit Bruno action on the Application Brief.
- **Local Inference** — LLM inference performed on Bruno's own machine via Ollama or LM Studio, with no data leaving the device. Default inference mode for ProPulse. See §Constraints and Guardrails.
- **Cover Letter** — A per-Offer letter of motivation, generated on Bruno's demand. v1.1 feature.
- **Copy Package** — The MVP submission mechanism (Submission Model A1): the Application Package is placed on the clipboard as labeled blocks and Bruno pastes into the recruiter's own site. ProPulse itself never touches the recruiter's site in MVP.
- **Company Research** — Structured background on the hiring company (size, sector, recent news, values), used to segment Application strategy and to inform the Cover Letter. v1.1 feature.
- **Silence Inference** — The v1.1 (Could) feature that, given a silent rejection, infers the most likely mode of death (ATS filter, experience gap, seniority mismatch) and produces a plausible narrative to give Bruno Closure.
- **Journey Evidence Store** — The local store of Application artifacts (adapted CVs sent, drafted answers, dates, statuses, rejection emails when received). Foundation for Silence Inference. v1.1 feature.
- **Kill Switch** — A project-safety trigger, defined in §8, that cuts MVP scope aggressively if the app is not producing end-to-end value within a fixed calendar budget.

## 4. Features

Features are grouped into six clusters. FRs are numbered globally (FR-1 through FR-N).

### 4.1 Discovery (source watch and scoring)

**Description.** ProPulse continuously (or on-demand) collects Offers from configured Sources and ranks them against Bruno's canonical profile. Discovery is the entry point of the pipeline — nothing downstream runs without it. It is fully deterministic. In MVP, the only Source is LinkedIn, using the least ToS-risky access pattern available (see External Platform Compliance section and Open Question 1). Realizes UJ-1.

#### FR-1: Multi-Source Offer collection (Watcher)

The Watcher can, on a schedule and on-demand, poll configured Sources, retrieve fresh Offers, deduplicate against previously seen Offers, and persist new ones locally. Realizes UJ-1.

**Consequences (testable):**
- Given a LinkedIn Source configured and the Watcher run twice within 10 minutes on the same available Offer set, no duplicate Offer records are created.
- Given a Source is unreachable (network error, auth expired), the Watcher logs the failure structurally, marks the Source as `degraded`, and continues to run the other configured Sources without aborting the pipeline.
- The Watcher writes new Offers to the local store with, at minimum: source, source-native ID, title, company, location, posted date, raw description, and detected apply URL.

**Out of Scope:** Real-time push notifications from Sources (all polling is scheduled).

_Backlog origin: 1.1_

#### FR-1a: Resolution and hydration from the employer's published sources

*Added 2026-09-30 ([ADR-0010](adr/0010-employer-postings-are-read-where-employers-publish-them.md)). Amended 2026-10-04.* For Offers above the score threshold, or whose text is too thin to score (FR-2), whose company is in Bruno's target-employer registry, ProPulse can find the same posting on the employer's own careers site and read its full description and apply URL. It reads with GET requests only, and only from sources published for machines: sitemaps listed in `robots.txt`, JSON-LD `JobPosting`, public ATS APIs. Each match is a candidate that Bruno confirms before generation, except a match whose evidence is unambiguous, which the overnight run confirms and the Brief names, and which Bruno can reject *(amended 2026-10-05, Epic 9)*. An unmatched Offer keeps the paste path. The registry is the file Bruno writes plus the entries he accepts in the app. For a digest company not in it, ProPulse may propose an entry, from a public Greenhouse, Lever or Ashby board that lists one of that company's offers, or from an apply URL Bruno pasted. Nothing is read from a proposed entry until Bruno accepts it. Realizes UJ-1.

**Consequences (testable):**
- Given 17 digest Offers from registry employers (the 2026-09-30 measurement corpus), at least 12 reach `fetched` with the correct posting after the overnight run.
- Given a `fetched` Offer that Bruno has not confirmed, FR-4, FR-5 and FR-6 refuse to run.
- Given a top candidate at or above the auto-confirm similarity (default 0.85), with both locations known and compatible, a clear margin over the runner-up, and an `ok` read, the Offer is `driven` after the overnight run with no click; its Brief says the match was confirmed automatically and offers `Ce n'est pas elle`. Every other match still waits for Bruno. *(Added 2026-10-05.)*
- Given any request the fetcher issues, its host is in the declared set (registry hosts plus three public ATS API hosts), its verb is GET, and it carries no cookie or credential.
- Given a digest company not in the registry whose public Greenhouse, Lever or Ashby board lists one of its offers, a proposal appears on the morning list after the overnight run, and nothing from that board is read for resolution until Bruno accepts it. *(Added 2026-10-04.)*
- Given a pasted apply URL on an undeclared host, no request reaches that host before Bruno accepts the proposed entry. *(Added 2026-10-04.)*

**Out of Scope:** LinkedIn and every job board, for every purpose; any form endpoint; any browser.

#### FR-2: Relevance Scoring

The Scorer can compute a Relevance Score for each collected Offer, using Bruno's canonical profile and stated criteria (location: Paris region, hybrid, or remote in Europe; working language: English or French; seniority, GenAI/architecture fit, sector). Realizes UJ-1.

**Consequences (testable):**
- Every persisted Offer with enough text to judge has a Score in `[0, 100]` and a short, human-readable rationale ("matches: RAG, LangChain, Paris hybrid; misses: 10+ years explicit").
- An Offer that requires a language Bruno does not speak (for example German) is scored as a mismatch, whatever its skills match, and its rationale names the language.
- Offers below a configurable threshold do not appear on the default Application Brief queue but remain queryable in the local store.
- Re-scoring an Offer with the same profile and criteria is idempotent (same Score, same rationale).
- Given an Offer whose only text is its title, company and location (below the scorable floor), no model is called and the Offer shows "texte insuffisant" instead of a number. *(Added 2026-10-04, quick fix QF-2.)*

**Notes:** `[ASSUMPTION]` Bruno's canonical profile is provided as a structured file at a known path; format to be defined in Solutioning.

_Backlog origin: 1.2_

### 4.2 Context (target-form and company understanding)

**Description.** Before generating an Application Package, ProPulse understands what the target form will demand and (v1.1) who the company is. This is the segmentation-by-target principle: an application to a Workday-heavy corporate is not the same artifact as one to a startup with a custom Typeform. Realizes UJ-1.

#### FR-3: Target-form field anticipation

For each shortlisted Offer, ProPulse can detect the target ATS type (Workday, Greenhouse, SmartRecruiters, Lever, custom) and produce the expected list of required fields with a per-field completion hint. Realizes UJ-1.

**Consequences (testable):**
- For any Offer with a known-pattern target ATS, the field list is complete before Bruno opens the Application Brief.
- For any Offer with an unknown target ATS, the Application Brief displays an explicit warning: "target ATS not recognized — field list may be incomplete."
- The field list is included in the Copy Package clipboard output as labeled blocks in the order the target form is expected to present them.

**Out of Scope:** ~~Live inspection of the recruiter's site at Application Brief time (see §Constraints — no active connection to the recruiter's site by the app).~~ **Amended 2026-09-22:** live inspection of an *employer ATS* form is now in scope for MVP, performed by a visible browser Bruno watches (`AD-30`). The field list is **observed** from the real form — custom questions included — with the pattern registry demoted to fallback for unknown or unreachable hosts. Still out of scope: any inspection of LinkedIn, and any headless or hidden session.

**Notes:** MVP implementation is intentionally narrow (LinkedIn Easy Apply-style form pattern + best-effort inference for the rest); see addendum §4 for the v1.1 pattern-registry vs. LLM-inference roadmap.

_Backlog origin: 2.2_

### 4.3 Package Generation (the deterministic pipeline plus the Ensemble)

**Description.** For each Application Bruno opens, ProPulse generates a complete Application Package: an adapted CV (via the Ensemble), drafted answers to the open-ended questions the target form is expected to ask, and — in v1.1 — a Cover Letter. This cluster contains ProPulse's flagship: the Ensemble. Realizes UJ-1 (utility) and UJ-2 (portfolio, via the visibility of the Ensemble in the repo).

#### FR-4: CV Adaptation (baseline)

ProPulse can produce an adapted CV for a given Offer from Bruno's canonical CV, using deterministic transformations (reordering, keyword injection under strict rules) plus a bounded LLM rewrite. Realizes UJ-1.

**Canonical claim set definition.** A structured JSON extracted from Bruno's master CV, with fields `{role_title, employer, start_date, end_date, technologies_used, key_achievements}` per position, plus `{education, certifications, languages}`. This is the immutable source-of-truth against which any adapted CV is diffed.

**Diff mechanism.** After adaptation, an LLM extractor re-parses the adapted CV into the same schema; a deterministic comparator flags any assertion in the adapted CV that is not present in the canonical set (fabrication) OR any dropped assertion the user marked as required. The comparator is deterministic — the LLM is used only for structured extraction, not for judgment.

**Consequences (testable):**
- The adapted CV preserves all factual claims from the canonical CV (no invented experience, dates, or employers). This is verifiable by a diff against the canonical claim set.
- The adapted CV surfaces, in its opening sections, at least the top-5 keywords the Scorer identified as matches for this Offer.
- Generation completes within the per-Offer processing budget defined in §Cross-Cutting NFRs.
- Application documents (the adapted CV, any cover text, drafted answers) are written in English by default, and in French when the Offer itself is written in French; never in another language.
- Adapted CV is rejected and re-generated up to 3 times if any fabrication is detected by the diff mechanism; a hard error is raised after 3 unsuccessful attempts, and the pipeline surfaces the fabricated claim(s) to Bruno.

_Backlog origin: 3.1_

#### FR-5: Ensemble ATS × Recruiter Adaptation (flagship)

ProPulse can produce, for a given Offer, N candidate adapted CVs from specialized adapter agents (each optimizing for a distinct audience — ATS-keyword-density, Recruiter-narrative, and one balanced variant) and use a Judge agent to score them against dual criteria and pick or synthesize the winning CV. Realizes UJ-1 and UJ-2.

**Enumerated Judge criteria:**
1. **Keyword recall.** Percentage of the Offer's must-have terms surfaced in the adapted CV.
2. **Section-header regularity.** CV follows ATS-parseable H1/H2 structure (standardized section names, no exotic layout).
3. **Narrative coherence.** LLM-scored 1-5 for readability and flow of the adapted CV as a whole.
4. **Tone alignment.** Matches Bruno's voice profile (see the Tone contract NFR below).
5. **Factual preservation.** Verified against the FR-4 canonical claim set — zero fabrications tolerated.

Ensemble output is validated against the eval corpus defined in Open Question 5.

**Consequences (testable):**
- The Ensemble produces at least 2 candidate CVs plus a Judge decision for every invocation.
- The Judge decision is inspectable in the Application Brief: which candidates were considered, per-candidate scores against each criterion (the five listed above), and the selected/synthesized output.
- The Ensemble's inputs, outputs, prompts, and Judge rationale for a given invocation are persisted locally for later inspection (portfolio and debug value).
- The Ensemble can be re-run on demand from the Application Brief without regenerating upstream artifacts.

**Feature-specific NFRs:**
- **Tone contract (Recruiter-facing text).** All Recruiter-facing text produced by the Ensemble (and by FR-6 and FR-9a) is calibrated to Bruno's actual professional voice: precise, senior, non-performative, no unearned superlatives. Enforced by the following mechanical rules:
  - **Denylist of banned phrases:** "passionate", "ninja", "rockstar", "dynamic team player", "results-driven", "synergy", "delve into", "I'm thrilled to", "in today's fast-paced world", "in the ever-evolving landscape of".
  - **Sentence-length rule:** average sentence length ≤ 25 words in generated cover-letter passages.
  - **No em-dashes in bullet points** (ChatGPT hallmark); prefer commas or periods.
  - `[ASSUMPTION]` full voice profile (positive examples of Bruno's writing to imitate) to be produced in Solutioning; MVP relies on denylist + sentence-length rule only.

**Notes:** The Ensemble is the *only* agentic component in ProPulse. Any future proposal to "add an agent" outside FR-5 must produce a new ADR overriding this decision (see FR-11).

_Backlog origin: 3.2_

#### FR-6: Open-question answer generation

ProPulse can draft answers to the free-text questions the target form is expected to ask (motivation, salary expectation, availability, "why us", visa status, etc.), using the Offer, Bruno's canonical profile, and the Ensemble-selected CV as inputs. Realizes UJ-1.

**Consequences (testable):**
- Every field detected as an open-question in FR-3 has a corresponding drafted answer in the Application Brief.
- Each drafted answer is editable in-place before Copy Package.
- Answers exceeding the per-field character budget for their field type are flagged in the Application Brief. `[ASSUMPTION: per-field character budgets to be defined in Solutioning based on ATS pattern registry — MVP uses conservative defaults (e.g., 500 chars for short-answer fields, 2000 chars for cover-letter-like fields)]`

_Backlog origin: 3.4_

### 4.4 Human Validation (the point of consent)

**Description.** This cluster is the surface where the Human-in-the-Loop requirement becomes concrete. Every external-facing action originates here, from an explicit Bruno click. Realizes UJ-1.

#### FR-7: Application Brief

For each shortlisted Offer with a generated Application Package, ProPulse presents an Application Brief: a single-screen aggregation of Offer summary, Score and rationale, adapted CV preview (with option to view Ensemble internals), drafted open-answers (editable), detected target-form field list, and the Copy Package action. Realizes UJ-1.

**Consequences (testable):**
- The Application Brief renders on both Windows 11 and macOS 14+ (Apple Silicon) with the same content and layout.
- Every LLM-generated element on the Brief is marked as such (no ambiguity about what Bruno wrote vs. what ProPulse drafted).
- The Brief is fully functional offline, given that upstream generation (which may use Local Inference or cloud LLM) has already completed.

_Backlog origin: 4.1_

#### FR-8: Copy Package (MVP submission handoff)

Bruno can, from the Application Brief, invoke Copy Package to place every field of the Application Package onto the clipboard as labeled blocks, in the order the target form expects, and to export the adapted CV file to a known location. Realizes UJ-1.

**Consequences (testable):**
- The clipboard content is a plain-text sequence of `FIELD: value` blocks, one per expected form field, in target-form order.
- The adapted CV is exported to a per-Offer subdirectory in Bruno's ProPulse data folder.
- The Application status transitions to `submitted-manually` only when Bruno explicitly marks it so on the Brief — never automatically. When a pre-filled window Bruno was handed closes, the Brief asks `Tu l'as envoyée ?`; his `Oui` is that explicit mark, and nothing else marks it *(added 2026-10-05, Epic 9)*. `[ASSUMPTION]` Bruno wants to record submission himself as the audit signal that he did the actual submitting.

**Out of Scope:** Any **submission** on the recruiter's site. This is the hard rule — see §5 and §Constraints and Guardrails / Safety. It is enforced structurally: the driver's interface has no operation that clicks, submits, or dispatches an event to a submit control (`AD-30`).

**Note on submission model — amended 2026-09-22.** MVP now implements **both** paths. **A2** is the primary path on employer ATS hosts: a visible browser opens the form, pre-fills every field it can map from the frozen package, and stops; Bruno reads the completed form and clicks Submit himself. **A1 (Copy Package)** remains the fallback — for LinkedIn-only offers, unknown hosts, authentication walls, and any field the driver declines to fill — and is a complete path on its own. If the Kill Switch fires, A2 drops and A1 carries the release with no rework. **Amended 2026-10-05 (Epic 9):** one `Pré-remplir` action reads the form and then fills it; when the read finds new or changed questions, only those are drafted and the fill waits for Bruno's review and his next click. Generation may also start overnight, for hydrated Offers scoring at or above a configurable threshold (default 70), on local models unless Bruno opts in to hosted ones, under the cost cap; it never freezes, fills or marks anything.

_Backlog origin: 4.2 (narrowed)_

### 4.5 Suivi and Closure

**Description.** MVP maintains a lightweight local history of Applications. v1.1 promotes this to a proper Journey Evidence Store and, on top of it, delivers Silence Inference — the Closure feature.

#### FR-9a: Application history (lightweight, user-facing)

ProPulse can list, filter, and view historical Applications with their status transitions and their originating Offer and Application Package. This is the human-facing history of Applications (`identified`, `package-ready`, `submitted-manually`, `silent`, `interview`, `rejected`, `offer-received`) — a lighter, local-only history log, not a CRM. Realizes UJ-1.

**Consequences (testable):**
- Every Application ever created appears in the history until Bruno explicitly deletes it.
- The full Application Package as of submission is retrievable from the history (immutable snapshot).

**Notes:** This is deliberately narrower than a CRM (see §5 — Application CRM is Won't for MVP). The full Journey Evidence Store and Silence Inference are v1.1.

_Backlog origin: 5.1 (narrowed)_

#### FR-9b: Action Audit Log (structured pipeline log)

ProPulse pipeline components (Watcher, Scorer, Ensemble, Judge, Field Anticipator, Package Assembler) can emit structured JSON log entries for every automated action they take: started, completed, failed, or skipped, with a summary of inputs and outputs. Realizes the audit-trail requirement from the project brief and feeds the Cost Meter (FR-12).

**Consequences (testable):**
- Every pipeline step writes a `{timestamp, component, action, offer_id, status, input_hash, output_hash, duration_ms, cost_eur?}` entry to the audit log.
- Logs are queryable via CLI or a simple UI panel — filter by Offer, by component, by date range.
- Log retention: rolling 90 days minimum; older entries archived compressed on disk.

**Out of Scope:** Distributed tracing; log shipping to external observability services in MVP (v1.1 upgrade path — see Cross-Cutting NFRs / Observability).

_Backlog origin: 5.1 (audit-trail derivative), 6.2 (observability MVP slice)_

### 4.6 Portfolio (repo, docs, and observable choices)

**Description.** This cluster exists because JTBD-2 requires the app to be legible from outside. Its FRs are as load-bearing as the utility cluster; skipping them collapses one of the three jobs.

#### FR-10: Public GitHub repository and README

ProPulse ships as a public GitHub repository with a README that a GenAI-fluent reader can parse in under five minutes and that makes clear (i) what the app does, (ii) how to run it locally, and (iii) that it is an agentic GenAI system with a deliberately narrow use of agents. Realizes UJ-2.

**Consequences (testable):**
- The README contains a link to the architecture doc (FR-11), a link to the Ensemble source folder, and a runnable Quickstart section.
- The Quickstart can bring the app up on both a Windows 11 and a macOS 14+ (Apple Silicon) machine using only the commands documented in it.
- No credentials, canonical CV content, or personal data are present in the repository.

_Backlog origin: 6.1_

#### FR-11: Architecture Decision Records

ProPulse ships with a set of Architecture Decision Records (ADRs) that document the load-bearing design choices — most importantly the "deterministic pipeline plus one agentic component" stance and the rationale for the Ensemble living exactly at FR-5. Realizes UJ-2.

**Consequences (testable):**
- At least one ADR exists titled to the effect of "Why agents live in exactly one place in ProPulse" and references FR-5 explicitly.
- ADRs are discoverable from the README in one click.
- Each ADR states: context, decision, alternatives considered, consequences.

_Backlog origin: 6.3_

### 4.7 Operations (cost and data-layer safeguards)

**Description.** MVP-critical cross-cutting safeguards that keep ProPulse compliant with its own hard constraints (Privacy, Cost). These are not user-facing features in the usual sense — they are structural invariants surfaced as FRs so they can be tested and reasoned about.

#### FR-12: Cost Meter

The ProPulse background job can, after every LLM call, log the estimated USD/EUR cost of that call, aggregate spend monthly, and hard-stop LLM traffic when a configurable threshold (default €10/month) is reached. Realizes the Cost constraint (§Constraints and Guardrails / Cost).

**Consequences (testable):**
- Every LLM call writes a `{timestamp, provider, model, tokens_in, tokens_out, estimated_cost_eur, feature_id}` entry to the audit log (see FR-9b).
- When the monthly aggregate reaches the configured threshold, all subsequent LLM calls are blocked with a clear user-facing message; Bruno must explicitly raise the cap to proceed.
- Bruno can query the current month's spend via a dashboard tile at any time.
- The cost tile breaks the month's spend down by provider.

**Out of Scope:** automated payment top-up; per-feature quotas; API-side spend caps.

_Backlog origin: derived from Constraints §Cost (previously implicit — surfaced as an FR at patch review)_

#### FR-13: Local Encrypted Storage

ProPulse persists ALL user data (Offers, Application Packages, CV variants, cover letters, Company Research, application history, audit logs) in encrypted local storage. Realizes the Privacy constraint (§Constraints and Guardrails / Privacy).

**Consequences (testable):**
- On-disk inspection of the ProPulse data directory shows no plaintext user data (only encrypted blobs or a filesystem-encrypted volume).
- The encryption key is derived from the OS keychain (macOS Keychain / Windows Credential Manager) — never stored in a file.
- On first run, ProPulse fails to start if the OS keychain is unavailable, with a clear error, rather than silently falling back to plaintext.

**Out of Scope:** cloud backup encryption; secret sharing; hardware security module.

_Backlog origin: derived from Constraints §Privacy (previously implicit — surfaced as an FR at patch review)_

## 5. Non-Goals (Explicit)

- **No automated submission on any recruiter site.** The app never submits on Bruno's behalf. **Amended 2026-09-22:** it may now *fill* a form — MVP submission model is **A2 on employer ATS hosts** (a visible browser Bruno watches pre-fills the fields, then stops) with **A1 (Copy Package) as the fallback** everywhere else. The Submit click is Bruno's, on the recruiter's own domain, under both models. A modal "Send?" inside ProPulse (model A3) stays rejected.
- **No hidden automation, and no LinkedIn automation.** The driven browser is always visible. No headless session, no CAPTCHA bypass, no credential filling, no account creation. LinkedIn Easy Apply is excluded from the driver by name — automating the account Bruno job-hunts with is the risk this project already refused for discovery. **Amended 2026-09-30 ([ADR-0010](adr/0010-employer-postings-are-read-where-employers-publish-them.md)):** "hidden" means automation acting *as Bruno*: a session, an identity, a form. Declared read-only GETs of machine-published employer sources (FR-1a) are not a session and carry no identity. They are permitted on registry hosts only, under an honest user agent and `robots.txt`.
- **No agents-everywhere architecture.** ProPulse is a deterministic pipeline with a single justified agentic component (the Ensemble, FR-5). Any proposal to add an agent outside FR-5 requires a new ADR that explicitly overrides the current one (FR-11). "Add an agent to scoring / to scraping / to answer drafting" is a rejected pattern by default.
- **No motivational-psychology tricks.** No streaks, gamification, nudges, motivational notifications, behavioral-design mechanics, or "you've applied to N jobs this week!" affordances. Friction reduction is the sole intended mechanism; motivational scaffolding is out of scope forever, not just for MVP. If Bruno has a bad day and even the one-click validation is a bottleneck, that is accepted residual risk, not a design surface.
- **No multi-tenant / no public product / no SaaS.** ProPulse is a single-user personal application. There is no account system, no per-user isolation, no billing, no invite flow, no hosted deployment.
- **No ToS-violating scraping.** ProPulse does not scrape sites in ways that violate their terms of service. See §External Platform Compliance for the specifics on LinkedIn.
- **No mobile app.** Desktop only (Windows 11 + macOS 14+).
- **No cloud deployment in v1.** Local desktop deployment via Docker Compose only.
- **No vibe coding.** Every feature ships via a BMad story with code review per the project conventions. Even single-line fixes create a `quick-spec` + `dev-story` + `code-review` trail.

## Constraints and Guardrails

### Safety

- **Hard rule: the app never submits.** Every external-facing action originates from an explicit Bruno action on the Application Brief, and the Submit click is always his, on the recruiter's own domain. **Amended 2026-09-22:** the prohibition is on *submitting* and on *hidden* connections — not on connecting at all. In A2, now MVP rather than v1.1, Playwright pre-fills fields on the target form in a visible browser window Bruno is watching, and stops. The submit capability is absent from the driver's interface rather than guarded by a flag (`AD-30`).
- **Human-in-the-Loop is structural, not configurable.** There is no toggle to "auto-send when score exceeds X." Removing the human is not a feature-flag away; it would require re-architecting FR-7 and FR-8, which is by design.
- **No modal-confirm anti-pattern.** A modal dialog with "Send?" as a button on the ProPulse side is rejected (Submission Model A3): a misclick would violate the hard rule. Consent lives on the recruiter's own site.

### Privacy

- **All personal data stays local.** Canonical CV, Application history, Application Packages, Cover Letters, Company Research (v1.1) — all stored locally on Bruno's machine. No cloud sync. No telemetry beyond opt-in local logs.
- **Local encrypted storage.** The local data store is encrypted at rest. `[ASSUMPTION]` filesystem-level or SQLite-with-encryption; mechanism chosen in Solutioning.
- **Secrets never in repo.** All API keys, credentials, Source auth tokens live in `.env` (git-ignored) and are loaded via `python-dotenv` or equivalent.
- **Local Inference as default; hosted inference by explicit choice.** Out of the box every role uses Local Inference (Ollama / LM Studio), so Offer content, adapted CV content and drafted answers never leave the device. Bruno may route any role to a hosted model — Anthropic, or any OpenAI-compatible provider (OpenAI, Gemini, Mistral, DeepSeek, Qwen, Kimi, GLM, OpenRouter, Groq…) — when his hardware cannot run a good enough local model; that role's input, CV included, then goes to that provider. The routing is configuration he sets, is listed at every start, and is traced in the audit log. Storage stays local and encrypted either way. See ADR-0009.

### Cost

- **Near-zero marginal cost target.** ProPulse is a personal tool; ongoing operating cost must be effectively free.
- **Local Inference default.** Ollama and LM Studio (already installed on Bruno's machine) are the default inference path.
- **Hosted LLM allowed for any role, by choice.** Low-cost hosted models cost a fraction of a euro cent per application, so the cap, not a per-role ban, bounds spend. Each role's model is sized to the role — light for extraction, mid for high-volume scoring, mid+ for recruiter-facing writing, strong for the Judge — and moved only on measured gate pass-rates (see the 2026-09-24 sprint change proposal).
- **Hard cap: €10/month absolute maximum in LLM API charges for personal use.** If usage would exceed this cap, the app must degrade to local inference for the affected role or block the action.

## External Platform Compliance

*(Invented section — not in the template menu but load-bearing for ProPulse: the app's ability to operate at all depends on staying compliant with LinkedIn and, in v1.1, Welcome to the Jungle terms of service. The project brief mandates a dedicated maintenance story for this concern.)*

- **Prefer official APIs, partner programs, RSS, or email digests wherever they exist.** ~~For LinkedIn in particular, the acceptable-access-strategy decision is Open Question 1; the answer directly shapes the Watcher implementation.~~ **Open Question 1 resolved 2026-09-22:** research confirmed there is no public or self-serve LinkedIn job-search API in 2026 and the partner programme is closed to new partners, so option (a) does not exist. The Watcher reads **job-alert email digests from Bruno's own mailbox over IMAP, read-only** (option b). Option (c), an authenticated LinkedIn session, is declined — for discovery and for form filling alike. See [ADR-0003](adr/0003-offer-discovery-via-job-alert-email-digests.md).
- **The A2 driver operates only on employer ATS hosts, and only in the open.** Public application forms on Greenhouse, Lever, Ashby, SmartRecruiters and Workday, in a visible browser window, at human pace, with no CAPTCHA bypass and no authentication. It stops at any wall rather than working around it. Nothing touches LinkedIn.
- **Employer careers sites are read, never driven, and only where they publish for machines.** *(Added 2026-09-30, [ADR-0010](adr/0010-employer-postings-are-read-where-employers-publish-them.md).)* Sitemaps listed in `robots.txt`, JSON-LD `JobPosting`, documented public ATS APIs, and one named undocumented exception, Workday `/wday/cxs`, which is declared fragile. GET only, no cookies, rate-limited, on registry hosts only. LinkedIn stays excluded by name.
- **If scraping is unavoidable, do it as a legitimate authenticated Bruno.** Bruno's own account, conservative rate limits, respect for `robots.txt`, no bot-user-agent masquerading, no distributed access, no headless-and-hidden pattern designed to evade detection.
- **Never resell, share, or exfiltrate collected data.** Data collected from Sources stays on Bruno's machine and is used only for Bruno's own applications.
- **The v1.1 A2 submission model must operate as a legitimate authenticated user session.** Playwright headless-visible is acceptable *because* it is transparent (a real browser window Bruno can see and interact with); a hidden headless pattern designed to imitate a human without being one is rejected.
- **Ongoing ToS-drift maintenance.** A recurring story on the backlog is dedicated to auditing changes in the ToS of every active Source. This story exists for the life of the app, not just MVP. Since story 8.5 its scope includes every registry careers host's `robots.txt` and terms, the public ATS APIs and Workday `/wday/cxs`, run from [`docs/compliance/tos-drift-checklist.md`](compliance/tos-drift-checklist.md); a careers reader that breaks shows in the morning list as `Careers site changed`.

## 6. MVP Scope

### 6.1 In Scope

The MVP is exactly the MUST features (§4), whose single measurable goal is that Bruno submits **one real job application** end-to-end using ProPulse. Summarized:

- **Discovery:** FR-1 (Watcher, LinkedIn only), FR-2 (Relevance Scoring).
- **Context:** FR-3 (target-form field anticipation, narrow MVP coverage).
- **Package Generation:** FR-4 (baseline CV Adaptation), FR-5 (Ensemble ATS × Recruiter — flagship), FR-6 (open-question answer generation).
- **Human Validation:** FR-7 (Application Brief), FR-8 (Submission Model A2 on employer ATS hosts, with Copy Package / A1 as the fallback — amended 2026-09-22).
- **Suivi:** FR-9a (Application history, lightweight, user-facing), FR-9b (Action Audit Log, structured pipeline log).
- **Portfolio:** FR-10 (public repo + README), FR-11 (ADRs).
- **Operations:** FR-12 (Cost Meter), FR-13 (Local Encrypted Storage).

Platforms: Windows 11 + macOS 14+ (Apple Silicon). Deployment: local Docker Compose.

### 6.2 Out of Scope for MVP

- **Offers Dashboard (backlog 1.3, v1.1).** Aggregate view of all Offers over time with filters and trends. Deferred: the Application Brief in FR-7 covers the MVP need (one Offer at a time).
- **Company Research agent (backlog 2.1, v1.1).** RAG over company site / press / values. Deferred: not required to send the first real Application; enables Cover Letter quality later.
- **Cover Letter generation (backlog 3.3, v1.1).** Deferred: many target forms do not require a cover letter; MVP focuses on the CV + open-answers path.
- **Journey Evidence Store (backlog 5.2, v1.1).** Enhanced storage of Application artifacts (interview notes, rejection emails, adapted CVs). Deferred: FR-9a's lightweight history is enough for MVP.
- **LLM observability platform features (backlog 6.2, v1.1).** Tracing itself moved into MVP on 2026-10-03 (opt-in, self-hosted Langfuse, ADR-0011). Still deferred: hosted LangSmith datasets, online evaluations and quality dashboards.
- **Scripted live demo (backlog 6.4, v1.1).** Reproducible 5-minute demo path a recruiter can be walked through. Deferred: the README + ADRs cover the MVP portfolio surface.
- **Silence Inference (backlog 5.3, Could — v1.1).** `[NOTE FOR PM]` This is the emotionally load-bearing Closure differentiator and ProPulse's long-term moat versus any other job-hunt tool. Deferred to v1.1 because it depends on the Journey Evidence Store and is not required to prove utility or portfolio in MVP. **Revisit if v1.1 becomes tight** — cutting Silence Inference weakens JTBD-3 permanently, not just for a release.
- **Application CRM (backlog 5.1, Won't).** Full pipeline tracker with rich statuses. Excluded: competes with the "one-click validate" simplicity that Principle 1 demands; reconsider only if real submission volume makes FR-9a insufficient.
- **Alerts (email/Slack notification on high-relevance Offers).** Deferred to v1.1. Reason: MVP relies on Bruno opening the dashboard as part of the daily ritual (UJ-1); asynchronous push adds complexity not on the critical path to the first real Application. `[NOTE FOR PM]` — feature exists in the project brief and was silently absent from the initial draft; revisit as the first v1.1 candidate alongside the closure features.

## 7. Success Metrics

*Solo-launch calibration. Small number of load-bearing metrics; counter-metric explicit.*

**Primary**

- **SM-1: First real end-to-end submission.** Within 2 weeks of MVP shipping, Bruno submits at least 1 real job application prepared end-to-end by ProPulse (Offer collected by FR-1 → Package generated by FR-4/5/6 → reviewed on the Application Brief FR-7 → submitted manually by Bruno via Copy Package FR-8). Validates the full FR-1 through FR-8 chain.
- **SM-2: Sustained use, not abandonment.** Bruno uses ProPulse at least weekly for 4 consecutive weeks post-MVP without abandoning it. Weekly use = at least one Application Brief opened and either actioned (Copy Package) or explicitly dismissed. Validates the friction-reduction thesis of JTBD-1.

**Secondary**

- **SM-3: Portfolio signal received.** Within 3 months of the repository being made public, the ProPulse GitHub repo receives at least 1 unsolicited signal (star, fork, LinkedIn message, direct email) from a GenAI-adjacent developer or recruiter who arrived via the repo. Validates FR-10 and FR-11 (JTBD-2).

**Counter-metrics (do not optimize)**

- **SM-C1: Applications submitted per week.** *Do not optimize this upward.* Higher is not better if quality drops. If Bruno finds himself submitting many low-quality Applications because ProPulse made it too easy to skip careful review, that is a failure mode, not a success. This counter-metric counterbalances SM-2: sustained *use* must not degrade into sustained *shotgunning*.

## Cross-Cutting NFRs

*(Applies across all Features unless a Feature-specific NFR overrides.)*

- **Performance — per-Offer processing budget.** End-to-end generation of an Application Package for a single Offer (FR-4 + FR-5 + FR-6) has the following targets, measured via structured JSON logs per FR-9b (Watcher pull excluded):
  - **Median single-Offer end-to-end processing time:**
    - macOS 14+ M3 (Apple Silicon): **≤ 90 seconds**
    - Windows 11 (desktop-class CPU, 32 GB RAM baseline): **≤ 120 seconds**
  - **P95 latency** ≤ 2× median target on the respective platform.
  - **LLM call latency** is logged per component; the slow-path threshold (>60s) tags the call for review.
  - **Regression test:** median latency measured on the eval corpus (Open Question 5) must stay within targets; CI fails otherwise.
  - `[ASSUMPTION]` these thresholds are the outer tolerance for "still feels like a check-and-click"; revisit if user testing shows the perception threshold is lower.
- **Reliability — idempotent re-runs.** Every generation step (FR-2, FR-3, FR-4, FR-5, FR-6) can be re-invoked on the same inputs and either produces the same output or a new comparable output without corrupting prior state. No partial writes to the Journey Evidence Store or Application history.
- **Reliability — graceful degradation.** If any Source is down, the pipeline continues on the remaining Sources (FR-1 consequence). If the Ensemble fails (e.g., Judge model unavailable), the Application Brief still renders with the baseline CV Adaptation output (FR-4) and a warning that the Ensemble did not complete.
- **Observability — MVP minimum plus opt-in tracing.** MVP: every LLM call is logged locally with timestamp, prompt hash, model, latency, token count (see FR-9b). **Amended 2026-10-03:** MVP also offers opt-in tracing of every model call and of the Ensemble graph through the LangSmith SDK in OpenTelemetry mode, exported to a self-hosted Langfuse on the user's machine (ADR-0011). Traces carry metadata and hashes by default; prompt and output text only on an explicit flag. Off by default. LangSmith platform features (datasets, evals) remain v1.1.
- **Observability — structured JSON logging (project-wide).** All components emit JSON to stdout with `{timestamp, component, level, event, ...}`, per the project conventions. This is the substrate FR-9b builds on and the format Cost Meter (FR-12) writes into.
- **Testing.** pytest coverage ≥ 80% on scoring, parsing, and ensemble-judging logic per the project conventions. Coverage report published in the repo README badge.
- **Maintainability — ADRs.** Every non-trivial architectural change ships with an ADR (FR-11). Discipline enforced by convention, not by tooling.
- **Cross-platform.** MVP runs on Windows 11 and macOS 14+ (Apple Silicon). Avoid platform-locked dependencies; prefer Python + Docker abstractions.
- **Tone contract (see FR-5 feature-specific NFR).** All Recruiter-facing text calibrated to Bruno's professional voice; no hype vocabulary, no unearned superlatives, no performative language.

## 8. Open Questions

1. **LinkedIn access strategy.** Which access pattern for LinkedIn is legally acceptable AND practically viable in 2026? Candidates: (a) official LinkedIn Jobs API via a partner program, (b) RSS or email-digest feeds, (c) authenticated Playwright session as Bruno's own account. Needs a dedicated research spike and a recurring maintenance story on the backlog (per The project brief).
2. **Local LLM quality for the Judge.** Will locally-runnable models (via Ollama or LM Studio on Bruno's M3 Max) reach acceptable quality for the Ensemble Judge role, or will the Judge require Claude API fallback? Requires an eval before Solutioning locks the inference strategy. Directly affects the €10/month Cost cap.
3. **Kill Switch trigger definition.** Under what precise condition does Bruno cut MVP scope (abandon the "10 Musts" scope contract)? Proposed checkpoint: after 5 working days of intensive effort with no end-to-end run yet completed, drop Cross-Platform to Windows-only and drop the Ensemble to a single-prompt adaptation. To confirm and detail in addendum §7.
4. **Target-ATS detection at scale.** For FR-3, how does the app detect Workday vs. Greenhouse vs. SmartRecruiters vs. Lever vs. custom at scale? Two candidate approaches: (a) a pattern registry (deterministic, brittle to changes), (b) LLM-inferred field mapping from the recruiter site's HTML (adaptive, higher cost). Hybrid likely; MVP restricts to the narrowest case (see addendum §4).
5. **Ensemble eval methodology and corpus.** Ensemble quality (FR-5) is the flagship claim of ProPulse and currently has no defined measurement. Before MVP ships, define:
   - **Eval corpus:** minimum 10 historical Offers Bruno considered relevant, each annotated with "what a good adapted CV looks like" (either Bruno's own manual adaptation, or expert review).
   - **Baseline:** single-prompt adaptation output (no ensemble).
   - **Metric:** aggregate score across the 5 Judge criteria (see FR-5).
   - **Regression rule:** any change to Ensemble prompts, models, or weights that drops aggregate score below 90% of the current baseline fails CI.
   - **Deliverable:** `eval/ensemble/README.md` in the repo, with corpus + baseline + regression script.
   - **Owner:** Bruno. Revisit at end of Solutioning.

## 9. Assumptions Index

- **§2.3 (UJ-1).** The recruiter's site accepts pasted content into standard form fields without exotic input handling. (If not, degrade to CV-only submission.)
- **§4.1 FR-2 Notes.** Bruno's canonical profile is provided as a structured file at a known path; format defined in Solutioning.
- **§4.3 FR-5 Tone contract.** Full voice profile (positive examples of Bruno's writing to imitate) to be produced in Solutioning; MVP relies on denylist + sentence-length rule only.
- **§4.3 FR-6 Consequences.** Per-field character budgets to be defined in Solutioning based on ATS pattern registry — MVP uses conservative defaults (e.g., 500 chars for short-answer fields, 2000 chars for cover-letter-like fields).
- **§4.4 FR-8 Consequences.** Bruno wants to record submission himself (via explicit marking) as the audit signal that he did the actual submitting.
- **§Constraints / Privacy.** Local encrypted storage will be filesystem-level or SQLite-with-encryption; mechanism chosen in Solutioning. (See FR-13 for the enforced surface.)
- **§Cross-Cutting NFRs / Performance.** The per-platform latency thresholds (≤ 90s macOS M3, ≤ 120s Windows 11) are the outer tolerance for perceived friction; revisit if lower.
- **All FRs.** Bruno's canonical CV exists in a usable, up-to-date form at the time MVP begins. (Not blocking for PRD; blocking for adapter design in Solutioning.)
- **JTBD-3 / UJ-3.** The Closure feature (Silence Inference, v1.1) is deferred without loss of eventual delivery; if v1.1 scope tightens, Silence Inference is protected from cuts as long as it is technically feasible.
