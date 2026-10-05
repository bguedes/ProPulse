# ADR-0008 — A visible browser may fill the form. Only a hand may submit it.

- **Status:** Accepted. **Amended by [ADR-0010](0010-employer-postings-are-read-where-employers-publish-them.md) on 2026-09-30:** posting reads move from the driver to a GET-only careers fetcher. The driver keeps `read_form` and `fill_form`. **Amended 2026-10-04** (see the amendment below): the driver may set a plain native radio or checkbox through one audited helper, declines controls with inline handlers, and stops a fill when the page itself acts; submitting stays absent, and the residual risk of page scripts is stated. **Amended 2026-10-05** (story 6.2, see the amendment below): the form hosts are declared in code, the job-board denylist is asked first and job-board hosts are blocked at the network layer, CAPTCHA, login and account walls stop the driver with named statuses, and a refused or walled window is closed, never handed over. Also on 2026-10-05 (story 6.5, see the second amendment of that date): the field-mapping confidence threshold is resolved (story 6.5): a field is typed only on an exact match of its read reference, cleaned label and compatible kind, from an observed list; anything else is left empty and reported. Also on 2026-10-05 (Epic 9, see the third amendment of that date): one `Pré-remplir` action reads the form, then fills it; a read that reveals new or changed questions drafts only those and stops for review before any fill; the companion's `status` reports when a handed-over window closes, and the app asks whether the application was sent, marking nothing without the user's answer.
- **Date:** 2026-09-22
- **Binds:** FR-3, FR-6, FR-8, FR-13 · **Spine invariants:** AD-5, AD-6, AD-7, AD-29, AD-30
- **Supersedes:** [ADR-0004](0004-propulse-never-connects-to-a-recruiter-system.md)

## Context

[ADR-0004](0004-propulse-never-connects-to-a-recruiter-system.md) held that ProPulse opens no connection to any recruiter system, for any purpose. Field anticipation therefore came from a static registry of applicant tracking system templates, keyed on the apply URL's host, and the full job posting arrived by paste.

The user read that design and made an objection the architecture had no answer to.

A static registry knows what Greenhouse asks in general. It cannot know what *this employer* added to *this posting* — "Why Mistral?", "Describe a GenAI system you took to production", "What is your experience with agent frameworks?" Those custom free-text questions are precisely the expensive ones to write, and they are the entire reason FR-6 exists. A registry-only field list makes the application's best moment — opening the review screen and finding a credible answer already drafted to a question you had not thought about — structurally impossible.

The objection was correct, and it was not a small gap. The standard fields the registry does cover — name, email, profile link, salary expectation, availability — are the cheap ones. The architecture was confidently solving the easy half.

Two fixes were available. The smaller one kept ADR-0004 intact: paste the form page as well as the posting, and extract the field list from the pasted text. The larger one was to promote submission model A2 — already specified as the intended v1.1 upgrade — into the first release. **The user chose A2**, with its consequences stated in advance: this record supersedes ADR-0004, four sections of the product requirements need amending, and the estimate is two to three days on a five-to-seven day budget.

## Decision

**A visible browser, driven by ProPulse and watched by the user, may read and fill an employer's application form. Nothing in the system can submit it.**

The invariant that survives from ADR-0004 is not *no connection*. It is **no hidden connection, and never a submit**.

- **Scope is employer applicant tracking systems only** — Greenhouse, Lever, Ashby, SmartRecruiters, Workday. These forms are generally public and unauthenticated. **LinkedIn and every other job board are excluded by name**, because they require an authenticated session on the account the user is job-hunting with, which is the exact risk [ADR-0003](0003-offer-discovery-via-job-alert-email-digests.md) declined for discovery. Offers that live only on LinkedIn keep the clipboard path.
- **The driver's interface has three operations** — read a posting, read a form, fill a form — and **no operation that clicks, submits, or dispatches an event to a submit control.** The capability is absent from the interface, not guarded by a flag, because a pre-fill driver is a submit driver with one line commented out and that difference must be structural.
- **The browser is visible and never headless.** The user watches it work. It never answers or bypasses a CAPTCHA, never fills a credential field, never creates an account, and stops with a named status at an authentication wall.
- **The field list is now observed, with the registry as fallback.** Observed fields carry their real labels, types and required flags, custom questions included. Where no drive happened, the registry supplies an anticipated list with the existing warning. The two are the same shape and are distinguished by confidence, never silently merged.
- **A pre-fill reads a frozen package snapshot, never live state** — requesting one on an unfrozen package freezes it first, so the file on disk and the text in the browser always describe the same version.
- **A visible browser cannot live in a container**, so the launcher becomes a full host companion holding key custody and the driver, talking to the container over a loopback port guarded by a per-start token.

## Alternatives considered

**Keep ADR-0004; add a second paste of the form page.** Preserves the no-connection position exactly, costs about half a day, and yields an exact field list including custom questions. Genuinely good, and the recommended option at the time. Rejected by the user in favour of removing the manual step entirely.

**Keep the registry alone and accept the gap.** Cheapest, and defensible on the argument that custom questions are written once and reused. Rejected: the reuse argument is weak, because the questions that differ between employers are the ones worth tailoring.

**Include LinkedIn Easy Apply in scope.** Maximum coverage, including postings that never leave the platform. Rejected as scope: it needs an authenticated session on the user's professional account, and automating that account is the risk this project already refused once. Declined rather than deferred — revisiting it means answering the risk, not writing an adapter.

**Run the driver headless and show a screenshot.** Simpler to deploy, since it could stay in the container. Rejected on principle and on compliance: an invisible automated session is exactly the pattern the project's compliance position rejects, and the user's ability to watch the form being filled is part of what keeps the human in the loop rather than merely nominally responsible.

**Drop Docker and run everything natively**, since key custody, local inference and now a browser all live on the host. A real option, and it would simplify the quickstart. Rejected by the user in favour of keeping the container and adding the companion, which preserves the documented deployment model and keeps the host/container boundary explicit.

## Consequences

**Good.** The original objection is fully answered. The field list is what the form actually asks, so drafted answers address real questions. The manual paste of the posting disappears too, because the driver reading an allowlisted page makes it redundant. The flow becomes the one the user wanted from the start.

**Good.** The human-in-the-loop guarantee is arguably *stronger* than under the clipboard model. Under A1 the user pasted values he might not re-read. Under A2 he watches the form being filled and then reads the completed form before submitting.

**Costly, and the estimate is the honest one.** Two to three days on a five-to-seven day budget: the host companion and its protocol, form introspection, field mapping, the submit guard, and the failure paths for authentication walls, CAPTCHAs and multi-page flows. The Kill Switch order already covers an overrun — A2 drops back to Copy Package, which remains a complete path and needs no rework to re-expose.

**Costly.** A third host-side component. The supported entry point was already the launcher rather than a bare compose command; it is now a process that stays running, and the public quickstart has to explain it.

**A new exposure, named rather than glossed.** The companion can drive a browser and holds the database key, on a loopback port. Any other process running as the user could talk to it, so the protocol is token-guarded per start and exposes a closed set of named operations with no general navigate-or-execute call.

**The weakest link is field mapping.** Matching "salary expectation" to a control whose label is whatever the employer wrote is the part most likely to be quietly wrong, and a wrong mapping types a right answer into a wrong box. Below a confidence threshold the driver leaves the field empty and says so rather than guessing. Where that threshold sits is unresolved.

**The compliance position is now a narrower claim, and has to be stated as one.** "We never connect to a recruiter's system" was simple and absolute. "We drive a visible browser as the user, on public employer forms, and never submit" is more defensible in substance and requires more care in how it is described — including in the public README, where overclaiming would be worse than the original limitation.

## Amendment — 2026-10-04

Taken by the user while story 6.1 built the driver (decisions 5 and the "detection and stop" decision of the same day). Employer forms ask yes-or-no questions as native radio buttons and checkboxes: the contract type, the right to work, the privacy consent. Setting them needs Playwright's `check`, which the first reading of this record ruled out together with every other call that clicks.

**The driver may set a plain native radio or checkbox, through one audited helper.** What is checked before every call: the element is an `<input>` whose `type` is exactly `radio` or `checkbox`; it carries no `role` other than `radio` or `checkbox`, and no `formaction`, `formmethod` or `formtarget`; and it sits inside no button, no link, and no element whose role is `button` or `link`. A target that fails any condition is declined as `not_plain_choice`, and nothing is called on it. Every call the helper makes is recorded in the result, and audited by label and reference like a typed field, never by its value. These checks are structural: they say what the element is, not what scripts on the page will do with it.

**The submit capability stays absent rather than guarded.** The driver still has no API that clicks, presses a key, dispatches an event or runs page script. A static test fails the build if any of them is named in the driver's code, and if `check`, `uncheck` or `set_checked` appears anywhere but inside that one helper. Custom widgets (ARIA comboboxes, styled divs) are still declined and reported, never clicked.

**Page scripts are declined where they can be seen, and detected where they cannot.** Setting a value fires the page's own events, and a page script can answer them by sending the form. Two rules follow:

- A target whose element, an ancestor or its form carries an inline `on*` handler (`onchange`, `onclick`, `oninput` and the rest) is declined as `page_script_attached`. So is a target inside a shadow root, where the ancestor checks cannot see.
- While a fill runs, the page is watched passively, through its `request`, `framenavigated` and `popup` events; nothing is intercepted, and JavaScript stays on. After each value is set, a request that is not a GET, a main-frame navigation or a popup stops the fill at once with the status `page_acted`. The result and the audit record what happened (method and host, never a body or a query) and say plainly that the page itself may have sent the form, so the user checks the employer's site before marking anything. The page's URL is checked again after it loads and before every value is set: a redirect or a refresh to another host stops with `host_refused`.

**The residual risk, stated.** The driver has no submit operation, and fields with inline handlers are declined. A page script attached with `addEventListener` can still act on a fill's events: such a script is invisible to the driver beforehand. It is detected after the fact and stops the fill, but it cannot be excluded in advance, and what the page sent before the stop has been sent. A test fixture shows exactly this case.

The cost is a narrower margin, and it is named here: `check` is implemented by Playwright as a click on the element, and every set fires events the page may act on. The structural checks, the static confinement, the declined inline handlers and the stop on the page's own action are what keep the margin small; they do not close it. The architecture spine's AD-5 records the widened verbs in the same dated amendment.

## Amendment — 2026-10-05

Taken while story 6.2 built the allowlist, on the recommended option at every choice (the user asked for it on 2026-10-04).

**The form hosts are declared in code.** `propulse/domain/form_hosts.py` names exactly the application-form hosts of the five families this record scopes: Greenhouse (`boards.greenhouse.io`, `job-boards.greenhouse.io` and their `eu` hosts), Lever (`jobs.lever.co`, `jobs.eu.lever.co`), Ashby (`jobs.ashbyhq.com`), SmartRecruiters (`jobs.smartrecruiters.com`), and Workday by two patterns (`<tenant>.wd<N>.myworkdayjobs.com`, `wd<N>.myworkdaysite.com`), over https on port 443 only. The vendors' API, marketing and help hosts carry no form and are refused. The policy takes a scheme, a host and a port and nothing else: no registry entry, file, setting or variable widens it ([ADR-0010](0010-employer-postings-are-read-where-employers-publish-them.md)'s amendment of 2026-10-04). An ATS form embedded on an employer's own domain is therefore refused, and the offer keeps the clipboard path.

**The denylist comes first.** Before the floor and the policy, the driver asks the shared job-board denylist about the requested URL, the page it lands on, the page before every value is set, and every main-frame navigation and popup the page starts meanwhile. A match ends with `job_board_refused`, naming the board, and a requested board never opens a window. This gate is asked before the page's own actions, so a page heading for a board or a sign-in provider is named, not reported `page_acted`.

**Job-board hosts are blocked at the network layer.** The allowlist governs top-level navigation. To keep "nothing touches LinkedIn" true for child frames, popups and scripts too, the browser context carries one route, for the window's whole life, a handed-over window included: it aborts every request to a host the denylist names, and touches no request to any other host, whatever its method. This is not the general network wall the user declined on 2026-10-04: it never blocks the employer's form, and it never inspects or stops a request to an admitted host. The static surface test allows exactly this one route, pinned to the job-board predicate.

**Walls stop the driver, read-only.** After every load, once the page shows a control or a wall marker, and before every value is set, the driver looks for a visible CAPTCHA challenge (`captcha`), an account-creation step (`account_required`) or a login step, an identifier-first sign-in or a landing on a known sign-in provider (`login_required`). It never answers, bypasses or fills anything there; an invisible CAPTCHA that runs only on the user's own submit is recorded, not a stop. What was seen is named by closed markers, never by page text, and every such status leaves the offer on the Copy Package path.

**A refused or walled window is closed, never handed over.** The driver holds no session, so nothing is lost, and credentials are never typed into a window it opened. The user continues in his own browser from the clipboard path.

The cost, stated: most Workday flows ask for an account and will usually end at `account_required` or `login_required`, and an employer-hosted embed of an allowed ATS is refused until a later decision maps it.

## Amendment — 2026-10-05 (story 6.5)

Taken while story 6.5 connected the driver to the frozen package, on the recommended option (the user asked for it on 2026-10-04).

**The confidence threshold is set, and it is exact.** The Consequences above left open where the threshold sits. A field of the frozen package is typed only when the 6.4 read recorded its control's reference, the stored control still has the same cleaned label (the duplicate suffix aside) and a kind compatible with the field (an email into an email or text input, a phone into a tel, text or number input, a link into a URL or text input, an open question into a text input or a text area, the CV into a file input that accepts its format). Nothing fuzzy is matched, no value slot is guessed, and an anticipated list is never filled: the user reads the form first. Every field below the threshold is left empty and listed with a closed reason, and the driver re-checks label and kind at fill time.

**What is typed is the frozen version, and only it.** A pre-fill freezes or reuses the package in the same operation, and a re-read of the form freezes the next version, so the plan always names the form's latest read; the uploaded file is the version's own, checked against its recorded hash.

The cost, stated: the user presses `Lire le formulaire` once per form, a re-read after a freeze types a new version, and a field the employer labels differently between two reads stays empty until the next read.

## Amendment — 2026-10-05 (Epic 9)

Taken by the user on 2026-10-05, after he found the application of no use as it stood because applying was too heavy. On his best case, a registry employer with a Greenhouse form, applying took seven clicks in the app, in an order that punished reading the form after generating: the read reported the questions changed, the answers became stale, and the only remedy offered was a full regeneration, CV included.

**One action, two operations.** `Pré-remplir` makes the app call `read_form`, then, when every open question that read found has a current draft, freeze the package and call `fill_form`. The sequence runs in the container's pipeline. The companion's protocol stays exactly `status`, `read_form` and `fill_form`, and the driver's interface is unchanged: nothing here adds a way to click, submit or run page script. The read's window closes before the fill's window opens, so one window is open at a time.

**A form with new questions stops before it is filled.** When the read finds open questions without a current draft, new or changed, nothing is frozen and nothing is typed. Only those questions are drafted, by the answers stage alone; the adapted CV is never redone. The user reads the new drafts, and the fill starts only on his next click, `Remplir le formulaire`. Nothing is typed into a form that the user has not had the chance to read.

**A window opens only on the user's click.** Selecting an offer, opening its Brief, a generation started by the overnight run, and a match confirmed by the overnight run never open a window.

**The handed-over window's closing is reported, never acted on.** `fill_form` takes an opaque reference from the app, and the `status` operation reports the window that fill handed over: open or closed, and when it closed. The companion holds this in memory and writes nothing to disk. When the window closes, the Brief asks `Tu l'as envoyée ?`. Only the user's `Oui` calls the mark route; `Pas encore`, silence, a timer or the companion stopping mark nothing. When the fill ended `page_acted`, the question asks him to check the employer's site first.

**Alternatives considered.** A single companion operation that reads and fills in one window: one window instead of two, but it changes the closed protocol, and it would type answers drafted seconds earlier that nobody had read. Declined. Filling from any stored read without reading again: the driver re-checks labels and kinds at fill time, but a custom question the employer added since would go unanswered without a word. Declined. Marking the application submitted when the window closes: a closed window is not a sent form. Declined.

**Good.** On the best case, the user's part becomes `Pré-remplir`, reading the filled form, Submit on the employer's site, and `Oui`. Reading the form after generating costs a short drafting of the new questions, not a regeneration.

**Costly.** Every pre-fill now opens two windows in sequence, the read's and then the fill's, so it takes a few seconds longer than a fill alone. The `status` operation now carries state about a window, which it did not before.

**Known limitation.** The app cannot know whether the form was sent. A closed window is the moment to ask, never the proof; the user's answer is the only record.
