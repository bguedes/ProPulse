# The captured careers fixtures are anonymised

These files began as real answers, read on 2026-10-03 by `scripts/capture_careers_fixtures.py`
(story 8.5). Before they were committed, they were anonymised (story 7.4). No file here names a
real employer, a real posting or a real person. `test_captured_anonymised.py` checks it on every
run, and also that no fixture holds an e-mail address or a phone number and that every manifest
URL is on a `.example` host or a public ATS API.

## The fictitious employers

Each original name maps to one fictitious name, the same everywhere: file names, hosts, board
slugs and text. Which real employer each one stands for is kept out of the repository, in a
git-ignored local note beside the captures (see the capture script's docstring).

| Fictitious name | ATS kind | Host or board slug | Files |
|---|---|---|---|
| Northwind Consulting | Workday | `northwind.wd103.myworkdayjobs.example`, tenant `northwind`, sites `NorthwindCareers` and `NorthwindLeadershipCareers` | `northwind_*` |
| Contoso Group | SuccessFactors | `careers.contoso.example` | `contoso_*` |
| Fabrikam Advisory | Phenom | `careers.fabrikam.example` | `fabrikam_*` |
| Tailspin Systems | Phenom | `careers.tailspin.example` | `tailspin_*` |
| Litware | Greenhouse | board `litware` | `greenhouse_*` |
| Adventure Works | Lever | board `adventureworks` | `lever_*` |
| Wide World Importers | Ashby | board `wideworldimporters` | `ashby_board.json` |

`.example` is a reserved top-level domain, so none of these hosts can ever resolve. The public
ATS API hosts (`boards-api.greenhouse.io`, `api.lever.co`, `api.ashbyhq.com`) and their job-board
hosts are kept: they belong to the ATS vendors, which the readers address by design.

The tests build their registry from these entries (`REGISTRY` in
`tests/unit/adapters/careers/captured.py`), not from `config/employers.example.toml`.

## What was changed, and what was kept

Kept, because the readers depend on it: each file's format and nesting, the JSON keys, the
sitemap namespaces and the `xhtml:link` alternates, the number of entries the tests count (25
sitemap postings, 5 Workday search results, at least 3 board jobs), the JSON-LD blocks of a
Phenom page and their order (`JobPosting`, then `WebPage`, then `BreadcrumbList`), and the
HTML-escaping style of each description field (escaped in the Phenom JSON-LD and in Greenhouse
`content`, raw elsewhere).

Changed:

- **Names, hosts and slugs**, as in the mapping.
- **Posting titles and locations** in URLs, titles and location fields: a neutral title and a
  city from a fixed list, the same for one posting wherever it appears.
- **Posting ids** (requisition numbers, Greenhouse job ids, Lever and Ashby UUIDs): renumbered,
  with the same length and shape, the same everywhere.
- **Posting bodies**: replaced by a short fictitious description with the same markup (headings,
  paragraphs, lists). No real person, e-mail address or phone number is left.
- **Pages**: a Phenom or SuccessFactors page is reduced to its skeleton: the head with its
  JSON-LD blocks, a body with header, navigation, the posting and footer. The site's script
  bundles and styles are replaced by an empty `<script>` and `<style>` each. The SuccessFactors
  page keeps its reading path: no `<main>`, no JSON-LD, the text inside the body chrome.
- **Trimmed**: the Lever board to 5 postings, the Workday search facets to 3 values each, with
  office addresses replaced by city names.

## Procedure for a new capture

What the capture script writes is real and stays private until it is anonymised. Never commit
it as captured.

1. Run the capture script. It overwrites the files here with real answers named after the real
   employers.
2. Rename each file, and its `manifest.json` key, to its fictitious employer (the local note
   holds the key; a new employer gets a new fictitious name, added to the table above and to
   the local note).
3. In every file, `manifest.json` included: replace each host, tenant, site and board slug with
   its fictitious one, then each company name (long forms, brands and subsidiaries too) with
   its fictitious name.
4. Replace each posting's title and location with a neutral one, and its id with a renumbered
   one of the same shape, identically wherever the posting appears (sitemap, page, manifest,
   JSON-LD, search result, detail).
5. Replace every posting body (`description`, `content`, `jobDescription`, `descriptionHtml`,
   `descriptionPlain`, Lever `lists` and `additional`) with fictitious text in the same markup
   and the same escaping. Reduce each HTML page to its skeleton as above.
6. Search the result for e-mail addresses, phone numbers, people's names and office addresses,
   and remove any.
7. Update the contract tests if a count changed, then run
   `uv run pytest tests/unit/adapters/careers tests/integration/store/test_careers_health_flow.py`.
   `test_captured_anonymised.py` must pass. If a new employer or board was captured, add the
   SHA-256 digests of its names (short and long forms) to `REAL_NAMES` and `REAL_PHRASES` there.
8. Run the secret scan (`git ls-files -z | xargs -0 uv run detect-secrets-hook --baseline
   .secrets.baseline`) before committing.
