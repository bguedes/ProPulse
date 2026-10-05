# ToS-drift checklist: careers sources

The recurring ToS-drift maintenance story (epics, "Recurring: every careers source is still ours to read") runs this checklist. It covers every host the careers fetcher may read ([ADR-0010](../adr/0010-employer-postings-are-read-where-employers-publish-them.md)): each registry host declared in `config/employers.toml` (the shipped example lists the measured ones) or accepted in the app (story 8.6a), the three public ATS APIs and the paths the board probe asks on them, and Workday's `/wday/cxs` search, the one undocumented source.

Run it at least once a month, on the day a `Careers site changed` notice appears in the morning list, and before adding a registry entry. Record each run as one line in the log at the end.

## For every host

1. Open its `robots.txt`. Check that the paths the readers use are still allowed for `*` (the fetcher obeys `robots.txt` at run time, but a new `Disallow` is a signal to re-read the terms), that the sitemap the registry declares is still listed or still served, and whether a `Crawl-delay` was added (the fetcher honours one larger than its 1 s spacing).
2. Open its terms. Look for a new clause on automated access, crawling, or reuse of job postings. A clause that forbids reading what the site publishes for machines stops the reader: remove the registry entry and record why.
3. Run `uv run python scripts/capture_careers_fixtures.py <name>` for a reader that changed, then `uv run pytest tests/unit/adapters/careers/test_contracts.py`. A failing contract test is a reader to fix before its notice clears.

## Hosts

| Host | Source read | `robots.txt` | Terms |
| --- | --- | --- | --- |
| `careers.capgemini.com` | SuccessFactors sitemap, posting pages (Capgemini) | <https://careers.capgemini.com/robots.txt> | <https://www.capgemini.com/terms-of-use/> |
| `accenture.wd103.myworkdayjobs.com` | Workday sitemaps, posting JSON, `/wday/cxs` search (Accenture, Avanade) | <https://accenture.wd103.myworkdayjobs.com/robots.txt> | <https://www.accenture.com/us-en/support/terms-of-use>, and Workday's <https://www.workday.com/en-us/legal.html> |
| `careers.bcg.com` | Phenom sitemap index, JSON-LD posting pages (BCG) | <https://careers.bcg.com/robots.txt> | <https://www.bcg.com/about/terms-of-use> (answers 403 to scripts: open it in a browser) |
| `careers.thalesgroup.com` | Phenom sitemap indexes (`fr/fr`, `global/en`), JSON-LD posting pages (Thales) | <https://careers.thalesgroup.com/robots.txt> | <https://www.thalesgroup.com/en/legal-notice> |
| `boards-api.greenhouse.io` | Greenhouse Job Board API, list and job | <https://boards-api.greenhouse.io/robots.txt> | <https://www.greenhouse.com/legal> |
| `api.lever.co` | Lever Postings API, list and posting | <https://api.lever.co/robots.txt> | <https://www.lever.co/terms/> |
| `api.ashbyhq.com` | Ashby Posting API, job board | <https://api.ashbyhq.com/robots.txt> | <https://www.ashbyhq.com/terms> |

A registry entry added to `config/employers.toml` adds a row here in the same change. An entry accepted in the app with a host of its own (a Workday tenant or a careers site, declared from a pasted apply URL, story 8.6b) adds its row at the next run: list the hosts accepted since the last logged run with `uv run python scripts/accepted_hosts.py` (ProPulse stopped; it reads the store read-only and sends no request; `--since YYYY-MM-DD` or `--all` to widen the window), and check each like the others. Nothing is ever sent to a pasted URL's host before its entry is accepted; after that, its first contact reads its `robots.txt` and records the `Sitemap:` lines on that host. A Greenhouse, Lever or Ashby entry adds no host. An entry revoked in the app ("Ne plus lire") leaves the fetcher's hosts at the next read; remove its row.

## The board probe (story 8.6a)

To propose an entry for a digest company the registry does not declare, ProPulse asks the three public ATS APIs above, and only these paths, with GET:

- `https://boards-api.greenhouse.io/v1/boards/<slug>/jobs`, the board's job list, and `https://boards-api.greenhouse.io/v1/boards/<slug>`, the board's name, asked only when the list matched one of the company's offers;
- `https://api.lever.co/v0/postings/<slug>?mode=json`, the posting list;
- `https://api.ashbyhq.com/posting-api/job-board/<slug>`, the job board.

On each run, also check that each API's `robots.txt` still allows these paths and that its terms still allow reading its public job lists; that `careers.toml` still caps the probe (`max_probe_companies_per_run`, `max_probe_requests_per_host`, `probe_interval_hours`, `max_probe_seconds`); and that the probe's audit entries (`careers.probe.run`) name no host but these three. A 429 or a 5xx leaves the host alone across runs for its `Retry-After`.

## The form driver's hosts (story 6.2)

The visible form driver ([ADR-0008](../adr/0008-visible-browser-pre-fill-and-the-submit-boundary.md)) opens only the application-form hosts of five ATS families, declared in code in `propulse/domain/form_hosts.py`; no registry entry, file or setting adds one. It reads and fills a form as the user, in a window he watches, and never submits. It stops at a visible CAPTCHA, a login step or an account-creation step. These hosts are not fetched by the careers fetcher, so `robots.txt` is not the test here: the terms are. On each run, open each vendor's terms and look for a new clause on automated access to its hosted application forms, or on filling them with software acting for the candidate. A clause that forbids it removes that family from `form_hosts.py`, through a story and an ADR-0008 amendment, never through configuration.

| Family | Form hosts | Terms |
| --- | --- | --- |
| Greenhouse | `boards.greenhouse.io` (including `/embed/job_app`), `job-boards.greenhouse.io`, `boards.eu.greenhouse.io`, `job-boards.eu.greenhouse.io` | <https://www.greenhouse.com/legal> |
| Lever | `jobs.lever.co`, `jobs.eu.lever.co` | <https://www.lever.co/terms/> |
| Ashby | `jobs.ashbyhq.com` | <https://www.ashbyhq.com/terms> |
| SmartRecruiters | `jobs.smartrecruiters.com` | <https://www.smartrecruiters.com/legal/> |
| Workday | `<tenant>.wd<N>.myworkdayjobs.com`, `wd<N>.myworkdaysite.com` | <https://www.workday.com/en-us/legal.html> |

Two consequences to keep in mind when reading the terms: an ATS form embedded on an employer's own domain (`?gh_jid=`, `?ashby_jid=` on a careers page) is on a host this table does not name, so the driver refuses it (`host_refused`) and the paste path applies; and a Workday form usually asks for an account, so it usually ends at `account_required` or `login_required`. Job-board hosts are also blocked inside the driver's browser at the network layer, for the window's whole life.

Also check, on each run, that `form_hosts.py` still lists exactly these hosts (`uv run pytest tests/integration/test_egress.py -k form_drivers`), and that the job-board denylist (`propulse/domain/job_boards.py`) still names every board the driver must refuse.

## Workday `/wday/cxs`: undocumented and fragile

`POST https://<tenant host>/wday/cxs/<tenant>/<site>/jobs` is what Workday career sites ask their own front end; Workday documents none of it. ADR-0010 allows it only for registry Workday tenants, because Workday caps its sitemaps at 100 postings. On each run, also check:

- the tenant's `robots.txt` still does not disallow `/wday/cxs`;
- the captured search page still reads (`test_a_captured_workday_search_reads_into_postings`), and the posting JSON still reads (`test_a_captured_workday_detail_reads_into_text`);
- the morning list carries no `cxs` notice. While one shows, resolution uses the Workday sitemap alone, then the paste: nothing is lost but the postings beyond the sitemap's 100.

## Log

| Date | Who | Hosts checked | Finding | Action |
| --- | --- | --- | --- | --- |
| 2026-10-03 | Story 8.5 | all of the above | Fixtures captured live; every `robots.txt` allowed the paths read | Checklist created |
