# ProPulse

![backend coverage](docs/badges/coverage.svg)

ProPulse is a local, single-user job-search companion. It reads job-alert digests, scores each
offer against one person's CV and criteria, finds the posting on the employer's own site, drafts
an adapted CV and the answers the application form will ask, and leaves sending to the human. Its
only user is its author, Bruno Guedes. It is not a service, it is not multi-tenant, and it has no
operation that submits an application.

<!-- screenshot-slot: docs/img/dashboard.png -->
*Screenshot pending: the dashboard, at `docs/img/dashboard.png`, is not taken yet.*

## Why agents live in one place

An application has two hostile readers. The applicant tracking system wants keywords and a
standard structure; the recruiter wants a narrative and a tone. A single prompt compromises
between them. The Ensemble generates three candidates, one per reader and one balanced. Each
candidate's gate makes one extraction call to a model, then runs deterministic checks on it, and
a Judge picks among the survivors. That is the one place agents live in ProPulse. Everything
else, from reading the digests to scoring and drafting the package, is a deterministic,
sequential pipeline of stages, some of which call a model, and none of which is an agent: an
explicit rejection of agents everywhere.

- [ADR-0001: why agents live in exactly one place](docs/adr/0001-agents-live-in-exactly-one-place.md)
- [The Ensemble](propulse/ensemble/)

## Stack

- **LangGraph** runs the Ensemble graph: three concurrent candidates, each node with its own
  timeout, and a dropped node does not stop the others
  ([ADR-0001](docs/adr/0001-agents-live-in-exactly-one-place.md),
  [AD-12](docs/architecture-spine.md#ad-12--langgraph-lives-under-the-ensemble-package-and-nowhere-else)).
- **`langchain-core`** composes the Ensemble's prompts, inside the Ensemble only; LangChain model
  clients stay banned, so every call goes through the one LLM gateway
  ([ADR-0001 amendment](docs/adr/0001-agents-live-in-exactly-one-place.md#amendment--2026-10-03)).
- **Tracing** goes through the LangSmith SDK in OpenTelemetry mode to a self-hosted Langfuse,
  so traces stay on the machine
  ([ADR-0011](docs/adr/0011-traces-stay-on-the-users-machine.md)).
- **The rest:** Python managed by uv, FastAPI, SQLite encrypted with SQLCipher, a React
  frontend, Docker Compose, LM Studio or Ollama running natively on the host, and one LLM
  gateway that every model call goes through
  ([ADR-0002](docs/adr/0002-ports-and-adapters-with-one-llm-gateway.md)).

The rest of the design is in the [architecture document](docs/architecture-spine.md) and the
[decision records](docs/adr/README.md).

## Quickstart

The full steps, for Windows 11 and macOS, are in [docs/QUICKSTART.md](docs/QUICKSTART.md). In
short, with Docker Desktop running (on Windows, with the WSL 2 backend):

```sh
uv sync
# start LM Studio (or Ollama) natively on the host, with openai/gpt-oss-20b loaded
# with a 16384-token context
uv run python -m companion start
```

The companion starts the app because the database key lives in the OS keychain, which a
container cannot reach: it reads the key on the host and hands it to the container. The first run
imports the CV before it shows the dashboard.

## What this repository claims

- Agents live in exactly one place, the Ensemble.
- ProPulse has no operation that submits an application.
- Inference is local first; a role runs on a hosted model only when the user chooses one, and the shipped `models.toml` gives the Judge a hosted fallback that a stored Anthropic key switches on.
- The store is encrypted at rest; its key is never written to disk, and the container cannot reach the keychain.
- Traces stay on the user's machine.
- Outbound traffic goes only to declared destinations.
- No secrets are in the repository.
- The backend coverage figure is the one CI measures.

Employer careers hosts count as declared destinations when they are declared in the file or
accepted in the app; public ATS boards are probed only to propose an entry, a pasted apply URL
sends nothing to its host until the entry it proposes is accepted, and nothing is read from a
proposal until the user accepts it ([ADR-0010](docs/adr/0010-employer-postings-are-read-where-employers-publish-them.md)).

Each claim, and the CI gate or decision record that proves it, is in
[docs/claims.md](docs/claims.md).

## Evaluation

The Ensemble has not yet been measured on a real corpus. The harness, the CI gate and the
procedure exist ([eval/README.md](eval/README.md)); the run waits on a corpus of real offers,
which never enters the repository. When it runs, a positive result is an upper bound: the Judge
that scores the Ensemble's pick is the model that picked it. Until then, `PROPULSE_ENSEMBLE` is
off by default and generation uses the single prompt.

What is built, deferred and pending is in [ROADMAP.md](ROADMAP.md).

## Licence

No licence has been chosen yet, so all rights are reserved.
