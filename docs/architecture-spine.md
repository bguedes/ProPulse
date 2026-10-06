---
name: 'ProPulse'
type: architecture-spine
purpose: build-substrate
altitude: feature
paradigm: 'ports-and-adapters around a deterministic staged pipeline with exactly one agentic stage'
scope: 'ProPulse MVP — FR-1 through FR-13: local-first personal AI job-search automation on Windows 11 and macOS 14+ (Apple Silicon), deployed by local Docker Compose'
status: final
created: '2026-09-22'
updated: '2026-09-22'
binds:
  - FR-1
  - FR-2
  - FR-3
  - FR-4
  - FR-5
  - FR-6
  - FR-7
  - FR-8
  - FR-9a
  - FR-9b
  - FR-10
  - FR-11
  - FR-12
  - FR-13
sources:
  - docs/prd.md
companions: []
---

# Architecture Spine — ProPulse

## Design Paradigm

**Ports-and-adapters around a deterministic staged pipeline, with exactly one agentic stage.**

Three rings, and the direction of dependency is the whole point:

- **Domain** — entities from the PRD Glossary, scoring rules, the claim comparator, the tone gate, the ATS registry. Pure functions and dataclasses. Imports nothing from the rest of the project and no third-party I/O client.
- **Pipeline and Ensemble** — the stages that turn an Offer into an Application Package. They orchestrate; they never talk to the outside world except through a port. The `ensemble` package is the single agentic stage and the only place LangGraph exists.
- **Adapters and API** — everything that touches reality: the mailbox, Ollama, the Anthropic API, the encrypted store, the filesystem, FastAPI, the React bundle.

Namespace map:

| Ring | Package | Contains |
| --- | --- | --- |
| Domain | `propulse/domain/` | `Offer`, `Application`, `ApplicationPackage`, `CvDocument`, claim set and comparator, tone gate, score rules, ATS registry, `LlmRole`, `Component`, `ApplicationStatus` |
| Ports | `propulse/ports/` | `Protocol` definitions and typed errors only — `MailboxPort`, `LLMGateway`, `StorePort`, `ExportPort`, `KeyProviderPort`, `FormDriverPort` |
| Pipeline | `propulse/pipeline/` | Job runner, the stages, `StageResult`, run-key derivation, prompts |
| Ensemble | `propulse/ensemble/` | The LangGraph subgraph — ATS adapter, Recruiter adapter, Balanced adapter, Judge, prompts, folder README (FR-5, FR-11) |
| Adapters | `propulse/adapters/` | `mailbox`, `llm`, `store`, `export`, `render` |
| API | `propulse/api/` | FastAPI routers, DTOs, the job event stream, static mount of the built frontend |
| Observability | `propulse/observability/` | The single log emitter, audit projection, cost ledger |
| Frontend | `frontend/` | React, Vite, Tailwind; types generated from OpenAPI; owns the Clipboard API call |
| Companion | `companion/` | The single host-side process: key custody (the only code that calls `keyring`), the Playwright form driver, the Compose wrapper, and the token-guarded loopback server |
| Driver client | `adapters/driver/` | The container's client for the companion's loopback protocol — one more adapter behind one more port |

## Invariants & Rules

```mermaid
graph TD
  API["api"] --> PIPE["pipeline"]
  API --> PORTS["ports"]
  PIPE --> ENS["ensemble"]
  PIPE --> PORTS
  ENS --> PORTS
  PIPE --> DOM["domain"]
  ENS --> DOM
  API --> DOM
  ADP["adapters"] --> PORTS
  ADP --> DOM
  OBS["observability"] --> DOM
  API --> OBS
  PIPE --> OBS
  ADP --> OBS
  BOOT["main.py composition root"] --> ADP
  BOOT --> API
```

Only the composition root knows a concrete adapter exists. Every other arrow into the outside world goes through a port.

### AD-1 — Dependency direction is one-way and enforced in CI

- **Binds:** all
- **Prevents:** a third-party SDK call landing in domain or pipeline code, which would make the stage untestable without a network, unswappable, and — fatally for FR-12 — unmeterable.
- **Rule:** `domain` imports no other project package and no I/O library. `pipeline` and `ensemble` may import `domain`, `ports` and `observability` only. Third-party I/O clients (`httpx`, `imaplib`, `sqlcipher3`, `sqlalchemy`, `ollama`, `anthropic`, `keyring`, any `langchain` model client) may be imported only under `adapters`, `api` or `launcher`. Concrete adapters are constructed only in the composition root and injected. An `import-linter` contract encodes this and runs in CI; a violation fails the build.

### AD-2 — Every inference request goes through one LLM Gateway

- **Binds:** FR-2, FR-4, FR-5, FR-6, FR-12
- **Prevents:** two stages calling a model client directly with different retry, timeout and parsing behaviour, and — the reason this is non-negotiable — spend the Cost Meter cannot see. A cap enforced at call sites is not a cap.
- **Rule:** all inference goes through `LLMGateway.complete(role, messages, schema, timeout_s) -> Completion`. The gateway owns provider selection, structured-output enforcement, retries, timeout, token accounting, cost metering and the audit entry. It returns a validated Pydantic instance or raises `LlmUnavailable`, `LlmSchemaViolation` or `CostCapExceeded`. No caller sees raw model text. No caller chooses a provider. **The gateway is the only object in the system holding an inference client**, and it is injected — including into every Ensemble node, which therefore may not instantiate a LangChain chat model of its own (see AD-12).

### AD-3 — Role-to-model routing is configuration, never a literal at a call site

- **Binds:** FR-2, FR-4, FR-5, FR-6, FR-12
- **Prevents:** model names scattered across the codebase, so that changing the Judge's model once the eval lands is one edit rather than a grep — and a new stage silently inventing an eighth model.
- **Amended 2026-09-24 ([ADR-0009](adr/0009-any-role-may-run-on-a-hosted-model-the-user-chooses.md)).** `provider` also takes `openai_compatible`, which requires an `endpoint` key naming an entry of `config/providers.toml` (name, HTTPS base URL, structured mode `strict_schema` | `json_object`, reasoning style `reasoning_effort` | `enable_thinking` | `thinking`, data-policy note). `effort` is honoured on every provider with reasoning control, local rows included (LM Studio takes `reasoning_effort`; `none` turns a reasoning model's thinking off), sent in the endpoint's style; an effort the style cannot express fails at boot. The shipped file routes every role locally.
- **Rule:** `LlmRole` is a closed enum in `domain` — `SCORER`, `CV_ADAPTER`, `CLAIM_EXTRACTOR`, `ENSEMBLE_ATS`, `ENSEMBLE_RECRUITER`, `ENSEMBLE_BALANCED`, `JUDGE`, `ANSWER_DRAFTER`. `config/models.toml` maps each role to provider, model, effort, timeout, sampling parameters (temperature and seed, pinned so FR-2's same-rationale idempotence holds) and fallback. Adding a role means adding an enum member and a config row; a role with no config row fails at boot, not at first call. Per-role **overrides** may be set at runtime from Settings and are stored in the database, per AD-23 — the file supplies defaults, the database supplies the live value, and boot validation applies to the merged result.

### AD-4 — The cost cap is enforced pre-flight, inside the gateway

- **Binds:** FR-12
- **Prevents:** overshooting the cap by one expensive call, and each stage inventing its own idea of what "blocked" means.
- **Amended 2026-09-24 ([ADR-0009](adr/0009-any-role-may-run-on-a-hosted-model-the-user-chooses.md)).** The rule covers every hosted provider, not only Anthropic. Where a provider has no token-counting API, the projection is a deliberate overestimate: the request's UTF-8 byte length divided by 3, plus the 5 % headroom, plus the row's full `max_output_tokens`. Every hosted model named in `models.toml` needs a `pricing.toml` row, or boot fails.
- **Rule:** before issuing a cloud call the gateway counts input tokens, projects `cost_micro_eur` from the pinned price table in `config/pricing.toml` — which pins both per-model USD rates **and** `eur_per_usd`, because Anthropic bills in dollars and the cap is denominated in euros — and refuses if month-to-date plus the projection exceeds the live cap. Local-provider calls are always zero cost and are never blocked. A refusal raises `CostCapExceeded`, which the job runner converts to a `degraded` stage result — never an unhandled crash, never a silent skip. Actual cost is recorded from response usage after the call; the projection is only the gate. A **cache hit under AD-8 records zero cost** and references the run key of the original call, so replays never inflate the meter. The live cap is the Settings value per AD-23; `config/pricing.toml` supplies its default of EUR 10 per month.

### AD-5 — The egress allowlist is closed, and nothing hidden ever reaches a recruiter

- **Binds:** all
- **Prevents:** the rejected in-app "Send?" model re-entering by accident, a later contributor adding auto-apply as a two-line change, and a component quietly opening a connection to a recruiter's system outside the one place permitted to.
- **Amended 2026-09-22.** The first version of this rule forbade *any* connection to a recruiter system. Submission model A2 was then promoted into MVP by the user, which supersedes that position: the surviving invariant is not "no connection" but **no hidden connection, and never a Submit**.
- **Amended 2026-09-24 ([ADR-0009](adr/0009-any-role-may-run-on-a-hosted-model-the-user-chooses.md)).** The cloud-inference row becomes hosted inference: `api.anthropic.com` plus each `base_url` declared in `config/providers.toml`, HTTPS and POST only, owned by `adapters/llm`. The contract test asserts that the runtime set of hosted hosts equals the declared set. Declaring a hosted endpoint is configuration; every other destination class still needs an ADR.
- **Amended 2026-09-30 ([ADR-0010](adr/0010-employer-postings-are-read-where-employers-publish-them.md)).** A fifth destination class: the employer careers hosts derived from `config/employers.toml`, plus three public ATS API hosts, GET only, owned by `adapters/careers`. The contract test asserts that the runtime set equals the declared set. Posting reads move there from the form driver, which keeps `read_form` and `fill_form`.
- **Amended 2026-10-03 ([ADR-0011](adr/0011-traces-stay-on-the-users-machine.md)).** A sixth destination class: the trace collector, exactly the URL in `PROPULSE_TRACES_URL` (absent means none), OTLP over HTTP POST, owned by `adapters/tracing`. Its default and only intended value is Bruno's self-hosted Langfuse at `http://host.docker.internal:3000/api/public/otel`, which is loopback to the host. The contract test asserts that the runtime set equals the declared one.
- **Amended 2026-10-04 (story 6.1, [ADR-0008](adr/0008-visible-browser-pre-fill-and-the-submit-boundary.md)).** The form-driver row includes the container-to-companion link: the app reaches the host companion's driver over loopback HTTP at `PROPULSE_COMPANION_URL` (`host.docker.internal:<ephemeral port>`), POST to the closed operations `read_form` and `fill_form`, with the per-start bearer token, owned by `adapters/driver` (ADR-0008, AD-29). It is loopback to a component those records already declare, not a new destination class.
- **Amended 2026-10-06 (story 9.6).** The same client also GETs `status`, under a 2-second timeout, whose reply now carries the protocol version and the handed-over fills (`fill_ref` and `state` only), and `fill_form` takes an optional `fill_ref` (AD-29).
- **Amended 2026-10-04 (story 6.1, decision 5, ADR-0008's amendment of that date).** The form-driver row's verbs widen from "navigate, read, type" to "navigate, read, type, and check a plain native radio or checkbox" (exact `type`, no other role, no form override, no enclosing button or link), through one audited helper. "Never submit" is unchanged: no click, key press, event dispatch or page script exists in the driver. Controls with inline handlers are declined, and a fill stops with `page_acted` when the page itself sends a request that is not a GET, navigates or opens a popup; a script attached with `addEventListener` is detected after the fact, not excluded beforehand (ADR-0008's amendment).
- **Amended 2026-10-04 ([ADR-0010](adr/0010-employer-postings-are-read-where-employers-publish-them.md)'s amendment of that date).** The careers row's declared hosts derive from `config/employers.toml` **and** from the entries Bruno accepted in the app (store, append-only, revocable), computed per run. Its purpose gains one use of hosts already on the row: probing a board slug on the three public ATS API hosts, for a digest company not in the registry, to **propose** an entry. No host and no verb is added. No request goes to a host from an unaccepted proposal, and an accepted entry never widens the form driver's allowlist. The contract test asserts the per-run set and the probe paths.
- **Amended 2026-10-05 (story 6.2, [ADR-0008](adr/0008-visible-browser-pre-fill-and-the-submit-boundary.md)).** The form-driver row's hosts are declared in code, in `domain/form_hosts.py`: exactly the form hosts of ADR-0008's five families (Greenhouse, Lever, Ashby, SmartRecruiters, Workday), as exact hosts plus the two Workday tenant patterns, over https on port 443 only. The shared job-board denylist (`domain/job_boards.py`) is asked first, by the driver itself, at the request, at the landing and before every value is set, so LinkedIn and every other board is refused by name (`job_board_refused`); the allowlist governs top-level navigation, and job-board hosts are also aborted at the network layer inside the driver's browser, for the window's whole life (one route, job boards only, never the ATS). The hosts never come from the registry: the policy takes only a scheme, a host and a port. A visible CAPTCHA, a login step or an account-creation step stops the driver with a named status, and the offer stays on the clipboard path. The contract test asserts the runtime host set, the by-name refusal and the registry's independence.
- **Rule:** exactly six destination classes exist, each owned by one component, and no HTTP, socket or browser client may be constructed anywhere else:

  | Destination | Purpose | Owner | Permitted |
  | --- | --- | --- | --- |
  | `OLLAMA_BASE_URL`, `LMSTUDIO_BASE_URL` (host loopback) | local inference: Ollama (`/api/chat`; probed on `/api/tags` and `/v1/models`) and LM Studio (`/v1/chat/completions`; probed on `/v1/models`) | `adapters/llm/ollama_provider.py`, `adapters/llm/lmstudio_provider.py`, `adapters/llm/probe.py` | GET, POST |
  | `api.anthropic.com` and each `base_url` in `config/providers.toml` (HTTPS) | hosted inference, per role, by the user's choice (ADR-0009) | `adapters/llm` | POST |
  | the configured IMAP host | Offer discovery | `adapters/mailbox` | IMAP read-only, no SMTP, no message mutation |
  | hosts on the employer-ATS allowlist | read a form, pre-fill a form | the host companion's form driver (AD-30), reached from the container by `adapters/driver` over loopback (`PROPULSE_COMPANION_URL`, POST, bearer token) | a **visible** browser only: navigate, read, type, and check a plain native radio or checkbox. Never submit. |
  | registry hosts declared in `config/employers.toml` or accepted in the app (per run, revocable), plus `boards-api.greenhouse.io`, `api.lever.co`, `api.ashbyhq.com` | read published postings: sitemaps listed in `robots.txt`, JSON-LD `JobPosting`, public ATS APIs, Workday `/wday/cxs` (undocumented, fragile); probe a board slug on the three API hosts to propose an entry (proposal only, never read until accepted) | `adapters/careers` (ADR-0010, amended 2026-10-04) | **GET only**, no cookies, no credentials, `robots.txt` obeyed, rate-limited, honest user agent, probes capped per run and per host. No browser. |
  | `PROPULSE_TRACES_URL` (host loopback; absent means none), default `http://host.docker.internal:3000/api/public/otel` | export traces of model calls and the Ensemble graph to Bruno's self-hosted Langfuse (ADR-0011, AD-32) | `adapters/tracing` | **OTLP over HTTP POST only**, to that single URL |

  **Explicitly excluded, by name:** LinkedIn and every other job board, for every purpose — the account Bruno job-hunts with is not automated (AD-30). No headless or hidden browser, ever. No HTTP client outside `adapters/careers` (GET, registry hosts) and the form driver (visible browser) may target an employer or ATS host.

  The Application Package leaves ProPulse through exactly three sinks: the filesystem export directory (server-side), the browser's Clipboard API (client-side, per AD-15), and a pre-filled form that **only a human hand can submit** (AD-30). A contract test asserts the table; adding a row or a verb is an ADR-level change.

### AD-6 — Offer ingestion is two-phase: discover, then hydrate by paste

- **Binds:** FR-1, FR-2, FR-3, FR-4, FR-5, FR-6
- **Prevents:** the pipeline generating an Application Package from a truncated email snippet and producing a plausible but hollow CV; two builders disagreeing about whether an Offer carries a full description; and a browsing session burning the monthly cap because selecting a row started a generation.
- **Amended 2026-09-22.** Hydration was paste-only while AD-5 forbade all contact with a recruiter system. With A2 in MVP the driver may read an allowlisted ATS page, so hydration has an automatic path; paste survives as the fallback, not as the only route.
- **Amended 2026-09-30 ([ADR-0010](adr/0010-employer-postings-are-read-where-employers-publish-them.md)).** The automatic path is the careers fetcher, not the driver. The overnight run resolves Offers from registry employers to the employer's own posting and reads it. The result is `fetched`, a candidate awaiting Bruno's confirmation, and it becomes `driven` once he confirms. The existing `driven` value keeps its meaning: read automatically, and eligible for generation.
- **Amended 2026-10-05 (Epic 9, [ADR-0010](adr/0010-employer-postings-are-read-where-employers-publish-them.md)'s amendment of that date).** A match whose evidence is unambiguous is confirmed by the overnight run itself, with actor `system`: a top candidate at or above a configured similarity (default 0.85), both locations known and compatible, a clear margin over the runner-up, and an `ok` read with a description and an apply URL. The Offer becomes `driven` as after Bruno's confirmation; the Brief says the match was confirmed automatically and offers `Ce n'est pas elle`, which supersedes that hydration and falls back to the existing rejection walk. Every other match still waits for Bruno. Selecting an Offer still starts nothing and opens nothing.
- **Rule:** **discover** runs on schedule and without Bruno: the mailbox adapter parses job-alert digests into a `RawOffer` carrying source, native id, title, company, location, posted date, listing URL and snippet. That is enough for FR-2 scoring and for nothing else. **hydrate** is an explicit Bruno action on the Brief and resolves one of three ways, in order: the overnight careers fetcher (FR-1a) finds and reads the employer's posting and Bruno confirms the match; failing that, Bruno pastes the posting text and the apply URL; failing that, the Offer stays thin. `Offer.hydration` is `snippet_only`, `fetched` (read, awaiting confirmation), `driven` (read and confirmed) or `pasted`. FR-4, FR-5 and FR-6 refuse to run while hydration is `snippet_only` or `fetched`, and **selecting an Offer never starts a generation or opens a browser** — both are explicit second actions (AD-21, AD-30), so arrowing through the morning's Offers costs nothing and opens nothing.

### AD-7 — The observed form outranks the registry; the registry is the fallback

- **Binds:** FR-3, FR-6
- **Prevents:** the hydrate step and the field anticipator forming different opinions of what the target form asks — and the failure the user identified directly: a static registry cannot know an employer's **custom** open questions, which are exactly the fields FR-6 exists to draft, so a registry-only field list makes the Brief's best moment impossible.
- **Amended 2026-09-22.** The registry was the sole authority while the site could not be read. It is now the seed and the fallback.
- **Rule:** the field list has two sources and a fixed precedence. **Observed** — when hydration ran `driven`, the form driver reads the live form's accessibility tree and yields the actual controls, their labels, their types and their required flags, custom questions included; this is authoritative, and each field carries `confidence = observed`. **Anticipated** — otherwise, `domain/ats/registry.py` maps host patterns (`*.greenhouse.io`, `*.lever.co`, `*.myworkdayjobs.com`, `*.smartrecruiters.com`, `*.ashbyhq.com`, `jobs.personio.*`, `*.join.com`) to an ATS type, an ordered canonical field list and per-field character budgets, from the apply URL parsed as a string; each field carries `confidence = anticipated`, and an unmatched host yields an unknown ATS and the FR-3 warning. The two never merge silently: a Brief states which source produced its list. An observed list is **persisted against the ATS type and employer**, so a second application on the same form starts from it without opening a browser.

### AD-8 — Every stage is idempotent and addressed by a deterministic run key

- **Binds:** FR-2, FR-3, FR-4, FR-5, FR-6, and the idempotent-re-run NFR
- **Prevents:** a re-run duplicating rows, spending LLM budget twice, or producing a different result from identical inputs — and it makes crash recovery a lookup rather than a heuristic.
- **Rule:** the run key is `blake2s(stage_name | offer_id | input_hash | config_version)` truncated to 16 hex chars. `input_hash` is the canonical JSON serialisation of the stage's declared input model — each stage names its inputs explicitly in a Pydantic model, so nothing implicit drifts into or out of the hash. `config_version` folds in the prompt-file versions and the merged model config for that stage. Invoking a stage whose run key already has an `ok` result returns the persisted artifact without recomputation unless the caller passes an explicit force flag. Editing a prompt changes `config_version` and invalidates cached results automatically — but **human-authored state is never invalidated**, because per AD-23 it lives outside the stage artifact.

### AD-9 — An artifact is persisted before it is returned, and audit writes are autonomous

- **Binds:** FR-7, FR-9a, FR-9b, FR-13, crash recovery
- **Prevents:** the Brief rendering something that does not survive a crash; half-written state after a kill; and the subtler failure the first draft contained — a rolled-back stage transaction erasing its own failure audit entry, so the one record explaining what went wrong disappears with the thing that went wrong.
- **Rule:** each stage commits its stage result and its artifact blob in a single domain transaction before the API serialises anything, and the API never returns an artifact that is not already on disk. **Audit entries are written on a separate, autonomous session that commits independently of the domain transaction** (see AD-13), so a failure is always recorded even when its stage rolls back. Bruno's in-place edits travel the artifact path, debounced at 600 ms, with the flush rules of AD-23. There are no partial writes: a stage either commits a complete result or leaves no trace beyond a `failed` row and its audit entries.

### AD-10 — Stages return a StageResult; they do not raise across the boundary

- **Binds:** FR-7 and the graceful-degradation NFR
- **Prevents:** half the stages raising and half returning nothing, so the Brief cannot render uniformly and every section grows its own error handling.
- **Rule:** every stage returns a `StageResult` carrying status, reason, optional artifact, run key, duration and cost. Adapters and the gateway raise typed exceptions; the job runner is the single place that converts an exception into a `StageResult`. The three statuses have fixed, UI-binding meanings: **`ok`** — the artifact is complete and trustworthy; **`degraded`** — an artifact exists and is usable but was produced by a fallback path, so the UI renders it *plus* an inline banner naming the fallback; **`failed`** — no usable artifact, so the UI renders the banner alone. Neither `degraded` nor `failed` prevents the other sections, the export, or Copy Package from working.

### AD-11 — Claim fidelity is a deterministic gate on every generated CV

- **Binds:** FR-4, FR-5
- **Prevents:** the Ensemble path bypassing the FR-4 fabrication check — the most damaging divergence available here, because a fabricated claim reaches a real recruiter — and the quieter half of FR-4's diff mechanism being forgotten.
- **Rule:** the canonical claim set (AD-27) is the sole source of truth. After any CV generation, an LLM performs **structured extraction only** (the `CLAIM_EXTRACTOR` role, schema-constrained) and `domain/claims/comparator.py` — pure, deterministic, no LLM — diffs the extracted set against the canonical set in **both directions**: a claim present in the output but absent from the canonical set is a **fabrication**; a canonical claim marked `required` and absent from the output is a **drop**. Either verdict fails the gate. Every candidate is gated **before the Judge sees it**, and the Judge's synthesised output is gated again before it is persisted — synthesis is a generation like any other. The baseline path retries up to three times, then returns `failed` with the offending claim quoted. Claim fidelity is a precondition of Judge scoring, never one of the five criteria the Judge may trade away.

### AD-12 — LangGraph lives under the ensemble package and nowhere else

- **Binds:** FR-5, FR-11, and the per-Offer latency NFR
- **Prevents:** agents-everywhere creep — the explicit PRD non-goal — the outer pipeline acquiring hidden non-determinism that would break AD-8, and the idiomatic LangChain chat-model node reaching the network unmetered, uncapped and unaudited on the single most expensive path in the system.
- **Rule:** `langgraph` and `langchain_core` may be imported only under `propulse/ensemble`, and the import-linter contract of AD-1 enforces it (amended 2026-10-03: `langchain-core` interfaces such as prompts, runnables, output parsers and tools are allowed inside the Ensemble to compose its nodes; every other `langchain_*` package stays banned everywhere). **No LangChain model client — `ChatOllama`, `ChatAnthropic` or any other — may be constructed anywhere.** Ensemble nodes receive the AD-2 gateway by injection and call it like every other stage; LangGraph supplies the graph, the state and the concurrency, not the model access. The outer pipeline is a plain sequential async stage runner. Inside the graph, the three adapter nodes run **concurrently** with per-node timeouts (`add_node(..., timeout=...)`, which is why the LangGraph 1.2 pin is load-bearing) drawn from `config/models.toml`; a node that times out is dropped, not retried. The Judge scores whatever candidates survived the AD-11 gate — two or more is the normal path, one is `degraded`, zero degrades to the FR-4 baseline CV with an inline banner. Any future agent outside this package requires a new ADR that explicitly overrides the FR-5 stance.

### AD-13 — One writer process; two sessions, both keyed, both through repositories

- **Binds:** FR-9a, FR-9b, FR-13
- **Prevents:** the scheduled Watcher and an API request writing the same Application concurrently and corrupting a single-file SQLite database — while still allowing AD-9's autonomous audit writes, which a literal one-session rule would have made impossible.
- **Rule:** one process owns the database — the API container, with the Watcher scheduler in-process. SQLite runs in WAL mode. Exactly **two** SQLAlchemy sessions exist, both from the same keyed engine (AD-14): the **domain session**, which carries every business mutation inside a unit of work that owns the transaction boundary, and the **audit session**, which is append-only, commits independently, and may write nothing but `audit_log` rows. No third session, no raw SQL and no engine construction exists outside `adapters/store` — **including Alembic**, per AD-22. Long stages run in a worker task and commit through the same discipline.

### AD-14 — Key custody lives on the host; the container never touches a keychain

- **Binds:** FR-13
- **Prevents:** the plaintext-fallback failure mode, and a second code path opening the database unkeyed. It also resolves a genuine conflict between two inherited requirements: FR-13 mandates an OS-keychain-derived key, while the deployment mandate is Docker Compose — and a Linux container cannot reach Windows Credential Manager or the macOS Keychain.
- **Amended 2026-09-22.** The launcher became the host companion of AD-29 when A2 put a visible browser on the host too. Its key-custody role is unchanged; it simply is no longer the only thing living out there.
- **Amended 2026-09-24 ([ADR-0009](adr/0009-any-role-may-run-on-a-hosted-model-the-user-chooses.md)).** Hosted-provider keys join the inventory, one per declared endpoint (table below). A role routed to an endpoint whose key is missing fails at boot, naming the role, the endpoint and `uv run python -m companion key set <endpoint>`.
- **Amended 2026-10-03 ([ADR-0011](adr/0011-traces-stay-on-the-users-machine.md)).** The two Langfuse keys join the inventory (table below), passed only when tracing is enabled. `PROPULSE_TRACES_URL` and `PROPULSE_TRACES_CONTENT` are non-secret settings.
- **Rule:** the `companion` package is the only code permitted to import `keyring`. It runs natively on the host and owns this exhaustive secret inventory — **there is no "`.env` or keychain" choice anywhere**:

  | Secret | Custody | Reaches the container as |
  | --- | --- | --- |
  | Database key | OS keychain, service `propulse`, account `db-key` | `PROPULSE_DB_KEY` in the process environment |
  | IMAP app password | OS keychain, service `propulse`, account `imap-password` | `PROPULSE_IMAP_PASSWORD` in the process environment |
  | Anthropic API key | OS keychain, service `propulse`, account `anthropic-api-key` | `PROPULSE_ANTHROPIC_API_KEY` in the process environment |
  | Hosted-provider API keys, one per endpoint declared in `config/providers.toml` | OS keychain, service `propulse`, account `llm-key-<endpoint>` | `PROPULSE_LLM_KEY_<ENDPOINT>` in the process environment |
  | Langfuse public key (tracing, ADR-0011) | OS keychain, service `propulse`, account `langfuse-public-key` | `PROPULSE_LANGFUSE_PUBLIC_KEY` in the process environment |
  | Langfuse secret key (tracing, ADR-0011) | OS keychain, service `propulse`, account `langfuse-secret-key` | `PROPULSE_LANGFUSE_SECRET_KEY` in the process environment |

  The companion's per-start protocol token (AD-29) travels the same way and is never persisted anywhere. No secret is ever written to a file, placed in `.env`, baked into an image, or stored in the database; `.env` carries non-secret configuration only and `.env.example` ships with no values. Inside the container, a SQLAlchemy connect-event listener issues `PRAGMA key` as the **first statement on every pooled connection**, on the single engine every session and every migration shares. A bare `docker compose up` with `PROPULSE_DB_KEY` unset fails fast with a named remedy; it never generates a key and never falls back to plaintext. There is **one key for the whole database and no per-blob keys** — the soft-delete purge of AD-28 deletes rows and blobs, it does not rotate keys. **Stated threat model:** at-rest disk or backup compromise. A local attacker already running as Bruno can read the key from the container environment; defending against that is explicitly out of scope, and the ADR says so.

### AD-15 — Host paths on the clipboard; the browser owns the clipboard write

- **Binds:** FR-8, FR-13
- **Prevents:** two failures the first draft contained. Copy Package putting a container path on the clipboard when Bruno's file picker needs a host path — a silent break of the one flow the MVP exists to deliver. And a Python adapter inside a Linux container being assigned a clipboard write it structurally cannot perform.
- **Rule:** Compose binds the host data directory to `/data`; no named volume is used for user data. The app receives `/data` as its own I/O root and `PROPULSE_HOST_DATA_DIR` as the prefix it writes into clipboard blocks and export confirmations; path translation happens once, in `adapters/export`, and nowhere else. **The server assembles the clipboard block and returns it as a string; the frontend writes it with `navigator.clipboard.writeText` and owns the Toast** — `localhost` is a secure context, so the API is available. The block format is the EXPERIENCE.md form, `--- Field name ---` on its own line followed by the value, in the AD-7 field order, ending with the host path of the exported CV. Server-side export and clipboard assembly are one atomic operation returning one object, so the file on disk and the text on the clipboard always describe the same package version (AD-28).

### AD-16 — Local inference runs on the host, never in a container

- **Binds:** FR-2, FR-4, FR-5, FR-6, the latency NFR, the cross-platform NFR
- **Prevents:** someone containerizing Ollama for consistency and losing Metal acceleration on the M3, which turns a 45-second Brief into a multi-minute one and breaks the 90-second median target outright.
- **Rule:** Ollama and LM Studio stay native on Bruno's machine. The container reaches them over HTTP at `OLLAMA_BASE_URL`, defaulting to `http://host.docker.internal:11434`, and `LMSTUDIO_BASE_URL`, defaulting to `http://host.docker.internal:1234`; `config/models.toml` says which one each role uses; the Compose service declares `extra_hosts` with `host.docker.internal:host-gateway` so the same value resolves on Docker Desktop for Windows and macOS and on Linux Engine. This destination is row one of the AD-5 allowlist: it is loopback to the host, not egress. A boot-time health check probes the endpoint; unreachable means the Onboarding surface blocks with a named remedy, matching the FR-13 fail-fast pattern.

### AD-17 — The server owns every domain fact; the frontend re-derives none

- **Binds:** FR-2, FR-3, FR-7, FR-9a
- **Prevents:** the aging rule, the score bands, the ATS confidence thresholds and the Application status vocabulary drifting between Python and TypeScript. Two implementations of one business rule in two languages is the classic divergence this spine exists to stop.
- **Rule:** every Offer DTO carries `score`, `score_band` (`high`, `mid`, `low`), `is_aging`, `hydration`, `ats_confidence` and `is_dream` as server-computed or server-stored fields. Every generated element carries the provider and model that produced it, so the FR-7 "written by an LLM" marker needs no client-side inference. **`ApplicationStatus` is a closed server-side enum** — `identified`, `package_ready`, `submitted_manually`, `silent`, `interview`, `rejected`, `offer_received` — with a transition table in `domain/`; the API exposes transitions as named actions, never as a settable status field, and an illegal transition is rejected server-side. The frontend styles from these fields and computes no threshold, no date arithmetic and no banding. TypeScript types are generated from the OpenAPI schema into `frontend/src/api/schema.ts`; a hand-written duplicate of a server type is a review failure.

### AD-18 — One log emitter, one fixed core envelope with an open payload

- **Binds:** FR-9b, FR-12
- **Prevents:** six components inventing six log shapes, which makes the FR-9b filter-by-component, by-Offer, by-date-range requirement unimplementable — while still admitting event-specific detail, which a literally fixed envelope could not, and which the UX-mandated Judge-override record needs.
- **Rule:** components emit only via `observability.emit(event, **fields)`. The **core envelope is fixed**: timestamp, component, level, event, `actor` (`system` or `bruno`), and the optional offer id, run key, status, input hash, output hash, duration, cost in micro-euros, provider and model. Every event additionally carries an open `payload` object for its own detail — this is where the Judge override writes its from-candidate and to-candidate, and where a status transition writes its from-status and to-status. One call writes JSON to stdout **and** an `audit_log` row through the autonomous session of AD-13. `component` is a closed enum: `watcher`, `scorer`, `hydrator`, `field_anticipator`, `cv_adapter`, `ensemble`, `judge`, `package_assembler`, `gateway`, `api`, `store`, `launcher`. **Offer text, CV content and drafted answers never appear in stdout logs** — only hashes; the encrypted `audit_log` row may carry short summaries and the persisted rationales of AD-19. Retention is a rolling 90 days, older rows compacted into a dated encrypted archive blob.

### AD-19 — Every object that crosses a boundary has exactly one owning model

- **Binds:** all
- **Prevents:** the largest class of divergence available at this altitude — two units that obey every other rule and still cannot exchange data, because each invented its own shape for the same thing. This is AD-1's discipline applied to data rather than imports.
- **Rule:** each cross-boundary object is defined **once**, as a Pydantic model in the package named below, and every producer and consumer imports that definition. No parallel dataclass, no dict-shaped equivalent, no TypeScript hand-copy.

  | Object | Owning module | Crosses |
  | --- | --- | --- |
  | `RawOffer` | `domain/offers.py` | mailbox adapter to discover stage |
  | `Offer`, `OfferDTO` | `domain/offers.py` | store, pipeline, API, frontend |
  | `CvDocument` | `domain/cv.py` | every CV producer, the gate, the Judge, the renderer, the Brief, the exporter (AD-20) |
  | `ClaimSet`, `ClaimDiff` | `domain/claims.py` | extractor, comparator, Brief error state |
  | `CvCandidate`, `JudgeDecision`, `JudgeScoreline` | `domain/ensemble.py` | Ensemble, store, Comparison overlay |
  | `AtsTarget`, `ExpectedField` | `domain/ats.py` | registry, anticipator, driver, exporter, panel — one shape whether the field was observed or anticipated, distinguished by its `confidence`, never by its type |
  | `FillPlan`, `FillResult` | `domain/driver.py` | API to companion to driver and back — what to type where, and what was actually typed |
  | `OpenAnswer` | `domain/answers.py` | drafter, Brief, exporter |
  | `ApplicationPackage`, `PackageSnapshot` | `domain/packages.py` | assembler, store, History, exporter |
  | `BriefView` | `api/dto/brief.py` | API to frontend only — a derived projection, never persisted (the persisted form is `PackageSnapshot`) |
  | `StageResult`, `JobEvent` | `pipeline/results.py` | every stage, the job runner, the event stream |
  | `AuditEntry` | `observability/envelope.py` | every component, the Audit Log Viewer |
  | `ClipboardBlock`, `ExportResult` | `domain/export.py` | exporter to API to frontend |

  Score rationale, Judge rationale and per-criterion scorelines are **persisted**, not recomputed — they are fields of the models above, because the Brief, the History snapshot and the Audit Log Viewer all display them after the fact.

### AD-20 — One canonical CV representation, rendered at the edge

- **Binds:** FR-4, FR-5, FR-8
- **Prevents:** the FR-4 developer modelling the adapted CV as Markdown text while the FR-5 developer models it as structured sections — both legitimate readings of the PRD, and mutually unusable. The claim comparator, the Judge's section-header criterion, the Brief preview, the in-place edit and the exporter all consume this object.
- **Rule:** `CvDocument` is structured, not prose: an ordered list of typed sections (header, summary, experience entries with employer, role, dates, technologies and bullets, education, certifications, languages), each bullet a discrete string. Every generator produces a `CvDocument`; the claim extractor reads one; the Judge's section-header-regularity criterion is computed **deterministically from the structure**, not scored by an LLM. Rendering to a file happens once, in `adapters/render`, at export time: **`.docx` is the default export format** because it is the most reliably ATS-parseable, with `.pdf` available alongside; both are rendered from the same `CvDocument`, so they can never disagree.

### AD-21 — Generation is an asynchronous job with a replayable event stream

- **Binds:** FR-5, FR-7, FR-12, and the latency NFR
- **Prevents:** the flow the MVP exists to deliver being unbuildable. Package generation takes 45 to 90 seconds and the Brief must report its current stage live; modelled as a synchronous request it blocks, times out behind any proxy, and loses everything on a refresh.
- **Rule:** generation is started by an explicit action returning `202` and a `job_id`; it never starts as a side effect of selecting or hydrating an Offer (AD-6). The Brief subscribes to a server-sent event stream for that job and receives one `JobEvent` per stage transition, carrying the stage name, its status and the margin-annotation text the UX renders. **The stream is a view, not the state**: because AD-9 persists every stage result before it is returned, a client that reconnects or reloads replays the job's state from the store and misses nothing, and a job that survives a server restart is resumed by the AD-8 run keys rather than restarted. One Application has at most one in-flight job; a second request returns the existing `job_id`.
- **Amended 2026-10-05 (Epic 9).** Two changes. First, a job has a scope, `full` (the CV adaptation, then the answers) or `answers` (the answers stage only, against the stored adaptation, drafting only the questions without a current draft and keeping hand-edited answers); the scope is part of the run key (AD-8), and the one-in-flight rule covers both scopes. Second, a job may be started by the scheduled run as well as by Bruno's click: after a Watcher run settles, a hydrated Offer whose current Score reaches a configured threshold (default 70) and that was never generated for its text is queued once, unforced, with actor `system`, only while every role it calls is local unless Bruno opts in to hosted roles, under the cost cap, at most a configured number per run. A job Bruno starts runs before any queued automatic job. An automatic job freezes, copies, fills and marks nothing. Selecting or hydrating an Offer still never starts a job (AD-6).
- **Amended 2026-10-06 (story 9.4, review).** Automatic generation runs only after a Watcher run settles: après chaque passage du Watcher, y compris le rattrapage au démarrage. It waits in a thread of its own, stoppable and joined on shutdown; a run landing meanwhile is coalesced into one more pass under the same per-run budget. A re-score never queues a job, not even an auto-confirmed Offer's: it waits for the next run. A cost-cap refusal is a structured mark on the job, and pauses automatic jobs until the month changes or the cap is raised above the spend; with hosted roles opted in, a spend near the cap pauses them before any is queued. A job that failed for an infrastructure reason is retried at the next run, twice at most per text. When Bruno joins an automatic job in flight it becomes his (an append-only joined marker); a different request of his runs right after it.

### AD-22 — Migrations run in-process, on the keyed engine, from a single head

- **Binds:** FR-13, FR-9a, FR-9b
- **Prevents:** exactly the second unkeyed database path AD-14 exists to forbid. Alembic's generated `env.py` builds its own Engine from a URL; against SQLCipher that engine has no `PRAGMA key`, so on a fresh file it silently creates a **plaintext** database, and against an existing one it fails with a misleading "file is not a database".
- **Rule:** `env.py` never constructs an Engine. It is wired to receive the application's keyed engine from `adapters/store`, so every migration inherits the AD-14 connect listener. Migrations run **at application boot, in-process, before the API accepts a request**; there is no separate migration command in the Quickstart and no Compose step that could run against an unkeyed engine. Alembic keeps a **single head** — a CI check asserts `alembic heads` returns one — and every schema change ships as a migration, never as a hand edit.

### AD-23 — Mutable user state lives in the database, and human intent outranks the cache

- **Binds:** FR-12, FR-7, FR-9a, and the Settings surface
- **Prevents:** two contradictions the first draft carried. Settings offers a runtime cost cap and runtime model routing while AD-3 and AD-4 treated both as boot-time file config — so the cost-cap modal's only escape action wrote to a file nobody reads. And Bruno's hand edits and Judge override lived inside stage artifacts that AD-8 invalidates, so editing a prompt would silently erase his work.
- **Amended 2026-10-04 ([ADR-0010](adr/0010-employer-postings-are-read-where-employers-publish-them.md)'s amendment).** Registry entries Bruno accepts in the app are user state: an append-only store table, merged over `config/employers.toml` per careers run. One deliberate exception to "the database value wins": a name or alias collision, which only a later hand edit of the file can create, is won by the file, and the accepted entry is reported `shadowed`. A click never makes boot fail.
- **Rule:** a `settings` table holds every tunable: cost cap, score threshold, per-role model overrides, dark-mode preference, Watcher schedule, canonical-profile pointer. **Precedence is fixed: the database value wins where one exists, the config file supplies the default, and boot validation runs on the merged result** — so a Settings write is live without a restart. Closed enums, provider wiring and the price table stay file-config and are not settable. **Human-authored state — hand edits, the Judge override, the dream-file flag, the mark-as-submitted action — is stored against the Application, never inside a stage artifact**, so an AD-8 cache invalidation cannot destroy it, and a regenerated section is re-applied over Bruno's edit only with an explicit, visible confirmation. The 600 ms edit debounce is flushed synchronously before any Copy Package, export or status transition, so the UJ-1 climax — edit a word, immediately press the copy shortcut — can never lose the last keystroke.

### AD-24 — The latency budget is a configured constraint, not an aspiration

- **Binds:** FR-4, FR-5, FR-6, and the per-Offer performance NFR
- **Prevents:** the headline numbers — 90 seconds median on the M3, 120 on Windows — existing only as prose, so nothing fails when they are missed and no one notices the regression.
- **Rule:** `config/budgets.toml` declares a per-stage timeout whose sum is under the platform median target, and the per-node Ensemble timeouts of AD-12 are drawn from it. Every `StageResult` carries its duration; any LLM call over 60 seconds is tagged `slow_path` in its audit entry, per the NFR. The eval harness measures median and P95 end-to-end time over the corpus, and **CI fails when the median exceeds the platform target or P95 exceeds twice the median** — the same gate that guards Ensemble quality guards its speed.

### AD-25 — The app binds to loopback only

- **Binds:** FR-7, FR-13, and the no-auth single-user premise
- **Prevents:** an application with deliberately no login screen being published to the local network by a Compose port mapping's default behaviour — on a café or coworking Wi-Fi, that exposes Bruno's CV, his Offers and his application history to everyone on the subnet.
- **Rule:** the Compose port mapping binds explicitly to `127.0.0.1`, and so does the companion's protocol port (AD-29). The app has no authentication because it is unreachable from another host, and those two facts are a single decision — any future change to the binding requires authentication in the same change. The companion's port is loopback **and** token-guarded, because unlike the app it can act on Bruno's behalf outside the machine. No CORS configuration exists, because the built frontend is served by the same FastAPI origin.

### AD-26 — The tone contract is a deterministic gate, like claim fidelity

- **Binds:** FR-5, FR-6
- **Prevents:** the PRD's three mechanical rules degrading into a prompt instruction the model may ignore — and the gate covering only the Ensemble while FR-6's drafted answers, which a recruiter reads just as closely, go unchecked.
- **Rule:** `domain/tone.py` implements all three PRD rules deterministically over any recruiter-facing text — the banned-phrase denylist, mean sentence length at most 25 words, and no em-dash inside a bullet. **It runs on every recruiter-facing artifact: each Ensemble candidate and every FR-6 open answer.** A violation is a regeneration trigger with the offending phrase named, bounded by the same three-attempt rule as AD-11, after which the text is surfaced to Bruno flagged rather than silently shipped. Tone is a gate, not a Judge criterion the Judge may trade away; the Judge's tone-alignment score measures voice fit above this floor, not compliance with it.
- **Amended 2026-10-03 (story 4.2).** An Ensemble candidate that violates the tone gate is discarded, not regenerated or flagged: the Ensemble has alternatives, so a tone violation blocks there, as a claim or language failure does, and the discard is audited with the rule codes (`ensemble.candidate_discarded`). The baseline adaptation and FR-6 answers keep the flag-after-three-attempts rule above.

### AD-27 — Bruno's own inputs are first-class, encrypted, and versioned

- **Binds:** FR-2, FR-4, FR-5, FR-10, FR-13
- **Prevents:** AD-11 resting on a canonical claim set with no defined origin; FR-2 scoring against a profile that exists nowhere; the PRD's "structured file at a known path" quietly violating FR-13 by leaving Bruno's CV in plaintext on disk; and the eval corpus colliding with FR-10's "no personal data in the repository".
- **Rule:** the master CV, the canonical profile (skills, seniority, target locations and work arrangement, working languages, sector preferences and the scoring criteria FR-2 uses; target locations and working languages are **stated by Bruno, never inferred** — not from the CV's header, and not from network location, which a VPN makes meaningless) and the voice-profile samples are **entities in the encrypted store**, not files on disk. Onboarding imports them once — Bruno points at a file, the app parses it into a `CvDocument` plus a `ClaimSet` plus a `Profile`, persists them encrypted, and does not retain the source file. Each is **versioned**: a Package snapshot records which version produced it, so History stays truthful after Bruno updates his CV, and a claim may be marked `required` for the AD-11 drop check. The **eval corpus lives in the host data directory, not the repository**; the repository ships the harness, the regression script and anonymised fixtures only.

### AD-28 — One freeze point, one owner for an Application's lifecycle

- **Binds:** FR-8, FR-9a, and the crash-recovery and soft-delete behaviour
- **Prevents:** the FR-9a "immutable snapshot of the Package as sent" having no defined moment of capture — so one story snapshots at Copy Package, another at mark-as-submitted, and the two disagree about what Bruno actually sent — and the 30-day soft-delete purge having no owner.
- **Amended 2026-09-22.** A2 adds a third way the package leaves, so the freeze point has to govern it too: **a pre-fill reads a `PackageSnapshot`, never live state.** Requesting a pre-fill on an unfrozen package freezes it first, under the same operation and the same version, so what the browser types and what the file holds can never describe different packages.
- **Rule:** **Copy Package is the freeze point.** It is one server-side operation that flushes pending edits (AD-23), renders the CV file, assembles the clipboard block, and writes an immutable `PackageSnapshot` — all in one transaction, all carrying one `package_version`. Re-running the Ensemble or editing afterwards produces `package_version + 1` and a new snapshot on the next Copy Package; earlier snapshots are never mutated, and the exported file is written per version so the file and the clipboard text of a given version always agree. The **pipeline owns Application creation** — an Application is created at first hydrate, not at discovery and not by the frontend. Soft-delete is owned by a single store-level lifecycle: a discarded Application is hidden from History and the Restore Banner for 30 days, then its rows and blobs are hard-deleted. **No key rotation accompanies the purge** — there is one database key (AD-14), and the UX note describing per-blob key rotation is superseded by this rule.

### AD-29 — One host companion, one loopback protocol, one token

- **Binds:** FR-3, FR-8, FR-13, deployment
- **Prevents:** the host side sprawling into three unrelated scripts — and the new exposure A2 creates: a loopback port with no authentication is open to everything else running as Bruno, so any local process could drive his browser or ask for his database key.
- **Rule:** exactly one host-side process exists. It carries key custody (AD-14) and the form driver (AD-30); nothing else migrates to it without an ADR. It starts the container, mints a **fresh random token at every start**, passes it in the container's environment alongside the secrets, and rejects every request on its loopback port that does not carry it. It binds to `127.0.0.1` only. The protocol is a closed set of named operations — read a form, pre-fill a form, report status. (Posting reads moved to `adapters/careers` on 2026-09-30, ADR-0010.) There is no generic navigate-or-execute call, because a general-purpose remote-control surface is what turns a companion into a liability. The container is its only client. The companion holds no user data and writes nothing to disk.
- **Amended 2026-10-05 (Epic 9, [ADR-0008](adr/0008-visible-browser-pre-fill-and-the-submit-boundary.md)'s third amendment of that date).** The closed set is unchanged: `status`, `read_form`, `fill_form`. `fill_form` takes an opaque fill reference from the app, and `status` reports the window a fill handed over: that reference, its host, open or closed, and when it closed. The companion holds that in memory only, and still writes nothing to disk. After `start`, once the app answers its health check, the companion opens the app's loopback URL in the default browser, once (`--no-browser` or `PROPULSE_NO_BROWSER=1` skip it); that is a local launch, not a destination and not a protocol operation.
- **Amended 2026-10-06 (story 9.6).** The `status` reply now carries the protocol version and the handed-over fills: `{"status": "running", "protocol": 2, "handed_over": [{"fill_ref", "state"}]}`, each fill by its reference and its state (`open` or `closed`) only; the host and the closing time stay in the companion's memory. `fill_form` takes an optional `fill_ref`, which the container sends only when set, so an older companion still accepts a fill. A reply without `protocol` 2 or later, or no reply, is read as unknown, never as closed. The app reads the question it derives from them at `/api/offers/{ref}/form/prefill/sent` (`GET`, and `POST` to record a showing or Bruno's answer), guarded like every state-changing route; nothing there marks an Application.

### AD-30 — The form driver drives a visible browser, and structurally cannot submit

- **Binds:** FR-3, FR-6, FR-8, and the human-in-the-loop constraint
- **Prevents:** the one failure that would make ProPulse a different product from the one specified. A pre-fill driver is a submit driver with one line commented out, so the difference has to be structural rather than procedural. It also prevents the hidden-automation pattern the compliance position rejects.
- **Rule:** the driver launches a **visible, non-headless** browser window on an allowlisted employer-ATS host, and Bruno watches it work. Its interface exposes exactly two operations — `read_form`, `fill_form` (posting reads moved to `adapters/careers`, ADR-0010) — and **no operation that clicks, submits, or dispatches an event to a submit control**; the capability is absent from the interface, not guarded by a flag. Before filling, the driver enumerates submit-like controls and records them as untouched. It never answers or bypasses a CAPTCHA, never fills a credential field, never creates an account, and stops with a named status at an authentication wall. **LinkedIn and every other job board are outside the allowlist by name** — offers that live only there fall back to Copy Package (AD-15). One window at a time, closed when the operation ends. Every operation writes an audit entry naming the host and the fields touched. After a fill the driver stops and hands the window over; the Application does not reach `submitted_manually` until Bruno says so (AD-17).
- **Amendment (2026-10-05, story 6.5):** the field-mapping confidence threshold is resolved (story 6.5): a field is typed only on an exact match of its read reference, cleaned label and compatible kind, from an observed list; anything else is left empty and reported. A pre-fill types only the package version it froze or reused in the same operation, against the form's latest read, and never changes the Application's status.
- **Amendment (2026-10-05, Epic 9, [ADR-0008](adr/0008-visible-browser-pre-fill-and-the-submit-boundary.md)'s third amendment of that date):** one user action, `Pré-remplir`, makes the app call `read_form` and then, only when every open question of that read has a current draft, freeze and call `fill_form`. The sequence lives in the container's pipeline; the driver's interface is unchanged. The read's window closes before the fill's opens, so one window is open at a time. A read that reveals new or changed questions stops before any freeze or fill, drafts only those questions (answers-only job, never the CV adaptation), and waits for Bruno's next click on `Remplir le formulaire`. A window opens only on Bruno's click; selection, generation, automatic generation and match confirmation never open one. When the handed-over window closes, the Brief asks `Tu l'as envoyée ?`; only Bruno's `Oui` reaches the mark route, and the Application still never reaches `submitted_manually` without his action (AD-17).

### AD-31 — Output language is decided once per Offer, and checked

- **Binds:** FR-2, FR-4, FR-5, FR-6
- **Prevents:** each generator guessing a language on its own; a German, or mixed-language, document reaching an export for a user who cannot read it.
- **Rule:** every Offer carries a `target_language`, `en` or `fr`, set once when the Offer is scored: `fr` when the Offer is written in French, `en` otherwise. It is never another language, since Bruno's working languages are English and French (AD-27). Every generating stage — baseline adaptation, the Ensemble adapters, answer drafting — receives `target_language` as an input and folds it into its run key (AD-8). Before persistence, a deterministic language check in `domain` rejects a generated text whose detected language differs from `target_language`, alongside the claim gate (AD-11) and the tone gate. Separately, an Offer that requires a language outside Bruno's working languages is scored as a mismatch, and its rationale names the language.

### AD-32 — A trace carries metadata unless the user asks for text

- **Binds:** FR-9b, NFR observability, the no-text-in-logs rule.
- **Added 2026-10-03 ([ADR-0011](adr/0011-traces-stay-on-the-users-machine.md)).** Tracing is opt-in and off by default; the trace collector is the sixth AD-5 destination class.
- **Rule:** tracing is emitted only through `adapters/tracing`, wired in the composition root. The gateway is decorated with the LangSmith SDK's `traceable`; the Ensemble graph is traced through its LangChain run tree. By default a span carries role, provider, model, latency, token counts, cost, cache hit, run key and the prompt and output hashes, and never offer, posting, CV or answer text. `PROPULSE_TRACES_CONTENT=1` adds prompts and outputs, for demos on the anonymised corpus. A tracing failure never fails a stage.

## Consistency Conventions

| Concern | Convention |
| --- | --- |
| Domain naming | Entity names match the PRD Glossary verbatim — Offer, Application, Application Package, Application Brief, Ensemble, Judge, Watcher, Scorer, Copy Package. No synonyms anywhere in code, DTOs, log events or UI strings. |
| File and symbol naming | Python modules are snake_case, one stage per module. React components are PascalCase, one per file, named after the DESIGN.md component token with the braces dropped — OfferRow, ApplicationBriefCard, FieldAnticipationPanel, CostMeterChip, EnsembleCandidateCard, RestoreBanner. |
| Python style | PEP 8, type hints on every signature, Google-style docstrings, per the project conventions. `ruff` and `mypy --strict` run in CI over `domain`, `pipeline` and `ensemble`. |
| Immutability | Domain models are frozen; a change produces a new instance. No in-place mutation of an entity outside a repository. |
| Identifiers | UUIDv7 for every internal id. The source-native id is stored verbatim. `Offer.display_no` is a monotonic integer assigned by the store inside the insert transaction — it is the dossier file number the UX renders and must never be derived from the UUID or computed by the frontend. |
| Dedup key | Primary key is source plus source-native id. Secondary is a content fingerprint, `blake2s` over the normalised company, title and location — defined now so v1.1 cross-source dedup needs no table reshape. |
| Dates and time | UTC everywhere in storage and on the wire, ISO-8601 with a trailing Z, stored as TEXT. Europe/Paris appears only in frontend rendering. No naive datetime crosses a boundary. |
| Money | Integer micro-euros (one millionth of a euro) in storage and on the wire — a single local-model call rounds to zero cents, which would destroy the Cost Meter's signal. Formatted for display only at the rendering edge. |
| Hashes | `blake2s`, hex, truncated to 16 characters, for input hash, output hash and run key. One helper, in `domain/hashing.py`. |
| API envelope | Every response is an object with `ok`, `data`, `error` and `meta`. `error` carries a code, message and optional detail, the code drawn from a closed enum shared with the frontend through the generated schema. HTTP status carries transport semantics; `ok` carries domain semantics. Absent and null are distinguished: an optional field omitted means not yet computed, null means computed and empty. |
| Status transitions | Exposed as named actions on the Application resource, never as a settable field. The transition table lives in `domain/applications.py` and is the only authority on what follows what. |
| Errors | Adapters raise typed exceptions declared in `ports/errors.py`. The job runner converts them to a stage result. The API layer converts them to the envelope. No layer swallows an error without emitting an audit entry. |
| Configuration | `pydantic-settings` only, loaded in the `config` package, merged with the `settings` table per AD-23. `os.getenv` appears nowhere else. |
| Prompts | Versioned files under `pipeline/prompts` and `ensemble/prompts`, each carrying a prompt-version constant that feeds the run key of AD-8. Prompts are never inline string literals in stage code. |
| Structured output | Every LLM call declares a Pydantic schema. Local calls pass the JSON Schema to Ollama's `format` parameter; cloud calls use structured outputs. No regex salvage of model prose, anywhere. |
| Tone contracts | Two separate, non-interchangeable contracts. The recruiter-facing gate is `domain/tone.py`, per AD-26. The app-microcopy denylist from EXPERIENCE.md lives under `frontend/src/copy` and is a frontend concern only. Neither imports the other. |
| Testing | `pytest`, split into `tests/unit`, `tests/integration` and `tests/eval`. No network in unit or integration tests — the LLM port is satisfied by a fake gateway, the mailbox port by captured digest fixtures. Coverage floor 80% on domain, pipeline and ensemble, per the project conventions. Frontend keyboard and focus behaviour is covered by component tests, since the WCAG 2.2 AA floor makes keyboard operation a primary path rather than a nicety. |
| CI | One workflow: `ruff`, `mypy --strict`, `import-linter`, the AD-5 destination contract test, `alembic heads` single-head check, `pytest` with the coverage floor, and the AD-24 latency gate over the eval corpus. |
| Logging | Per AD-18. No `print`, and no bare logger creation outside the `observability` package. |
| Commits | Conventional Commits, per the project conventions. Every feature ships through a BMad story; even a one-line fix carries a quick-spec, dev-story and code-review trail. |

## Stack

| Name | Version | Verified |
| --- | --- | --- |
| Python | 3.13 (image `python:3.13-slim-trixie`) | held below 3.14 for C-extension wheel availability |
| FastAPI | 0.141.1 | checked 2026-09-22, PyPI |
| uvicorn | 0.53.0 | checked 2026-09-22, PyPI |
| sse-starlette | 3.4.11 | checked 2026-09-22, PyPI — the AD-21 event stream |
| Pydantic | 2.13.5 | checked 2026-09-22, PyPI |
| pydantic-settings | 2.15.0 | checked 2026-09-22, PyPI |
| SQLAlchemy | 2.0.54 typed ORM | checked 2026-09-22, PyPI |
| Alembic | 1.20.0 | checked 2026-09-22, PyPI |
| sqlcipher3 | 0.6.2 | checked 2026-09-22, PyPI — **not** `sqlcipher3-binary`, which is x86_64-Linux only and breaks the Apple Silicon target |
| keyring (host launcher only) | 25.7.0 | checked 2026-09-22, PyPI — Windows Credential Locker and macOS Keychain backends |
| LangGraph | 1.2.12 | checked 2026-09-22, PyPI — `add_node(timeout=...)` requires 1.2, so this pin is load-bearing for AD-12 |
| langchain-core | 1.6.6 | checked 2026-10-03, PyPI — allowed inside `propulse/ensemble` only (AD-12, amended 2026-10-03) |
| langsmith[otel] | 0.14.4 | checked 2026-10-03, PyPI — OpenTelemetry-only mode, no LangSmith account (AD-32, ADR-0011) |
| opentelemetry-exporter-otlp-proto-http | 1.45.0 | checked 2026-10-03, PyPI — the OTLP exporter to the self-hosted Langfuse (AD-5 sixth class, AD-32) |
| ollama Python client | 0.6.2 | checked 2026-09-22, PyPI — structured outputs via JSON Schema |
| anthropic Python SDK | 1.7.0 | checked 2026-09-22, PyPI |
| Claude model, Judge fallback | `claude-opus-5` | adaptive thinking, effort medium; about EUR 0.12 per Judge call on a 7k-in, 4k-out basis with thinking billed as output |
| APScheduler | 3.11.3 | checked 2026-09-22, PyPI |
| httpx | 0.28.1 | checked 2026-09-22, PyPI |
| Playwright (host companion only) | 1.63.0 | checked 2026-09-22, PyPI — runs on the host, visible browser, never in the container |
| python-docx | 1.2.0 | checked 2026-09-22, PyPI — the default `.docx` export of AD-20 |
| WeasyPrint | 70.0 | checked 2026-09-22, PyPI — PDF export; needs Pango in the image |
| import-linter | 2.15 | checked 2026-09-22, PyPI — load-bearing for AD-1 and AD-12 |
| Node | 22 LTS | Node 20 reached end of life 2026-03-24; Vite 8 requires 20.19+ or 22.12+ |
| React | 19.3.0 | checked 2026-09-22 — released 2026-09-09 |
| Vite | 8.3.0 | checked 2026-09-22, npm registry |
| Tailwind CSS | 4.3.3 | checked 2026-09-22 — CSS-first theme, Vite plugin |
| TypeScript | 7.0.2 | checked 2026-09-22, npm registry |
| openapi-typescript | 7.13.0 | checked 2026-09-22, npm registry — generates the AD-17 client types |
| Docker Compose | v2 | single service, host bind mount, loopback port binding |

## Structural Seed

Deployment and runtime topology — note what is deliberately **not** in a container, and that nothing reaches a recruiter:

```mermaid
graph LR
  subgraph HOST["Bruno's machine: Windows 11 or macOS 14+ M3"]
    COMP["companion: key custody + Playwright form driver + token-guarded loopback"]
    KC[("OS Keychain / Credential Manager")]
    OLL["Ollama (OLLAMA_BASE_URL, port 11434) and LM Studio (LMSTUDIO_BASE_URL, port 1234, /v1/chat/completions and /v1/models) — native, GPU or Metal"]
    BR["His browser on 127.0.0.1 — owns the Clipboard API"]
    PW["Visible browser window, driven — he watches it"]
    DATA[("host data dir — bind mount")]
    subgraph DOCK["Docker Compose — single service, bound to loopback"]
      API["FastAPI + static React bundle + in-process scheduler"]
    end
  end
  CLOUD["api.anthropic.com — cloud inference only"]
  MAIL["IMAP mailbox — job-alert digests, read-only"]
  ATS["Employer ATS form — read and pre-fill, never submit"]

  COMP --> KC
  COMP -->|"secrets + per-start token in process env"| API
  COMP --> PW
  PW --> ATS
  API -->|"loopback, token-guarded"| COMP
  BR <-->|"SSE job events"| API
  API -->|"host.docker.internal"| OLL
  API --> DATA
  API --> CLOUD
  API --> MAIL
```

The submit control is the one thing in that picture nothing in the system can reach. Bruno clicks it, in the window he has been watching.

Pipeline stages, and where the one agentic stage sits:

```mermaid
graph TD
  W["Watcher — discover, scheduled"] --> S["Scorer"]
  S --> SEL["Bruno selects an Offer — no cost, no generation, no browser"]
  SEL --> HY["Hydrate — driver reads posting and live form, or Bruno pastes"]
  HY --> GEN["Bruno starts generation — explicit action, async job"]
  GEN --> FA["Field list — observed from the form, else anticipated from the registry"]
  GEN --> CV["CV Adaptation — FR-4 baseline"]
  CV --> G1["Claim + tone gate"]
  G1 --> A1["Agent-ATS"]
  G1 --> A2["Agent-Recruiter"]
  G1 --> A3["Agent-Balanced"]
  A1 --> G2["Claim + tone gate per candidate"]
  A2 --> G2
  A3 --> G2
  G2 --> J["Judge — selects or synthesises"]
  J --> G3["Claim gate on synthesised output"]
  G3 --> PA["Package Assembler"]
  FA --> PA
  G1 -->|"Ensemble degraded or zero survivors"| PA
  PA --> AN["Answer Drafter — FR-6, tone-gated"]
  AN --> BRIEF["Application Brief — FR-7"]
  BRIEF --> CP["Copy Package — freeze point, FR-8"]
  CP --> PF["Pre-fill the visible form from the frozen snapshot — AD-30"]
  CP --> CB["Clipboard and file export — the fallback path"]
  PF --> SUB["Bruno reads the form and clicks Submit"]
  CB --> SUB
```

Core entities:

```mermaid
erDiagram
  PROFILE ||--o{ APPLICATION_PACKAGE : "versioned input to"
  CANONICAL_CLAIM_SET ||--o{ CV_CANDIDATE : "gates"
  OFFER ||--o{ APPLICATION : "pursued by"
  OFFER ||--o| ATS_TARGET : "resolves to"
  APPLICATION ||--|| APPLICATION_PACKAGE : "has one active"
  APPLICATION ||--o{ PACKAGE_SNAPSHOT : "frozen at Copy Package"
  APPLICATION ||--o{ HUMAN_EDIT : "owns"
  APPLICATION ||--o{ STATUS_TRANSITION : "logged as"
  APPLICATION_PACKAGE ||--o{ CV_CANDIDATE : "considered"
  APPLICATION_PACKAGE ||--o{ OPEN_ANSWER : "contains"
  APPLICATION_PACKAGE ||--o| JUDGE_DECISION : "selected by"
  JUDGE_DECISION ||--o{ JUDGE_SCORELINE : "explains"
  OFFER ||--o{ STAGE_RESULT : "produced"
  STAGE_RESULT ||--o{ AUDIT_ENTRY : "emitted"
  AUDIT_ENTRY }o--o| LLM_CALL : "meters"
  SETTINGS ||--o{ LLM_CALL : "caps"
```

Source tree:

```text
propulse/
  domain/          # entities, canonical models, scoring, claim comparator, tone gate, ATS registry — no I/O
  ports/           # Protocol definitions and typed errors
  pipeline/        # job runner, the stages, run key, prompts
  ensemble/        # the ONE agentic component: LangGraph subgraph + README (FR-5, FR-11)
  adapters/
    mailbox/       # IMAP digest reader and parser, fixture-backed
    llm/           # gateway, local (Ollama, LM Studio) and cloud (Anthropic) providers, cost ledger
    store/         # SQLCipher engine, repositories, unit of work, audit session, Alembic
    export/        # clipboard block assembly, path translation, ZIP bundle
    render/        # CvDocument to .docx and .pdf
    driver/        # client for the companion's loopback protocol
  api/             # FastAPI routers, DTOs, SSE job stream, static mount
  observability/   # the single emitter, audit projection
  config/          # pydantic-settings, models.toml, pricing.toml, budgets.toml
  main.py          # composition root — the only place adapters are constructed
frontend/          # React, Vite, Tailwind; generated API types; owns the Clipboard API call
companion/         # HOST process: keyring custody, Playwright form driver, Compose wrapper,
                   # token-guarded loopback server. Three operations, none of them submit.
eval/ensemble/     # harness, regression script, anonymised fixtures (the corpus lives in the data dir)
docs/adr/          # FR-11 Architecture Decision Records
tests/             # unit / integration / eval
```

## Capability → Architecture Map

| Capability | Lives in | Governed by |
| --- | --- | --- |
| FR-1 Watcher, Offer discovery | `adapters/mailbox`, `pipeline/stages/discover.py` | AD-5, AD-6, AD-19, the dedup convention |
| FR-2 Relevance Scoring | `domain/scoring`, `pipeline/stages/score.py` | AD-2, AD-3, AD-8, AD-17, AD-27, AD-31, ADR-0009 |
| FR-3 Target-form field anticipation | `domain/ats/registry.py`, `pipeline/stages/anticipate.py`, `companion/driver` | AD-7, AD-17, AD-19, AD-29, AD-30 |
| FR-4 CV Adaptation, baseline | `pipeline/stages/adapt_cv.py`, `domain/claims`, `domain/cv.py` | AD-2, AD-8, AD-11, AD-20, AD-26, AD-31, ADR-0009 |
| FR-5 Ensemble and Judge, flagship | `ensemble` | AD-11, AD-12, AD-2, AD-4, AD-20, AD-24, AD-26, AD-31, AD-32, ADR-0009, ADR-0011 |
| FR-6 Open-question answer generation | `pipeline/stages/draft_answers.py` | AD-2, AD-3, AD-6, AD-7, AD-26, AD-31, ADR-0009 |
| FR-7 Application Brief | `api/routers/brief.py`, `frontend/src/surfaces/Dashboard` | AD-9, AD-10, AD-17, AD-19, AD-21 |
| FR-8 Copy Package and form pre-fill | `adapters/export`, `adapters/render`, `adapters/driver`, `companion/driver`, frontend clipboard call | AD-5, AD-15, AD-20, AD-28, AD-29, AD-30 |
| FR-9a Application history | `adapters/store/repositories/applications.py` | AD-9, AD-13, AD-17, AD-28 |
| FR-9b Action Audit Log | `observability`, `adapters/tracing` (opt-in traces) | AD-18, AD-9, AD-13, AD-32, ADR-0011 |
| FR-10 Public repository and README | repository root, `docs` | AD-14 secret inventory, AD-27 corpus location, AD-5 |
| FR-11 Architecture Decision Records | `docs/adr` | this spine — one ADR per load-bearing decision |
| FR-12 Cost Meter | `adapters/llm/cost.py`, `observability` | AD-2, AD-4, AD-18, AD-23, the micro-euro convention, ADR-0009 |
| FR-13 Local Encrypted Storage | `companion`, `adapters/store` | AD-14, AD-9, AD-15, AD-22, AD-27, AD-29 |
| Settings surface | `api/routers/settings.py`, `settings` table | AD-23, AD-3, AD-4 |
| Onboarding and first run | `api/routers/onboarding.py`, `companion` | AD-14, AD-16, AD-27, AD-29 |
| Crash recovery and Restore Banner | `pipeline`, `api/routers/restore.py` | AD-8, AD-9, AD-21, AD-23 |
| Audit Log Viewer | `api/routers/audit.py` | AD-18 |
| Deployment, environments, operations | `docker-compose.yml`, `companion`, CI workflow | AD-14, AD-15, AD-16, AD-22, AD-24, AD-25, AD-29 |

## Open Questions

- **Digest format drift.** The job-alert digest layout is undocumented and changes without notice. The parser must be contract-tested against captured fixtures and must fail loudly — "digest format changed, zero Offers parsed" — rather than silently returning nothing. The project brief already requires a recurring compliance-maintenance story; this parser belongs to it. The careers readers follow the same rule (story 8.5): contract-tested against fixtures captured live, each read's health appended to `careers_health`, a source that answers and yields nothing parsed surfaced as `degraded` in the morning list, and the recurring story's checklist ([`docs/compliance/tos-drift-checklist.md`](compliance/tos-drift-checklist.md)) covers their hosts and `/wday/cxs`.
- **IMAP authentication mechanism.** App password with two-step verification is confirmed to work for personal Gmail as of 2026-09-22, but Google has been steering integrations toward OAuth 2.0 and already blocks app passwords on Workspace accounts. The `MailboxPort` abstraction absorbs a later switch; which mechanism ships in MVP is settled at first implementation.
- **Local-model quality for the Judge.** Unchanged from PRD Open Question 2, and AD-3 keeps it a one-line change. The eval decides.
- **Field-mapping reliability.** The driver reads a form's accessibility tree and has to map a canonical field — "salary expectation", "why us" — onto a control whose label is whatever the employer wrote. That mapping is the part most likely to be quietly wrong, and a wrong mapping types the right answer into the wrong box. Needs a confidence threshold below which the driver leaves the field empty and says so, rather than guessing. **Resolved 2026-10-05 (story 6.5, ADR-0008 amendment):** an exact match of the read's reference, cleaned label and compatible kind, from an observed list only; everything else is left empty and reported.
- **What the driver costs in time.** The 2 to 3 day estimate for A2 is honest but unproven, and it lands on a 5 to 7 day budget. If it overruns, the Kill Switch order already has an answer: A2 drops back to Copy Package, which is a complete path on its own and needs no rework to re-expose.

## Deferred

- **Ensemble eval corpus and regression thresholds.** The spine fixes where the eval lives (AD-27), that AD-8 makes prompt edits invalidate cached results, and that CI gates both quality and latency (AD-24). It does not fix the corpus composition or the baseline — those need the ten annotated Offers to exist first. Blocking for the FR-5 quality claim, not for building FR-1 through FR-4.
- **Which model the Judge actually runs.** AD-3 makes it configuration, so the eval can settle it late.
- **LinkedIn Easy Apply pre-fill.** Declined for MVP on 2026-09-22, not merely postponed: it needs an authenticated session on the account Bruno job-hunts with, which is the exact risk this project already refused for discovery. Offers that live only on LinkedIn fall back to Copy Package. Revisiting it means answering that risk, not just writing the adapter.
- **Multi-step and account-gated application flows.** Workday's multi-page flow, forms behind account creation, and anything that asks the driver to authenticate. AD-30 stops with a named status at that wall; what a better experience looks like past it is not designed here.
- **Multi-source ingestion, v1.1.** The mailbox port and the dedup fingerprint are shaped for it; the second adapter and cross-source conflict resolution are not.
- **Company Research, Cover Letter, Silence Inference, Journey Evidence Store, all v1.1.** The audit log, the persisted rationales of AD-19 and the immutable snapshots of AD-28 are the substrate Silence Inference will read. No entity, port or role is defined for them here.
- **LLM observability platform features, v1.1.** Opt-in tracing moved into MVP on 2026-10-03 (AD-32, ADR-0011): the gateway's per-call record hook is where the tracer attaches. Hosted datasets and online evaluations stay deferred.
- **Postgres upgrade path.** AD-13's repository and unit-of-work rule keeps it possible. The single-writer assumption is what would have to break first.
- **Backup and restore beyond Export-ZIP.** Deliberately Bruno's own responsibility in MVP; no scheduled backup, no encrypted-export passphrase.
- **Command palette, Alerts, Offers Dashboard, dream-company list, all v1.1.** The dream-file flag is a stored field per AD-17, so the v1.1 configuration list needs no schema change.
- **Kill Switch degradation to Streamlit.** If the Kill Switch fires at day five, the API contract of AD-17 and AD-21 is the invariant and the frontend is the disposable part. The Streamlit surface itself is not designed here.
