# The secret scan's baseline, entry by entry (story 7.4)

CI runs `detect-secrets` 1.5.0 (pinned exactly in the `dev` group) over every tracked file, before
the tests:

```bash
git ls-files -z | xargs -0 uv run --locked detect-secrets-hook --baseline .secrets.baseline
```

A string that looks like a secret and is not in `.secrets.baseline` fails the build, with the file
and the line, never the value. The baseline was generated on 2026-10-04, with the default plugins
and filters, over the tracked files and the untracked files about to be committed. It holds 93
entries in 34 files, all under `tests/`. Each one was read and is justified below. None is a real
credential. `tests/unit/test_secret_scan.py` checks that no entry is flagged as one, that every
file in the baseline is named here and still exists, and that the two counts above are right.

## Catching a secret before it enters history

CI scans the tree that was pushed: a secret it reports is already in a commit. To stop it before
the commit exists, enable the opt-in hook in `.pre-commit-config.yaml` once:

```bash
uvx pre-commit install
```

It runs the same locked `detect-secrets-hook` with the same baseline on the files being committed.

## The entries

| Kind | Files (lines) | What it is |
| --- | --- | --- |
| Hex High Entropy String | `tests/fixtures/langfuse/ensemble_trace.json` (28) | Trace and observation ids, and the 16-hex output hashes ADR-0011 puts on spans, in the synthetic trace of story 4.9. No key, no text. |
| Hex High Entropy String, Base64 High Entropy String | `tests/fixtures/careers/captured/northwind_cxs.json` (20), `tests/fixtures/careers/captured/northwind_detail.json` (3), `tests/fixtures/careers/captured/fabrikam_posting.html` (1) | Workday facet and object ids, renumbered requisition paths (`/job/<City>/<Title>_R9…`), and a Phenom page's CSP nonce, in the anonymised careers captures. |
| Base64 High Entropy String | `tests/fixtures/careers/workday_search_page.json` (1) | A hand-written Workday posting path. |
| Hex High Entropy String | `tests/integration/store/test_audit_log.py`, `tests/integration/store/test_audit_query.py`, `tests/integration/store/test_cost_ledger.py`, `tests/unit/adapters/careers/test_cache.py`, `tests/unit/observability/test_emitter.py`, `tests/unit/observability/test_envelope.py` (one each) | A fixed descending 16-hex placeholder for an input hash, an output hash or a run key. |
| Hex High Entropy String | `tests/unit/pipeline/test_adapt_seams.py` (6), `tests/unit/pipeline/test_adapt_stage.py` (1) | Pinned prompt, config and cache-key versions, and run keys: 16-hex hashes the tests freeze on purpose. |
| Hex High Entropy String | `tests/unit/test_main_audit_cli.py`, `tests/unit/test_main_cost.py`, `tests/unit/test_main_gate.py`, `tests/unit/test_main_serve.py` (one each) | A throwaway 64-hex database key, built by repeating a fixed 16-hex string four times, for the "wrong key" paths. |
| Secret Keyword | `tests/unit/adapters/tracing/conftest.py` (1), `tests/unit/companion/test_langfuse_keys.py` (2) | Langfuse key sentinels (`sk-lf-sentinel-…`), and a fake keychain value, to prove the keys never reach a log, a span or a file. |
| Secret Keyword | `tests/unit/adapters/tracing/test_tracing_session.py` (3) | `LANGSMITH_API_KEY` set to `lsv2-should-go`, `lsv2-hosted-key` or `kept`, to prove the tracing session clears and restores the environment. |
| Secret Keyword | `tests/unit/companion/test_watch.py` (2), `tests/unit/test_main_watcher.py` (1) | Fake IMAP app passwords (`abcd efgh ijkl mnop`, `shell`, `anotherpassword0`) for the mailbox tests. |
| Secret Keyword | `tests/unit/test_main_gate.py` (1) | `PROPULSE_DB_KEY` set to `not-a-key`, the malformed-key remedy test. |
| Secret Keyword | `tests/unit/adapters/render/test_extract.py` (1) | The owner password of a PDF the test encrypts itself. |
| Secret Keyword | `tests/unit/adapters/llm/support.py`, `tests/unit/api/test_offers_api.py`, `tests/unit/observability/test_envelope.py`, `tests/unit/pipeline/test_generation.py` (one each) | A variable named `SECRET…` holding offer or model text that must never be logged: not a credential. |
| Basic Auth Credentials | `tests/unit/adapters/careers/test_fetcher.py`, `tests/unit/config/test_employers_config.py`, `tests/unit/config/test_providers.py`, `tests/unit/config/test_tracing_settings.py`, `tests/unit/domain/test_ats.py`, `tests/unit/pipeline/test_hydrate_offer.py`, `tests/unit/pipeline/test_manual_offer.py`, `tests/unit/test_main_local_inference.py` (one each) | `user:pw@…` or `user:secret@…` in a URL, to prove such a URL is refused or stripped. |

The SHA-256 digests in `tests/unit/adapters/careers/test_captured_anonymised.py` are not in the
baseline (the scanner does not flag them). They only keep that test from spelling out the original
company names. They protect nothing: short public words are trivially reversed.

## Keeping it current

- **A new false positive** (a test fixture, a hash): mark the line with an inline
  `# pragma: allowlist secret` comment, or regenerate the baseline and add a row here, in the
  same change. Never add a real secret to the baseline: rotate it and remove it.
- **The hook rewrites the baseline and exits 3** (so CI fails once) whenever the baseline no
  longer matches the files exactly, even with no new secret:
  - a baselined line moved (the entry's line number changed);
  - a baselined line was removed, or its file deleted (the entry is dropped);
  - the `detect-secrets` version changed (the baseline is upgraded to the new format).

  Run the scan locally, review the diff of `.secrets.baseline`, update the counts and rows here,
  and commit both.
- **A limit to know:** `detect-secrets` filters strings it reads as function-call arguments, so a
  key pasted straight into a call (`Client("sk-…")`) is not reported, while an assignment
  (`KEY = "sk-…"`, `KEY=…` in `.env`, TOML or YAML) is. Secrets never belong in source files
  anyway: they live in the OS keychain, held by the companion (ADR-0005, AD-14).
