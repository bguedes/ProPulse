# The Ensemble

The one agentic component of ProPulse ([ADR-0001](../../docs/adr/0001-agents-live-in-exactly-one-place.md), AD-12).
LangGraph and `langchain-core` are imported here and nowhere else; an import-linter contract fails the build otherwise.

## What runs today (stories 4.1 to 4.3)

```mermaid
graph LR
  START --> ats --> ats_gate --> judge
  START --> recruiter --> recruiter_gate --> judge
  START --> balanced --> balanced_gate --> judge
  judge --> END
```

Each `adapter → adapter_gate` pair is its own chain subgraph (`<adapter>_chain`), so a chain gates its candidate as soon as its adapter is done, and a dropped node stays in its chain.

- Three adapter nodes run concurrently: `ats` (role `ENSEMBLE_ATS`), `recruiter` (`ENSEMBLE_RECRUITER`) and `balanced` (`ENSEMBLE_BALANCED`).
- Each composes its messages with a `langchain-core` `ChatPromptTemplate` from `prompts/<adapter>.md`, and makes one call through the injected LLM gateway. No LangChain chat model exists.
- Each node's timeout is its role's call budget in `config/models.toml` plus a 30-second margin, so the gateway's own deadline ends a slow call first. A node that times out or raises is dropped and never run again (its gateway call retries as its `models.toml` row allows), and the others' candidates are kept.
- Every candidate is gated before the Judge sees it (story 4.2): its gate node runs the AD-11 gates through the same port, one `CLAIM_EXTRACTOR` call then the pure comparator, tone, language and keyword checks. A fabrication or a dropped required claim, the wrong language or a tone violation discards the candidate entirely, audited as `ensemble.candidate_discarded` with the gates and rule codes, never its text. A missing keyword only flags a survivor. A gate node's timeout is the `CLAIM_EXTRACTOR` call budget plus the same margin; a gate that times out or raises discards its candidate. A dropped adapter has no gate.
- Once every chain has ended, the `judge` node (story 4.3) makes one `JUDGE` call through the gateway on the survivors only, its messages composed from `prompts/judge.md`. It scores each survivor on keyword recall, narrative coherence and tone alignment (integers 0 to 100), writes a one-line verdict per survivor, and picks the winner among them; it never writes a CV. The survivors are shown to it in a rotation derived from its run key, recorded with the run, so no adapter is always first; a winner another survivor beats on all three criteria is flagged `judge.dominated_pick`, never overruled. The prompt states every schema limit, filled from the constants the answer is validated against. Section-header regularity is computed, not judged, and factual preservation is shown as `enforced`: the claim gate enforced it, so the Judge never scores it. Its timeout is the `JUDGE` call budget plus the same margin; changing its model is a `config/models.toml` edit.
- The run is `ok` with two survivors or more, `degraded` with one (the Judge still scores it, and it wins) and `no_survivor` with none (no Judge call), with the reason named (`recruiter discarded by tone; ats dropped: timeout`). A Judge that times out, raises, hits the cost cap, answers outside its schema or picks an adapter that is not a survivor leaves the run `judge_unavailable`: the survivors are kept, and there is no winner.
- Every run is stored once, append-only (`ensemble_runs`, `ensemble_candidates`), in the encrypted database: its status and reason, the winner and the rationale, and per adapter its outcome, the survivor's CV, its four scores, its factual preservation and the verdict. `GET /api/offers/{ref}/ensemble/latest` reads the latest run back as written; nothing is recomputed for display. Once the run is stored, the audit carries `judge.scored` (the stored run's id, the winner and the scores read from the stored rows, never a verdict) and `ensemble.completed` with the winner and the run's id; a run that could not be stored is audited `ensemble.failed` only. `offer ensemble N --latest` prints the latest stored run without running anything.
- The winner does not reach the package or the Brief yet: story 4.3b.

Try it: `uv run python -m companion offer ensemble N` on a hydrated, scored Offer.

## In generation (story 4.3b)

With `PROPULSE_ENSEMBLE=1` (off by default), every generation runs the baseline adaptation, then the Ensemble, inside the same `adapt` job stage (`propulse/pipeline/ensemble_adoption.py`). The Judge's winner is stored as the Offer's adapted CV under the baseline's cache key, so the package, the Brief, the answers and Copy Package read it. A keyword-flagged winner may replace a clean baseline: the Judge scored keyword recall and picked it anyway. Without a winner the current adaptation stays, and the Application Brief names why. An Offer adapted before the switch was turned on keeps its baseline until a forced run (`offer adapt N --force`); turning the switch off again brings the baseline rules back.

## Re-running it (story 4.6)

The deliberation overlay's `Re-run Ensemble`, or `offer ensemble N --force`, re-runs the Ensemble alone on the same inputs: `POST /api/offers/{ref}/ensemble` with `{"force": true}`, a fresh run stored append-only, under the same one-run-per-Offer guard. The hydration, the field list and the baseline adaptation are never recomputed.

- The estimate, `GET /api/offers/{ref}/ensemble/estimate`, covers the seven calls a run makes (`Ensemble.planned_calls`). Each is sized with the gateway's own byte estimator and priced at the most expensive hosted row of its role's fallback chain, times every attempt that row allows. A chain wholly on local models costs 0. No model is called.
- The control's accessible name says "estimated free (local models)" only when every chain is local, otherwise "up to €X of €Y left this month", or "up to €X, over the €Y left this month" when the projection would breach the cap.
- A re-run whose hosted projection would breach the cap is refused `cost_cap_exceeded` before anything runs, and the overlay opens the cost-cap modal over the run still shown. A projection of 0 is never refused. A projection that cannot be made (no pricing, an unreadable ledger) refuses the re-run when its plan reaches a hosted model; a plan wholly on local models runs unchecked.
- Each request is audited `ensemble.rerun_requested` (the Offer's number, the projected cost, actor `bruno`; status `requested`, `cost_cap`, `unestimated` or `unestimable`).
- With `PROPULSE_ENSEMBLE=1`, the new winner is adopted through the 4.3b path; a failure there is audited `ensemble.fallback` and the stored run is still answered. An override stays recorded against its own run and does not carry over.

## Reading the graph in a trace viewer

> Screenshot to come: `docs/img/ensemble-trace.png`, the demo trace below as Langfuse shows it (to be added by Bruno).

A reproducible demo traces one Ensemble run to your own Langfuse. It runs the real graph, prompts and LLM gateway on an anonymised Offer and the synthetic persona's CV ("Alex Example"); only the model is scripted, so no model is called and nothing of yours is read. The `ats` adapter is scripted to hang past its node timeout, so a dropped node shows up.

1. Run Langfuse on this machine (its web on `http://localhost:3000`), and create a project's API keys there.
2. Store them in the OS keychain: `uv run python -m companion key set langfuse`.
3. Point the demo at the collector, if it is not Langfuse's default `http://localhost:3000/api/public/otel`: set `PROPULSE_TRACES_URL`. Only a collector on this machine is accepted, and the demo, which runs on the host, reads `host.docker.internal` as `localhost`.
4. Run `uv run python scripts/demo_ensemble_trace.py`. It prints each adapter's outcome and the trace id.
5. Check what Langfuse received: `uv run python scripts/demo_ensemble_trace.py --check <trace id>`. It reads the trace's observations from Langfuse's public API (`/api/public/v2/observations`, the real-time read path of Langfuse v4) and prints a pass/fail table.

What to look for in Langfuse, under Traces:

- One trace named `ensemble`: the graph run.
- Under it, three chain runs started together, `ats_chain`, `recruiter_chain` and `balanced_chain`, each holding its subgraph's run (`<adapter>_graph`; LangGraph traces a subgraph node and its run apart). Their bars overlap on the timeline: the chains run at once.
- In each chain, the adapter node (`ats`, `recruiter`, `balanced`), holding one generation named after its role (`ENSEMBLE_ATS`, `ENSEMBLE_RECRUITER`, `ENSEMBLE_BALANCED`): the gateway call, with its provider, model, latency, tokens, cost and hashes. Beside it, its gate node (`recruiter_gate`, `balanced_gate`), holding one `CLAIM_EXTRACTOR` generation.
- `ats` in error, with the status message `NodeDropped('timeout')`, and beside it `__error_handler__ats`, the run that recorded the drop; no `ats_gate` runs. Its generation ends later: the gateway call ran on to its own end after the node was dropped.
- The `ensemble` run is not in error: the drop stayed in its chain. The two other candidates pass their gates and are kept.
- Once the chains end, the `judge` run, directly under `ensemble`, holding one `JUDGE` generation: the Judge scoring the two survivors and picking `recruiter`.

The spans carry metadata and hashes only, never CV or Offer text; the check asserts it. `PROPULSE_TRACES_CONTENT=1` (or `--content`) adds the prompts and the outputs to the spans, which is safe here only because the demo's data is anonymised; pass `--content` to the check as well, which then skips the text check.
