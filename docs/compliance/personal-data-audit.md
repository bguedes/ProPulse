# Personal-data and secrets audit (story 7.4)

The repository is about to become public. This audit checks that no secret, CV content, profile
data, evaluation corpus or other personal data is in the tracked tree or in its history, and
records what was fixed. It was run on 2026-10-04, on `main` at `02bfde7` with the uncommitted
work of Epics 4 and 7 in the working tree.

No secret value is printed here. A value found by a search is described by its kind and where it
was found.

## Scope

- **Tree:** every file `git ls-files` lists (663 at the time), read from the working tree so that
  uncommitted changes count, plus every untracked file that is not ignored (the Epic 4 work about
  to be committed). Binary fixtures were opened: the persona's `.docx` (its XML parts) and `.pdf`
  (its metadata).
- **History:** all 51 commits on every ref, through `git log --all -p` (every added and removed
  line), plus the list of every path that ever existed (`git log --all --name-only`) and of every
  deleted path (`--diff-filter=D`: none).
- **Ignore rules:** `.gitignore`, the local `.git/info/exclude`, and what sits in the working
  folder but is not tracked.

## What was searched, and how

`scripts/audit_personal_data.py` runs the same regular expressions over the tree and over every
added or removed line of the history. It never prints a matched value: each distinct value is
shown as a short SHA-256 fingerprint with its length, and the local `.env` values are compared
as text and reported by fingerprint. Re-run it before the first push and after any
`git filter-repo`:

```bash
uv run python scripts/audit_personal_data.py
```

The patterns:

| Search | Pattern (summary) |
| --- | --- |
| E-mail addresses | `local@domain.tld` |
| Phone numbers | French (`+33` or `0[1-9]` then four pairs) and international (`+<country> …`) |
| API keys | `sk-…` (Anthropic `sk-ant-`, OpenAI `sk-proj-`, OpenRouter `sk-or-`), `pk-lf-…` / `sk-lf-…` (Langfuse), `AKIA…`, `gh?_…`, `AIza…`, `Bearer …`, `BEGIN … PRIVATE KEY` |
| Database key | any 64-character hex string (the SQLCipher key's shape) |
| The author | his given name and surname, any case |
| `.env` contents | each non-empty value of the local, ignored `.env`, compared as text without being printed |
| CV and corpus files | `.docx`, `.pdf`, `.eml`, `eval/`, `corpus`, `.db`, `.sqlite`, `.env` in every path ever committed |
| Real employers | the captured careers fixtures read for company names, hosts, people, e-mails and phones |

`detect-secrets` 1.5.0 then scanned the same file set with its default plugins (below).

## Results

| Area | Result |
| --- | --- |
| Secrets | **None real.** Every key-shaped string, in the tree and in the history, is a test sentinel whose name says so (`…-sentinel…`, `…-test…`, `…-egress`, `…-boot`). Every 64-character hex string is a `uv.lock` package hash or a page nonce in a captured fixture. No `.env` was ever committed; the local `.env` holds three non-secret settings whose values are the documented defaults. |
| E-mail addresses | Fictitious only: `example.com`, `example.org`, `.test` and `.example` domains, LinkedIn's public sender addresses, and placeholders in config tests. The author's address appears in no file and in no diff. |
| Phone numbers | Fictitious only: the persona's `+49 30 0000000`, zeros in the digest fixtures, `+33 6 00 00 00 00`, and `+33 6 12 34 56 78` in `tests/unit/domain/test_ats.py` (replaced, see fixes). |
| CV content | The only CV documents are the synthetic persona's (`tests/fixtures/cv/alex_example.*`, "Alex Example", Berlin, `alex@example.com`). `test_repository_hygiene.py` already fails on any other tracked `.pdf` or `.docx`. No path in the history ever held a CV. |
| Profile data | `criteria.example.toml` holds generic preferences (Paris region, hybrid or remote, English and French), the documented example of the scoring criteria: no name, contact or identifier. |
| Evaluation corpus | Not in the repository. `eval/` holds only `README.md`; `.gitignore` excludes `eval/corpus/` and every `eval/*.json` but the two committed result files. The Langfuse trace fixture holds ids, hashes and token counts, no text. |
| Digest fixtures | Anonymised in story 2.3: recipient `camille.martin@example.test`, tokens `REDACTED`, fictitious companies; `test_mailbox_fixtures.py` keeps it so. |
| Captured careers fixtures | **Finding.** Real postings tied to real company names, hosts, board slugs and requisition ids (Workday office addresses included). No e-mail address or phone number was found in them. Fixed in the tree, see below. |
| Example registry | `config/employers.example.toml` names real target employers by design: it is Bruno's documented example registry (story 8.1). These are employer names, not personal data: kept. The hand-written careers fixtures and unit tests (`tests/fixtures/careers/*.xml`, `postings/`, `tests/unit/adapters/careers/test_*.py`) use the same employer names with invented, few-line content: kept for the same reason. |
| The author's name | Present in prose by design (the PRD, the architecture spine, docstrings: "Bruno" is the one user) and in the commit metadata. **Finding:** it was also used as CV data in tests, with a fuller form of the name. Fixed, see below. |
| Ignore rules | **Finding.** `samples/` (Bruno's real job-alert e-mails) was excluded only by the local `.git/info/exclude`, which a clone or a new machine does not carry. A user `criteria.toml` would not have been ignored. Fixed, see below. `.env.example` ships every key with no value. |

## Fixes

1. **Captured careers fixtures anonymised** (`tests/fixtures/careers/captured/`): fictitious
   employers on `.example` hosts, renamed files, neutral titles and locations, renumbered ids,
   fictitious posting bodies with the same markup, pages reduced to their skeleton. What was
   changed and the procedure for a new capture are in
   `tests/fixtures/careers/captured/ANONYMISED.md`, which names only the fictitious employers.
   The key back to the real ones stays local, in the git-ignored
   `tests/fixtures/careers/captured/MAPPING.local.md` (the capture script's docstring says so).
   Every reader contract test still passes on them. `test_captured_anonymised.py` fails if any
   original company name, short or long form, reappears in a fixture's name or content (read
   raw, HTML-unescaped, percent-decoded, as JSON strings, Unicode-normalised), if a fixture holds
   an e-mail address or a phone number, or if a manifest URL is on a host other than `.example`
   or a public ATS API. The names are listed there as SHA-256 digests, which only keeps the test
   from spelling them out: short public words are trivially reversed.
2. **The author's name out of every test:** test data uses the fictitious "Alex Example" or
   neutral values (CV headers and names, Windows, macOS and network host paths under a user
   folder named `alex`, the secret-prompt sentinels, URLs with credentials), and
   test prose and test names say "the user". The name-splitting examples in
   `propulse/domain/ats.py` follow. The French phone number in `test_ats.py` is now in ARCEP's
   range reserved for fiction (`06 39 98 xx xx`). `tests/unit/test_no_author_in_tests.py` fails on
   either name, in any case, in any file under `tests/` or `frontend/tests/`; the one exception
   is the quoted audit actor value, a domain constant (`Actor` in the observability envelope,
   `DecisionActor` in `domain/posting_match.py`) that tests assert. The name stays in product
   prose (the PRD, the architecture spine, docstrings in `propulse/`) and in that constant.
3. **`.gitignore`:** `/samples/`, `/criteria.toml` and the local capture key
   (`/tests/fixtures/careers/captured/*.local.md`) added, anchored to the root.
   `test_repository_hygiene.py` checks with `git check-ignore` that each is ignored and that none
   is tracked. The local exclude still covers the tooling folders, which hold no personal data
   that is not already in the PRD.
4. **Secret scan in CI:** `detect-secrets` 1.5.0 (exact pin, dev group), a reviewed
   `.secrets.baseline` (every entry justified in [secrets-baseline.md](secrets-baseline.md)), and a
   `secret-scan` step in `.github/workflows/ci.yml` before the tests:
   `git ls-files -z | xargs -0 uv run --locked detect-secrets-hook --baseline .secrets.baseline`.
   CI scans only what was pushed; the opt-in `.pre-commit-config.yaml` runs the same hook before
   a commit exists.
5. **Guards:** `tests/unit/test_secret_scan.py` proves the scan fails on a planted key (an
   Anthropic, an OpenAI and a Langfuse key and a database key in Python, an unquoted `.env` line,
   TOML and YAML, built at run time in a temporary file, with a copy of the baseline so the
   tracked one is never rewritten), naming the file and line and never the value, and the
   expected secret type; passes on a clean file; that every baseline entry is justified in
   `secrets-baseline.md`, with the right counts, and still exists; that CI scans before the
   tests; and that `.env.example` ships every key without a value.

## Recorded run: a planted key fails the scan

On 2026-10-04 a temporary file outside the repository held one line, an assignment of a
high-entropy `sk-ant-api03-…` string. The hook answered exit status 1:

```
ERROR: Potential secrets about to be committed to git repo!

Secret Type: Base64 High Entropy String
Location:    planted.py:2
```

The full tree, scanned the way CI scans it, passed with the reviewed baseline (exit status 0).

## Actions for Bruno

None of these is a secret or a third party's personal data, so no history was rewritten. Each is
a decision to take before the repository goes public.

1. **Commit metadata.** All 51 commits carry the author's personal e-mail address as author and
   committer. That is how the work is attributed, so it may stay. If it should not be public,
   switching to a GitHub `noreply` address needs a history rewrite (`git filter-repo
   --mailmap`), to be done before the first push.
2. **The original captures in history.** Commit `25922e6` (story 8.5) holds the captured
   fixtures as read: real, public job postings of the four target employers and three public
   ATS boards, tied to their real names, with no e-mail address or phone number found in them.
   They are public data, not personal data, so they were left. Removing them from history
   (`git filter-repo --path tests/fixtures/careers/captured --invert-paths`, then re-adding the
   anonymised files) is optional, and best done before the first push if wanted.
3. **The test data's former names.** Earlier commits hold the author's full name as CV test data
   (`test_ats.py`, the frontend tests). It is his own name, already in the PRD; the same
   `filter-repo` pass could replace it if wanted.
4. **Rotation.** Not needed: no real key was found, in the tree or in the history.
