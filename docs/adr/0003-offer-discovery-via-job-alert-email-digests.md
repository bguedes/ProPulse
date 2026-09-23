# ADR-0003 — Offer discovery reads a mailbox, not a job board

- **Status:** Accepted
- **Date:** 2026-09-22
- **Binds:** FR-1 · **Spine invariants:** AD-5, AD-6
- **Resolves:** PRD Open Question 1

## Context

ProPulse needs a stream of job postings. The product brief named LinkedIn as the only source for the first release and listed three candidate access patterns: the official API, a feed or digest, or an authenticated browser session driven by Playwright.

Research on 2026-09-22 settled the first option: **there is no public or self-serve LinkedIn API for searching or reading job postings.** The Job Posting API is a partner-only, posting-side integration for applicant tracking systems, LinkedIn is not accepting new partners for it, and partner arrangements are priced for companies, not individuals. Option (a) is not a trade-off; it is closed.

That leaves two, and they are not equivalent in kind. Driving an authenticated session is a technical problem with a compliance shadow: it works, and it puts the account being automated at risk, which in this case is the author's own professional network — the single asset a job search cannot afford to lose. Reading a mailbox is a different category: the messages were sent to the user, by the platform, deliberately, and the user reads their own email.

## Decision

**Offer discovery reads job-alert digest emails from the user's own mailbox over IMAP, read-only.**

- The user configures job alerts on the platform in the normal way. The platform sends the digests it already sends.
- A `MailboxPort` adapter connects to the configured IMAP host with credentials held in the operating system keychain, reads, and never writes, deletes, moves or sends.
- Each digest is parsed into a canonical raw offer carrying source, native identifier, title, company, location, posted date, listing URL and snippet.
- That is deliberately all discovery yields. It is enough to score an offer for relevance and rank the morning's list, and it is not enough to generate an application package — see ADR-0004.
- ProPulse issues no request to LinkedIn, to any job board, or to any applicant tracking system, for any purpose (AD-0002's gateway and this adapter are two of exactly three permitted network destinations).

## Alternatives considered

**Official LinkedIn API.** Eliminated by research, not by preference. Documented here so the reader knows it was checked rather than assumed, and so a future reader knows when it was checked.

**Authenticated Playwright session as the user.** Genuinely viable and would give better coverage and freshness. Rejected for three reasons, in order of weight: it puts the author's real professional account at risk of restriction, which is an unacceptable downside for a tool whose purpose is finding work; it requires permanent maintenance against an adversarial, changing DOM; and it sits uncomfortably against the project's own stated compliance constraint. Left available as a documented v1.1 decision if digest coverage proves inadequate — but it would be a deliberate, reasoned amendment, not a quiet exception.

**Third-party job-data APIs.** Several vendors resell scraped listing data. Rejected: it moves the compliance question one layer away without answering it, it costs money against a ten-euro cap, and it sends the search criteria to a third party, which contradicts the local-only data constraint.

**Aggregating public RSS from other boards instead.** A reasonable v1.1 addition and no help for the first release, whose scope is LinkedIn only.

## Consequences

**Good.** Zero compliance risk and zero account risk. No DOM scraping, no rate limiting, no CAPTCHA, no user-agent games, no robots.txt interpretation. The adapter is small enough to test exhaustively against captured fixtures.

**Good, unexpectedly.** The abstraction is a mailbox, not a platform. Adding Welcome to the Jungle, Indeed or a company's own alert emails in v1.1 needs a parser, not a new access strategy.

**Costly.** Freshness is bounded by the platform's alert cadence rather than by polling frequency, and coverage is bounded by what the alerts contain. An offer that never appears in a digest never appears in ProPulse.

**Fragile in one specific way.** The digest layout is undocumented and changes without notice. The parser is therefore contract-tested against captured fixtures and must fail loudly — "digest format changed, zero offers parsed" — rather than silently returning an empty list, which would look exactly like a quiet morning. A recurring maintenance story owns this for the life of the project.

**Operationally dependent.** The mailbox provider's authentication policy is now a dependency of the product. App passwords with two-step verification are confirmed working for personal accounts as of 2026-09-22, while the same provider already blocks them for managed workspace accounts. The port absorbs a later move to OAuth.
