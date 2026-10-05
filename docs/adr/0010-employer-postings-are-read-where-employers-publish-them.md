# ADR-0010 — Employer postings are read where employers publish them

- **Status:** Accepted. **Amended 2026-10-04** (see the amendment below): discovery proposes, the user declares. ProPulse may propose a registry entry, from a public Greenhouse, Lever or Ashby board probed by slug or from an apply URL the user pasted, and the user declares it in one action; only declared entries are read. **Amended 2026-10-05** (see the amendment below): a match whose evidence is unambiguous is confirmed by the overnight run, the Brief says so, and the user can reject it; every other match still waits for the user.
- **Date:** 2026-09-30
- **Binds:** FR-1a · **Spine invariants:** AD-5, AD-6, AD-29, AD-30
- **Amends:** [ADR-0008](0008-visible-browser-pre-fill-and-the-submit-boundary.md) (posting reads leave the driver)

## Context

[ADR-0004](0004-propulse-never-connects-to-a-recruiter-system.md) closed with a sentence written for this day: *"Whether one paste is acceptable is answerable only by living with it. If it is not, the path forward is an explicit amendment."* After living with it, the user's answer was that it is not. Every pursued offer costs two pastes, the posting text and the apply URL, in a product whose thesis is removing that kind of friction. His first instinct was to scrape LinkedIn quietly. That was dropped immediately, for the reason [ADR-0003](0003-offer-discovery-via-job-alert-email-digests.md) gives: the account at risk is the one he job-hunts with.

[ADR-0008](0008-visible-browser-pre-fill-and-the-submit-boundary.md) promised to remove the paste: *"the driver reading an allowlisted page makes it redundant."* That promise had a hole. The driver can only read a page whose URL it has, and the digest gives a LinkedIn listing URL, never the employer's. No part of the plan got from a digest offer to the employer's own posting. Epic 6, fully built, would still have asked for the apply URL.

That missing step is **resolution**. It was measured on 2026-09-30 against the 130 digest offers in the store, from 81 companies:

- **Guessing each company's ATS board from its name** found clean matches for about 24 offers (~18 %), and none at the large French employers the user actually targets.
- **A declared registry of target employers** (company → ATS + identifier), reading only what each employer publishes itself, found **14 of 17** of their digest offers. Thales 5/5 and BCG 3/3 through Phenom sitemaps with JSON-LD `JobPosting`, Avanade 2/2 through a Workday sitemap, Accenture 3/5 through Workday's search endpoint, Capgemini 1/2 through a SuccessFactors sitemap. Every hit carried the employer's real apply URL and, except Capgemini, the full description in structured form.

Under AD-5 as written, none of those reads was permitted: *"No HTTP client outside the form driver may target an allowlisted ATS host."* On 2026-09-22 the user had declined exactly this amendment in favour of the paste.

## Decision

**A GET-only fetcher, owned by `adapters/careers`, may read postings from registry-declared employer careers hosts, from sources published for machines, automatically and without a browser. Nothing that acts as the user becomes any less visible.**

- **Hosts are declared, not discovered.** The fetcher's permitted hosts are exactly those derived from `config/employers.toml`, plus `boards-api.greenhouse.io`, `api.lever.co` and `api.ashbyhq.com`. The AD-5 contract test asserts that the runtime set equals the declared set, as ADR-0009 does for hosted inference. LinkedIn and every job board are refused by name, with the same denylist as the driver.
- **The verb is GET.** No cookies, no credentials, no form endpoints, no browser, an honest user agent that names ProPulse, `robots.txt` fetched and obeyed, at least a second between requests to one host, sitemaps cached daily and revalidated conditionally. Every run writes an audit entry naming the hosts and the request counts.
- **The content is what employers publish for machines:** sitemaps listed in `robots.txt`, JSON-LD `JobPosting`, documented public ATS APIs. **One named exception:** Workday's `/wday/cxs` search, which the site's own front end uses and `robots.txt` does not disallow, but which is undocumented. It is allowed only for Workday tenants in the registry, labelled undocumented and fragile, contract-tested against a fixture captured from the live endpoint, and fallback-first: its result is merged with the sitemap's only when it reads; otherwise it is recorded `degraded` (or, unreachable, not at all) and the sitemap result is used alone, then the paste (story 8.5).
- **A match is a proposal.** Resolution persists candidates with their similarity, title, location and URL. A read posting is `fetched`, and FR-4, FR-5 and FR-6 refuse to run on it until the user confirms the match on the Brief, at which point it becomes `driven`. Rejecting it offers the next candidate or the paste. The paste path is never removed. `fetched` is derived, not stored: an offer is `fetched` while its hydration is `snippet_only` and its current candidate has a successful read; confirming stores `driven`. An apply URL the user pastes without the posting text is read the same way, in that request, when its host is a registry host or it is a public Greenhouse, Lever or Ashby board URL, read through that ATS's documented API whether or not the board is in the registry; the offer is stored `driven` directly, since choosing the URL is the confirmation (story 8.4c).
- **The driver shrinks.** Posting reads leave the host companion. Its interface is `read_form` and `fill_form`, and its protocol loses `read_posting`. The component that can act on the user's behalf gets a smaller surface.

The invariant from ADR-0008 survives with its meaning made explicit. *Hidden* means automation acting as the user: a session, an identity, a form. A declared GET of a page an employer publishes for crawlers carries no identity and fills nothing. The rule that never bends is unchanged: **nothing submits, and nothing touches LinkedIn.**

## Alternatives considered

**Resolve in the visible browser.** Add a `resolve_posting` operation to the companion and run it on an explicit click. It keeps AD-5 exactly as written, costs one click per offer instead of two pastes, and does no work overnight. It was the conservative option and was declined, because the user wants the morning list to arrive already hydrated.

**Guess the ATS for every company.** Needs no configuration. Measured at about 18 % with zero large French employers, which is too little to justify an adapter and its maintenance.

**Sitemaps only, without `/wday/cxs`.** Keeps every read on a source published explicitly for machines. Workday caps the Accenture sitemap at 100 postings, so Accenture would drop to about 0 of 5 and go back to the paste. The user chose coverage and accepted the fragility.

**Scrape LinkedIn.** Not reopened. ADR-0003 and ADR-0008 refused it by name, and nothing here weakens that.

## Consequences

**Good.** For registry employers the ritual loses both pastes: the morning list arrives with postings already read, and the user's only action is confirming a match he can see. Structured sources (JSON-LD, ATS JSON) give cleaner text than a paste from a rendered page.

**Good.** The driver, the one component that can act as the user outside the machine, loses an operation. Epic 6 stays droppable, and the fetcher does not depend on it.

**Costly.** A fifth destination class and a new adapter with five readers (Phenom JSON-LD, Workday sitemap and detail JSON, Workday search, SuccessFactors HTML, Greenhouse/Lever/Ashby APIs), each with fixtures to capture and keep current. The recurring ToS-drift story now covers every registry host and the Workday endpoint.

**Costly, and the user maintains it.** Coverage depends on the registry. An employer not listed is not resolved. That is the design: coverage by declaration, not by guessing.

**Fragile in one named place.** `/wday/cxs` can change without notice. It fails loudly into `degraded` rather than quietly into an empty list, and the Workday sitemap and the paste remain behind it. The same holds for every reader (story 8.5): each index and detail read appends its source's health to the append-only `careers_health` table, a source that answered with content and yielded nothing parsed is `degraded` with a named cause, and the morning list names every degraded employer and source until a later `ok` read clears it. Each reader is contract-tested against fixtures captured from its live source, and the recurring ToS-drift checklist ([`docs/compliance/tos-drift-checklist.md`](../compliance/tos-drift-checklist.md)) covers every registry host and the endpoint.

**The line moved, and this record says so.** ADR-0004 warned that once one legitimate reason to connect exists, *"the boundary is a judgement call rather than a fact."* This decision answers with a boundary that is again a fact a test can assert: a declared host set, one verb, no identity. If a later change wants a host that is not declared, a verb that is not GET, or a source that is not published for machines, it is a new ADR, not a configuration change.

## Amendment — 2026-10-04

**Discovery proposes, the user declares.** Approved by the user on 2026-10-04.

**Context.** After the registry was built, the user's store held 157 digest offers, 155 of them snippet-only, because no entry had been written. Each new employer in a digest costs a manual lookup of its ATS and a hand-written entry. The user asked for applying to need as close to zero manual work as possible.

**Decision.** The boundary *"hosts are declared, not discovered"* keeps its meaning and gains a second way to declare. ProPulse may **propose** a registry entry. The user **declares** it with one explicit action. Only a declared entry is read.

- **Where a declaration lives.** In the file `config/employers.toml`, or as an entry accepted in the app, stored append-only in the encrypted store with its provenance and evidence (AD-23). The permitted hosts are derived from both, per run. The file wins a collision, and a click never fails boot. A revocation is one action and removes the entry's hosts at the next run. The companion does not write the file (AD-29).
- **What discovery may send.** Only GETs to the three public ATS API hosts this record already declares, on their documented list endpoints, for board slugs derived from a digest company's name alone. No other host is contacted to discover anything. A proposal derived from a URL the user pasted sends nothing to that URL's host before the user accepts it.
- **What makes a proposal.** A board is proposed only when it lists a posting matching one of that company's digest offers, at the resolution floor, with the location check. A board that merely exists is not proposed.
- **What discovery may never do.** Use a search engine, read LinkedIn or a job board, probe candidate hosts on an employer's or an ATS's domain, or accept on the user's behalf. Accepting an entry never widens the form driver's allowlist.
- **One click on the Brief.** Accepting a proposal from an offer's Brief also confirms that offer's match, since the user sees that posting's title, location and host, as story 8.4c treats a URL the user chose. Accepting from the morning list confirms no match.

**Alternatives considered.** A search engine to find careers domains: a new destination class, a third party that learns which employers the user targets, and terms and cost issues. Declined. Guessing Workday tenant hosts (`<tenant>.wd<N>.myworkdayjobs.com`): about twenty GETs per company to undeclared hosts, and the career-site name still cannot be guessed. Declined, and deferred behind an ADR of its own if it is ever wanted. Auto-accepting a board with a title match: discovery without declaration. Declined.

**Consequences.**

**Good.** A new start-up or scale-up employer on Greenhouse, Lever or Ashby costs one click. A large employer on Workday, Phenom or SuccessFactors costs one pasted URL, once per employer and not per offer.

**Costly.** Two append-only tables, a registry read per run instead of once at boot, and a contract test whose declared set now has two sources. The ToS-drift checklist must pick up hosts accepted in the app at its next run.

**Known limitation.** Measured on 2026-09-30, guessing boards from company names found clean matches for about one offer in five, and none at the large French employers. Coverage of those employers still depends on the user declaring them, from the file or from a pasted URL.

## Amendment — 2026-10-05

Taken by the user on 2026-10-05 (Epic 9), after he found applying too heavy to be of use. Each `fetched` offer asked for a click on a match that was, most of the time, obviously right.

**A clear match confirms itself.** The overnight run confirms a match, with actor `system`, when all of these hold: the top candidate's similarity is at or above a configured threshold (default 0.85, never below 0.70); the offer's and the posting's locations are both known and compatible; the runner-up, if any, is at least a configured margin below (default 0.20); and the posting was read `ok`, with a description and an apply URL. The offer becomes `driven`, exactly as after the user's confirmation. Every other match still waits for him. The feature can be switched off in `config/careers.toml`.

**The user can always say no.** The Brief shows the posting used, its host and location, and that it was confirmed automatically, with `Ce n'est pas elle`. Rejecting it supersedes that hydration, makes any package generated from it unusable for copy or pre-fill, and runs the existing rejection walk; the next candidate is never confirmed automatically for that offer.

**What does not change.** What is read, from which hosts, and how: the egress rules of this record and AD-5 are untouched. A registry entry is still declared only by the user. Confirmation is the only decision this amendment lets the system take.

**Alternatives considered.** Keeping every confirmation manual: safe, but it asks for a click the user does not need on most offers. Declined. Confirming every candidate above the resolution floor: the floor is 0.45 and lets wrong postings through. Declined.

**Costly.** A wrong automatic confirmation costs an overnight generation on the wrong posting, and the user must notice it on the Brief. The thresholds trade fewer automatic confirmations for that risk, and the Brief always names the posting used.
