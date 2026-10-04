# Ensemble evaluation

ADR-0001 says the Ensemble earns its place only if it beats a single well-engineered prompt.
This folder holds the measurement (story 4.7). It compares the two arms on the same real Offers
and the same Judge, then gates CI on the result.

| File | What it is | Committed |
|---|---|---|
| `baseline.json` | The accepted reference run | yes, once Bruno accepts one |
| `latest.json` | The most recent run | yes, after each run |
| `README.md` | This procedure | yes |
| the corpus | The real Offers | **never**: it lives in the host data directory |

The two JSON files hold aggregates, latencies, hashes and model names only. They never hold an
Offer's text, the CV or a verdict. The schema (`propulse/domain/evaluation.py`, `EvalResults`)
refuses free text in every field.

## 1. Build the corpus

The corpus lives in `<host data dir>/eval/corpus/`. On Windows that is
`%LOCALAPPDATA%\ProPulse\eval\corpus\`, or `$PROPULSE_HOST_DATA_DIR/eval/corpus/` when set. It
needs **at least 10 offers**. With fewer, the harness refuses ("at least 10 offers") and exits 2.

Use one JSON file per Offer. Any name ending in `.json` works, and files are read in name order:

```json
{
  "title": "Solution Architect, GenAI",
  "company": "Example Corp",
  "description": "The full posting text, pasted as is.",
  "target_language": "en",
  "keywords": ["RAG", "Python"]
}
```

- `target_language` is `en` or `fr`: the language the application is written in.
- `keywords` is optional. These are the posting's keywords your CV holds, which the adapted CV
  should surface first. The app takes them from the Scorer's `matched` list. Leave the field out
  if you do not want to choose them.
- Pick real Offers you would apply to, in both languages and across sectors. An Offer that asks
  for German is a non-match. Leave it out.
- Each Offer is known in the results only by the hash of its file's content. If you edit a file,
  it becomes a different Offer. Two files with the same content are refused, and so is an entry
  that cannot be read (a folder named `*.json`, a permission refused). Both exit 2.
- The results record a fingerprint of the corpus (the hash of the sorted offer ids). The gate
  refuses to compare two runs made on different corpora.

Never copy the corpus into the repository. `.gitignore` excludes `eval/corpus/` and any other
JSON under `eval/` as a safety net, but the corpus belongs in the data directory.

### Export from your store

Your scored Offers are already in the store, so you can export them instead of pasting them.
First stop ProPulse (Ctrl+C on the companion), so the store is read in a consistent state. The
script opens the store read-only, with the same key as the harness, and calls no model:

```bash
uv run python scripts/export_eval_corpus.py            # or --list: every Offer, and why some are left out
uv run python scripts/export_eval_corpus.py --top 12   # or: --pick <id> [<id> ...]
```

- **Ids.** The list shows each Offer's short id (8 characters). `--pick` also takes the full
  Offer id, the long id (12 characters, the file name used when two short ids collide), a unique
  prefix of the long id, or a prefix of the full id of at least 9 characters. An exact id wins
  over a prefix. `--pick` refuses an Offer that is not eligible, and writes nothing then.
- **Eligible.** The Offer is scored and not rejected. Every language its Score requires,
  including the language it is written in, is one of your working languages and is English or
  French. Its description has at least 400 characters.
- **Left out of `--top` only.** A `stale` Offer was scored against older criteria or an older CV.
  An `unscored-text` Offer has text the Score did not read. `--pick` still takes both, and writes
  them without `keywords`.
- **`--top N`** skips the Offers the corpus already holds (same id or same content) and goes on
  down the ranking. When fewer than N can be added, it says "only K eligible".
- **Description.** The description is the posting you confirmed on the employer's site, or else
  the Offer's own text. A posting found but not yet confirmed is used only with
  `--include-proposals`. It is labelled `proposal` and is never taken by `--top`.
- **Where.** Each file is `<short id>.json` in the corpus directory above, or in `--out`. The
  script refuses any directory inside a git working tree. It never overwrites an existing file.
- **Privacy.** The files are plaintext copies of your personal data, outside the encrypted
  store. Keep them in the data directory. Never put them in a synced folder (OneDrive, Dropbox,
  iCloud). The console shows ids, scores, titles and companies only, never a description.

Next step: check that the last line says the corpus holds at least 10 offers, then run the
harness (section 2).

## 2. Run the harness

Run it on the machine whose latency you want to record, with LM Studio (or the providers in
`models.toml`) up and a CV imported:

```bash
uv run python scripts/eval_ensemble.py
uv run python scripts/eval_ensemble.py --corpus D:/somewhere/corpus --out eval/latest.json
```

For each Offer the harness runs both arms through the real composition: the gateway, the rows
of `models.toml`, the adaptation stage and the Ensemble.

1. **Baseline.** The single prompt (`AdaptStage`), gated and retried with feedback, as
   generation runs it.
2. **Ensemble.** The three adapters, their gates and the Judge's pick. With no winner, the
   arm is the baseline's output, because that is what generation would ship. This counts as
   a fallback.
3. **Scoring.** The same single-candidate `JUDGE` call scores each arm's output, shown under
   the same label. Section-header regularity is computed. The aggregate is the mean of keyword
   recall, section-header regularity, narrative coherence and tone alignment, on 0 to 100.
   Factual preservation stays a gate: an output that failed the claim (or language) gate scores
   0. An arm that failed for an infrastructure reason (a model down, an unexpected exception) is
   **unscored**, never 0. An Offer the Judge could not score on both arms is left out of the
   comparison, but its latency still counts. The results report the unscored count per arm,
   the baseline errors, and the Ensemble errors, counted apart from its fallbacks.

The run stops, and nothing is written, when the cost cap refuses a call, or when fewer than
10 Offers are scored on both arms. A results file always rests on at least 10 compared Offers.

Latency is measured per arm. The Ensemble arm is generation with the Ensemble on: the
baseline, then the Ensemble run. This is the time Bruno waits.

The harness opens the store **read-only**. It reads only the CV and the claims marked
required. Spend is checked against the month's ledger, so the cost cap holds, but it is kept
in memory and never written. The database key comes from `PROPULSE_DB_KEY` or the keychain,
as the companion reads it. A hosted endpoint's key comes from its `PROPULSE_LLM_KEY_<ENDPOINT>`
variable.

The results file records:

- the platform (`windows`, `macos` or `linux`);
- each role's model;
- the CV version both arms adapted;
- the corpus fingerprint;
- how many calls were tagged `slow_path` and how many were answered by a fallback row;
- the hashes of the Ensemble prompt files, the baseline prompt (`pipeline/prompts/adapt.md`),
  the claim extractor's prompt (`extract_claims.md`), the file holding the user and Judge
  templates (`propulse/ensemble/prompt_files.py`, hashed whole), the `models.toml` rows and the
  criteria weighting.

Model names and hashes are checked against the results file's format before any model is
called.

### A known bias: the scorer is the Judge

The Judge that scores the Ensemble's winner is the same model that picked that winner among
three candidates. The Ensemble's score is therefore the best of three, judged by the scorer's
own taste. The baseline gets no such selection. A positive result is an **upper bound** on the
Ensemble's real advantage, not a measurement of it. Every results file records
`"scorer_is_judge": true` so this is never forgotten. A negative result, on the other hand, is
strong evidence: the Ensemble lost even with the scorer on its side.

## 3. Accept a baseline

The baseline is the reference that later runs must not fall below. CI never writes it.
Accepting one is a deliberate act:

1. Run the harness and read the summary it prints, and `eval/latest.json`.
2. If the run is the reference you want, copy `eval/latest.json` to `eval/baseline.json`.
3. Commit both files with a message that says why this run is the new reference (a first run,
   a model change, a prompt change).

Accept a new baseline after a deliberate change that lowers the aggregate for a good reason, or
after a harness version bump. Never accept one only to make the gate pass.

## 4. Read the gate

CI runs `uv run python scripts/eval_gate.py eval/baseline.json eval/latest.json` and never calls
a model. Each failure is one line naming its rule:

| Rule | Fails when | What to do |
|---|---|---|
| `aggregate_floor` | The Ensemble aggregate in `latest` is below 90 % of the one in `baseline` | Find the prompt or model change that degraded it, or accept a new baseline deliberately (step 3) |
| `latency_median` | The Ensemble median is over the platform target: 90 s on macOS (M3), 120 s on Windows | Use a faster model or lower budgets, then re-run |
| `latency_p95` | The Ensemble P95 is over twice its median | Look for the slow calls: `slow_path_count`, and `audit` for `slow_path` |
| `stale` | A tracked file (step 2) changed after `latest` was recorded | Re-run the evaluation and commit the new `latest.json` |
| `harness` | `latest` was written by another harness version than the current one, or the two files by different versions | Re-run, then accept a new baseline (step 3) |
| `corpus_changed` | The two files scored different corpora | Re-run on the baseline's corpus, or accept a new baseline |
| `missing` / `unreadable` | `latest.json` is absent while a baseline exists, a file is not a valid results file (fewer than 10 Offers scored included), or a tracked file cannot be hashed | Re-run, or restore the file |

Three things to know when reading the numbers:

- **Linux has no latency target.** The PRD sets targets for macOS (M3) and Windows only, so a
  run recorded on Linux always fails `latency_median` with "no latency target". Record the
  evaluation on macOS or Windows.
- **P95 is nearest-rank.** With fewer than 20 Offers, the 95th percentile by nearest rank is
  the slowest Offer, so `latency_p95` compares the maximum with twice the median.
- **The 90 % rule is relative to the baseline.** The gate fails when latest < 0.9 × baseline.
  A baseline 10 % higher than latest leaves latest at 1 / 1.1 = 90.9 % of it, which passes. A
  latest 10 % lower than the baseline sits exactly at the floor, which also passes. It takes a
  drop of more than 10 % of the baseline to fail.

When the latest run's Ensemble does not beat its own baseline arm, the gate prints a
**WARNING** (keep `PROPULSE_ENSEMBLE` off and amend ADR-0001, step 5). The warning never fails
CI: a negative result is a result.

With neither file present, the gate passes with "no evaluation recorded yet", so CI stays green
until the first run. With only `latest.json`, only the latency and freshness rules apply.

Any model call over 60 s is tagged `slow_path: true` in its `gateway.completed` or
`gateway.failed` audit entry, in the app and in the harness. The results file counts them.

## 5. The honesty rule

A negative result is a result. If the Ensemble does not beat the baseline (its aggregate is not
above the baseline arm's in the same run, or it only wins by breaking the latency target), write
it up as such:

1. Keep `PROPULSE_ENSEMBLE` off. Generation stays on the single prompt, which is already the
   default.
2. Commit the run anyway: copy it to `eval/baseline.json` and commit it with `eval/latest.json`,
   so the negative result is on record.
3. Amend `docs/adr/0001-agents-live-in-exactly-one-place.md`:
   - Set **Status** to `Accepted, amended <date>: the Ensemble did not beat the single prompt`.
   - Add a section **Amendment <date>: the evaluation result**. State the corpus size, both
     arms' aggregates and criterion means, the Ensemble win rate, both latencies and the
     platform, all copied from `eval/latest.json`, and the commit of that file.
   - In that section, say what ships: the single prompt, as the Kill Switch in *Alternatives
     considered* foresaw. Say what stays: the Ensemble code, kept behind `PROPULSE_ENSEMBLE` as
     a documented experiment, or removed in a named follow-up story.
   - Rewrite the **A live risk** consequence in the past tense: the risk materialised, and this
     is what was done.
   - Do not soften the numbers, and do not drop Offers or criteria after seeing the result.
4. Report the same result in the Ensemble's `README.md` and in the portfolio README (Epic 7).

If the result is positive, record it the same way: the numbers, the commit of
`eval/latest.json` and the platform, in a short ADR-0001 amendment. Only then turn
`PROPULSE_ENSEMBLE` on.
