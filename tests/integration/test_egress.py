"""The egress contract (AD-5, ADR-0009): hosted hosts are Anthropic plus the declared endpoints.

A gateway is built with every endpoint the shipped ``providers.toml`` shows as an example,
declared, and with an Anthropic key. The set of hosts its hosted providers can reach must equal
``{"api.anthropic.com"}`` plus the declared ``base_url`` hosts, every one over HTTPS, and every
request a hosted provider sends, recorded through a mock transport, must be a ``POST`` to one of
them. A proxy set in the environment is ignored: every endpoint client is built with
``trust_env=False``, and so is the default Anthropic client (the test injects a mock one for its
requests, so the default is pinned by its own test). The local clients (LM Studio, Ollama, the
probe) never trust the environment either. No network is used.

The careers fetcher's hosts (ADR-0010, a fifth destination class) are, from the shipped
``employers.example.toml``, exactly its sitemap hosts and Workday tenant hosts plus the three
public ATS API hosts, every sitemap over HTTPS, and never LinkedIn or any job board. The
fetcher's runtime set equals that declared set, and every request it sends, recorded through a
mock transport, is a ``GET`` over HTTPS to one of them, with no cookie, no credential and a user
agent naming ProPulse, from a client that trusts no proxy and follows no redirect by itself. The
one exception (story 8.3a) is Workday's search: a ``POST`` to exactly
``/wday/cxs/<registry tenant>/<registry site>/jobs`` on the registry Workday host, as JSON, with
the fixed body keys. Reading a candidate's posting (story 8.4a) sends only GETs, and names no
header but ``Accept: application/json``, on a Workday ``/wday/cxs`` posting path alone.

The trace collector (ADR-0011, a sixth destination class, story 4.8): the runtime trace
destination set equals ``{host of PROPULSE_TRACES_URL}``, and is empty when it is unset. Every
export, recorded at the OTLP exporter's HTTP transport, is a ``POST`` of protobuf to exactly
``<url>/v1/traces`` with the Basic authorization, and the LangSmith client's own API URL is the
collector too, so nothing reaches LangSmith's hosted platform.

The registry proposes itself (story 8.6a, ADR-0010 amended 2026-10-04): a run's careers hosts
are computed when it opens, from the file's entries and the active entries accepted in the app
(a revoked one is gone from the next run, a board entry adds no host, a shadowed or job-board
entry adds nothing); the board probe sends only GETs to the three public ATS API hosts, on their
documented list paths alone; a pending proposal never adds a host; and an accepted entry never
widens the form driver's allowlist. A pasted apply URL on an undeclared host (story 8.6b) sends
zero requests until it is accepted; the declaration row then puts its host in the set for the
acceptance's own read, which sends only GETs to that host: its ``robots.txt``, then the posting.

The form driver's client (story 6.1, AD-29; the container-to-companion link named under AD-5's
form-driver row): its only destination is ``PROPULSE_COMPANION_URL``, every request is a ``POST``
to ``/ops/read_form`` or ``/ops/fill_form`` carrying the bearer token, from a client that trusts
no proxy and follows no redirect. The employer's host is reached only by the companion's visible
browser, on the host, never from the container.

The form driver's own reach (story 6.2, AD-5's form-driver row): built exactly as
``launcher.start`` builds it, the driver asks for a window for exactly the declared form hosts of
ADR-0008's five ATS families and instances of the two Workday patterns, over https on port 443,
and for nothing else: look-alikes, the vendors' API and marketing hosts, ``http`` and other ports
are refused. Every denylisted job board, a subdomain of each and the brands under country domains
are refused by name, with no window. No registry entry, from the example file or accepted in the
app, changes any verdict: a Workday tenant is admitted only because the pattern admits every
tenant, every sitemap host is refused, and the policy takes nothing but a scheme, a host and a
port.
"""

import inspect
import json
import re
import shutil
from pathlib import Path
from types import MappingProxyType
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

import httpx
import httpx2
import pytest
from pydantic import BaseModel

from propulse.adapters.careers import (
    HttpCareersFetcher,
    board_name,
    careers_cache_dir,
    index_employer,
    probe_board,
    read_posting,
    search_workday,
)
from propulse.adapters.driver import CompanionFormDriver
from propulse.adapters.llm import build_gateway
from propulse.adapters.llm.anthropic_provider import AnthropicProvider
from propulse.adapters.llm.lmstudio_provider import LmStudioProvider
from propulse.adapters.llm.ollama_provider import OllamaProvider
from propulse.adapters.llm.probe import probe_inference
from propulse.config.careers import DEFAULT_DENYLIST, DEFAULT_DENYLIST_EXACT, load_careers_config
from propulse.config.employers import DEFAULT_EMPLOYERS_PATH, load_employers
from propulse.config.models import ModelConfig, load_model_config
from propulse.config.pricing import load_pricing
from propulse.config.providers import DEFAULT_PROVIDERS_PATH, EndpointConfig, load_endpoints
from propulse.config.settings import Settings
from propulse.domain.careers import FetchStatus
from propulse.domain.driver import DriverStatus, FillPlan, FormRequest
from propulse.domain.employers import (
    ATS_API_HOSTS,
    GREENHOUSE_API_HOST,
    AtsKind,
    Employer,
    EmployerRegistry,
    employer_hosts,
    permitted_hosts,
)
from propulse.domain.job_boards import JOB_BOARD_DOMAINS, job_board_of
from propulse.domain.llm import ChatMessage, Provider
from propulse.domain.registry_proposals import (
    Declaration,
    DeclarationAction,
    Denylist,
    MatchedPosting,
    NewDeclaration,
    NewProbe,
    ProbeLimits,
    ProbeOutcome,
    Provenance,
)
from propulse.domain.resolution import Candidate
from propulse.pipeline.registry import LiveRegistry
from propulse.pipeline.registry_probe import RegistryProber
from tests.fixtures.registry import NOW, ListedOffers, MemoryEmployerRegistry, digest_offer
from tests.unit.adapters.llm.support import InMemoryLedger, ignore_usage

ANTHROPIC_HOST = "api.anthropic.com"
PROXY = "http://proxy.invalid:9"
MESSAGES = (
    ChatMessage(role="system", content="Score it."),
    ChatMessage(role="user", content="An offer"),
)
VALID = json.dumps({"score": 1})


class Verdict(BaseModel):
    score: int


def _declared_examples(tmp_path: Path) -> EndpointConfig:
    """Every commented example of the shipped ``providers.toml``, declared."""
    text = DEFAULT_PROVIDERS_PATH.read_text(encoding="utf-8")
    examples = text[text.index("# [endpoints.") :]
    path = tmp_path / "providers.toml"
    path.write_text(
        "\n".join(line.removeprefix("# ") for line in examples.splitlines()), encoding="utf-8"
    )
    return load_endpoints(path)


def _chat(request: httpx.Request) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "choices": [{"message": {"content": VALID}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1},
        },
    )


def _anthropic(request: httpx2.Request) -> httpx2.Response:
    if request.url.path.endswith("/count_tokens"):
        return httpx2.Response(200, json={"input_tokens": 1})
    return httpx2.Response(
        200,
        json={
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "model": "claude-opus-5",
            "content": [{"type": "text", "text": VALID}],
            "stop_reason": "end_turn",
            "stop_sequence": None,
            "usage": {"input_tokens": 1, "output_tokens": 1},
        },
    )


@pytest.fixture
def declared(tmp_path: Path) -> EndpointConfig:
    endpoints = _declared_examples(tmp_path)
    assert len(endpoints.endpoints) >= 2  # the contract is not vacuous
    return endpoints


def test_the_hosted_hosts_are_anthropic_plus_the_declared_endpoints_over_https_and_post(
    declared: EndpointConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PROPULSE_ANTHROPIC_API_KEY", "sk-ant-egress")
    for variable in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY"):  # never honoured: trust_env off
        monkeypatch.setenv(variable, PROXY)
    trusts: list[bool] = []

    class RecordingClient(httpx.Client):
        """An ``httpx.Client`` that records whether it trusts the environment."""

        def __init__(self, **kwargs: Any) -> None:  # noqa: ANN401 - httpx.Client's own kwargs
            trusts.append(kwargs.get("trust_env", True))
            super().__init__(**kwargs)

    monkeypatch.setattr(httpx, "Client", RecordingClient)
    endpoint_seen: list[httpx.Request] = []
    cloud_seen: list[httpx2.Request] = []

    def endpoint_handler(request: httpx.Request) -> httpx.Response:
        endpoint_seen.append(request)
        return _chat(request)

    def cloud_handler(request: httpx2.Request) -> httpx2.Response:
        cloud_seen.append(request)
        return _anthropic(request)

    shipped = load_model_config()
    config = ModelConfig(rows=shipped.rows, endpoints=declared.endpoints)
    keys = {endpoint.key_variable: "sk-egress" for endpoint in declared.endpoints.values()}
    gateway = build_gateway(
        Settings(),
        config,
        ledger=InMemoryLedger(),
        pricing=load_pricing(),
        endpoint_transport=httpx.MockTransport(endpoint_handler),
        anthropic_http_client=httpx2.Client(transport=httpx2.MockTransport(cloud_handler)),
        environ=MappingProxyType(keys),
    )

    hosts = gateway.hosted_hosts()
    declared_hosts = {urlsplit(e.base_url).hostname for e in declared.endpoints.values()}
    assert hosts == {ANTHROPIC_HOST} | declared_hosts
    assert all(urlsplit(e.base_url).scheme == "https" for e in declared.endpoints.values())

    judge_cloud = shipped.rows["JUDGE_CLOUD"]
    cloud = gateway.provider(Provider.ANTHROPIC)
    cloud.count_tokens(judge_cloud, MESSAGES, Verdict, 5)
    cloud.complete(judge_cloud, MESSAGES, Verdict, 5, on_usage=ignore_usage)
    for name, endpoint in declared.endpoints.items():
        row = judge_cloud.model_copy(
            update={"provider": Provider.OPENAI_COMPATIBLE, "endpoint": name, "effort": None}
        )
        client = gateway.endpoint(name)
        client.count_tokens(row, MESSAGES, Verdict, 5)
        assert client.complete(row, MESSAGES, Verdict, 5, on_usage=ignore_usage) == VALID
        assert endpoint.host in hosts

    assert len(endpoint_seen) == len(declared.endpoints)  # counting an endpoint sends nothing
    assert {r.method for r in endpoint_seen} | {r.method for r in cloud_seen} == {"POST"}
    assert {r.url.scheme for r in endpoint_seen} | {r.url.scheme for r in cloud_seen} == {"https"}
    assert {r.url.host for r in endpoint_seen} == declared_hosts
    assert trusts == [False] * len(declared.endpoints)  # no env proxy or .netrc, ever
    assert {r.url.host for r in cloud_seen} == {ANTHROPIC_HOST}
    gateway.close()


def test_the_default_anthropic_client_never_trusts_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PROPULSE_ANTHROPIC_API_KEY", "sk-ant-egress")
    for variable in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY"):
        monkeypatch.setenv(variable, PROXY)

    gateway = build_gateway(Settings(), ledger=InMemoryLedger(), environ={})

    cloud = gateway.provider(Provider.ANTHROPIC)
    assert isinstance(cloud, AnthropicProvider)
    http_client = cloud._client._client  # type: ignore[union-attr]
    assert isinstance(http_client, httpx2.Client)
    assert http_client.trust_env is False
    assert not any(mount is not None for mount in http_client._mounts.values())  # no proxy
    gateway.close()
    assert http_client.is_closed


def test_the_local_clients_never_trust_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for variable in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY"):
        monkeypatch.setenv(variable, PROXY)
    trusts: list[bool] = []

    class RecordingClient(httpx.Client):
        def __init__(self, **kwargs: Any) -> None:  # noqa: ANN401 - httpx.Client's own kwargs
            trusts.append(kwargs.get("trust_env", True))
            super().__init__(**kwargs)

    monkeypatch.setattr(httpx, "Client", RecordingClient)

    def local(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/chat":
            return httpx.Response(
                200,
                json={
                    "model": "qwen3:14b",
                    "created_at": "2026-09-28T00:00:00Z",
                    "message": {"role": "assistant", "content": VALID},
                    "done": True,
                    "done_reason": "stop",
                },
            )
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "m"}]})
        return _chat(request)

    transport = httpx.MockTransport(local)
    row = load_model_config().rows["SCORER"]
    LmStudioProvider("http://lmstudio.test:1234", transport=transport).complete(
        row, MESSAGES, Verdict, 5, on_usage=ignore_usage
    )
    ollama_row = row.model_copy(update={"provider": Provider.OLLAMA, "model": "qwen3:14b"})
    OllamaProvider("http://ollama.test:11434", transport=transport).complete(
        ollama_row, MESSAGES, Verdict, 5, on_usage=ignore_usage
    )
    assert probe_inference(
        "http://lmstudio.test:1234", ("/v1/models",), transport=transport
    ).answered

    assert trusts == [False, False, False]


def test_with_nothing_declared_the_only_hosted_host_is_anthropic() -> None:
    gateway = build_gateway(Settings(), ledger=InMemoryLedger(), environ={})

    assert gateway.hosted_hosts() == {ANTHROPIC_HOST}
    gateway.close()


EMPLOYERS_EXAMPLE = DEFAULT_EMPLOYERS_PATH.with_name("employers.example.toml")
CAREERS_HOSTS = frozenset(
    {
        "careers.capgemini.com",
        "accenture.wd103.myworkdayjobs.com",
        "careers.bcg.com",
        "careers.thalesgroup.com",
    }
)


def test_the_careers_hosts_are_the_declared_registry_hosts_plus_the_three_api_hosts(
    tmp_path: Path,
) -> None:
    path = tmp_path / "config" / "employers.toml"
    path.parent.mkdir()
    shutil.copyfile(EMPLOYERS_EXAMPLE, path)
    registry = load_employers(path)
    assert len(registry.employers) >= 4  # the contract is not vacuous

    sitemaps = [url for entry in registry.employers for url in entry.sitemaps]
    declared = {urlsplit(url).hostname for url in sitemaps} | {
        entry.host for entry in registry.employers if entry.host is not None
    }
    assert {"boards-api.greenhouse.io", "api.lever.co", "api.ashbyhq.com"} == ATS_API_HOSTS
    assert registry.permitted_hosts == declared | ATS_API_HOSTS
    assert registry.permitted_hosts == CAREERS_HOSTS | ATS_API_HOSTS
    assert all(urlsplit(url).scheme == "https" for url in sitemaps)
    assert not any(job_board_of(host) for host in registry.permitted_hosts)
    assert not any(host.endswith("linkedin.com") for host in registry.permitted_hosts)
    assert "linkedin.com" in JOB_BOARD_DOMAINS


def test_the_careers_fetcher_sends_only_anonymous_gets_to_its_declared_hosts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for variable in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY"):  # never honoured: trust_env off
        monkeypatch.setenv(variable, PROXY)
    clients: list[dict[str, Any]] = []

    class RecordingClient(httpx.Client):
        def __init__(self, **kwargs: Any) -> None:  # noqa: ANN401 - httpx.Client's own kwargs
            clients.append(kwargs)
            super().__init__(**kwargs)

    monkeypatch.setattr(httpx, "Client", RecordingClient)
    seen: list[httpx.Request] = []

    def site(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        return httpx.Response(
            200, content=b"<urlset/>", headers={"Set-Cookie": "session=1; Path=/"}
        )

    path = tmp_path / "config" / "employers.toml"
    path.parent.mkdir()
    shutil.copyfile(EMPLOYERS_EXAMPLE, path)
    registry = load_employers(path)
    settings = load_careers_config()
    careers = HttpCareersFetcher(
        registry,
        settings,
        careers_cache_dir(tmp_path / "data"),
        version="0.1.0",
        transport=httpx.MockTransport(site),
        pause=lambda seconds: None,
    )
    assert careers.permitted_hosts() == registry.permitted_hosts  # runtime set = declared set

    sitemaps = [url for entry in registry.employers for url in entry.sitemaps]
    with careers.run("0123456789abcdef") as run:
        for url in sitemaps:
            assert run.get_sitemap(url).status is FetchStatus.OK
        assert run.get(f"https://{GREENHOUSE_API_HOST}/v1/boards/acme/jobs").ok
        for refused in ("https://www.linkedin.com/jobs/view/1", "https://lnkd.in/x"):
            assert run.get(refused).status is FetchStatus.HOST_REFUSED

    assert len(seen) >= len(sitemaps) + 1  # the contract is not vacuous
    assert {request.method for request in seen} == {"GET"}
    assert {request.url.scheme for request in seen} == {"https"}
    assert {request.url.host for request in seen} <= careers.permitted_hosts()
    for request in seen:
        assert "Cookie" not in request.headers
        assert "Authorization" not in request.headers
        assert request.headers["User-Agent"].startswith("ProPulse/")
    assert clients
    assert all(kwargs.get("trust_env", True) is False for kwargs in clients)  # no proxy, .netrc
    assert all(kwargs.get("follow_redirects", True) is False for kwargs in clients)
    assert all(kwargs.get("timeout") == settings.timeout_seconds for kwargs in clients)


WORKDAY_SEARCH_KEYS = frozenset({"appliedFacets", "limit", "offset", "searchText"})


def _registry_search_paths(registry: EmployerRegistry) -> set[tuple[str, str]]:
    """``(host, /wday/cxs/<tenant>/<site>/jobs)`` for every Workday site the registry declares."""
    return {
        (entry.host, f"/wday/cxs/{entry.tenant}/{site}/jobs")
        for entry in registry.employers
        if entry.kind is AtsKind.WORKDAY and entry.host
        for site in entry.sites
    }


def test_the_careers_readers_send_gets_and_only_the_registry_workday_search_as_a_post(
    tmp_path: Path,
) -> None:
    seen: list[httpx.Request] = []

    def site(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        if request.method == "POST":
            return httpx.Response(200, json={"total": 0, "jobPostings": []})
        return httpx.Response(200, content=b"<urlset/>")

    path = tmp_path / "config" / "employers.toml"
    path.parent.mkdir()
    shutil.copyfile(EMPLOYERS_EXAMPLE, path)
    registry = load_employers(path)
    careers = HttpCareersFetcher(
        registry,
        load_careers_config(),
        careers_cache_dir(tmp_path / "data"),
        version="0.1.0",
        transport=httpx.MockTransport(site),
        pause=lambda seconds: None,
    )
    with careers.run("0123456789abcdef") as run:
        for entry in registry.employers:
            index_employer(run, entry)
            search_workday(run, entry, "AI Architect")
        refused = run.post_workday_search(
            "accenture.wd103.myworkdayjobs.com", "accenture", "NotDeclared", "AI", 0
        )
    assert refused.status is FetchStatus.HOST_REFUSED

    allowed = _registry_search_paths(registry)
    posts = [request for request in seen if request.method == "POST"]
    assert len(posts) == len(allowed) >= 4  # the contract is not vacuous
    assert {request.method for request in seen} == {"GET", "POST"}
    for request in seen:
        assert request.url.scheme == "https"
        assert request.url.host in careers.permitted_hosts()
        assert "Cookie" not in request.headers
        assert "Authorization" not in request.headers
    for request in posts:
        assert (request.url.host, request.url.path) in allowed
        assert request.url.query == b""
        assert request.headers["Content-Type"] == "application/json"
        body = json.loads(request.content)
        assert set(body) == WORKDAY_SEARCH_KEYS
        assert body["appliedFacets"] == {}
        assert body["limit"] == 20
        assert body["offset"] in range(0, 100, 20)
        assert isinstance(body["searchText"], str)


BOARD_EMPLOYERS = (
    Employer(name="GH", aliases=("GH",), kind=AtsKind.GREENHOUSE, board="acme"),
    Employer(name="LV", aliases=("LV",), kind=AtsKind.LEVER, board="acme"),
    Employer(name="AB", aliases=("AB",), kind=AtsKind.ASHBY, board="acme"),
)
BOARD_POSTINGS = {
    AtsKind.GREENHOUSE: "https://boards.greenhouse.io/acme/jobs/4012345",
    AtsKind.LEVER: "https://jobs.lever.co/acme/5b1f0e2a-0000-4000-8000-000000000001",
    AtsKind.ASHBY: "https://jobs.ashbyhq.com/acme/0d2c6c1e-0000-4000-8000-000000000001",
}


def _candidate_url(entry: Employer) -> str:
    """A posting URL as an index of ``entry`` would list it."""
    if entry.kind in BOARD_POSTINGS:
        return BOARD_POSTINGS[entry.kind]
    if entry.kind is AtsKind.WORKDAY:
        return f"https://{entry.host}/{entry.sites[0]}/job/Paris/AI-Architect_R1"
    host = urlsplit(entry.sitemaps[0]).hostname
    return f"https://{host}/job/R1/AI-Architect"


def test_reading_postings_sends_only_gets_and_accepts_json_on_workday_alone(
    tmp_path: Path,
) -> None:
    seen: list[httpx.Request] = []

    def site(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        return httpx.Response(200, content=b"{}")

    path = tmp_path / "config" / "employers.toml"
    path.parent.mkdir()
    shutil.copyfile(EMPLOYERS_EXAMPLE, path)
    registry = EmployerRegistry((*load_employers(path).employers, *BOARD_EMPLOYERS))
    careers = HttpCareersFetcher(
        registry,
        load_careers_config(),
        careers_cache_dir(tmp_path / "data"),
        version="0.1.0",
        transport=httpx.MockTransport(site),
        pause=lambda seconds: None,
    )
    with careers.run("0123456789abcdef") as run:
        for entry in registry.employers:
            top = Candidate(1, "AI Architect", None, _candidate_url(entry), 1000)
            read_posting(run, entry, top)

    postings = [request for request in seen if request.url.path != "/robots.txt"]
    assert len(postings) == len(registry.employers)  # the contract is not vacuous
    for request in seen:
        assert request.method == "GET"
        assert request.url.scheme == "https"
        assert request.url.host in careers.permitted_hosts()
        assert "Cookie" not in request.headers
        assert "Authorization" not in request.headers
        assert "Content-Type" not in request.headers
        on_cxs = request.url.path.startswith("/wday/cxs/") and "/job/" in request.url.path
        assert request.headers["Accept"] == ("application/json" if on_cxs else "*/*")


TRACES_URL = "http://host.docker.internal:3000/api/public/otel"


def test_with_tracing_off_there_is_no_trace_destination() -> None:
    from propulse.adapters.tracing import configure  # noqa: PLC0415 - the adapter under test

    assert configure(Settings(), environ={}) is None  # so the destination set is empty


def test_the_trace_destination_is_exactly_the_collector_over_otlp_post(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from langsmith import traceable  # noqa: PLC0415 - imported only for this contract
    from opentelemetry.exporter.http.transport import _urllib3  # noqa: PLC0415
    from pydantic import SecretStr  # noqa: PLC0415

    from propulse.adapters.tracing import configure  # noqa: PLC0415

    for variable in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY"):  # never honoured by urllib3
        monkeypatch.setenv(variable, PROXY)
    sent: list[tuple[str, str, dict[str, str]]] = []

    def record(
        self: object, method: str, url: str, *, headers: dict[str, str] | None = None, **_: object
    ) -> _urllib3.Urllib3HTTPResult:
        sent.append((method, url, dict(headers or {})))
        return _urllib3.Urllib3HTTPResult(status_code=200, reason="OK")

    monkeypatch.setattr(_urllib3.Urllib3HTTPTransport, "request", record)
    settings = Settings(
        traces_url=TRACES_URL,
        langfuse_public_key=SecretStr("pk-lf-egress"),
        langfuse_secret_key=SecretStr("sk-lf-egress"),
    )
    tracing = configure(settings, environ={})
    assert tracing is not None
    try:
        assert tracing.destination_hosts() == {urlsplit(TRACES_URL).hostname}

        @traceable(name="egress", client=tracing.client)  # type: ignore[attr-defined]
        def traced() -> int:
            return 1

        traced()
        tracing.flush()
        assert urlsplit(tracing.client.api_url).hostname == "host.docker.internal"  # type: ignore[attr-defined]
    finally:
        tracing.shutdown()

    assert sent  # the contract is not vacuous
    assert {(method, url) for method, url, _ in sent} == {("POST", f"{TRACES_URL}/v1/traces")}
    for _, _, headers in sent:
        named = {name.lower(): value for name, value in headers.items()}
        assert named["content-type"] == "application/x-protobuf"
        assert named["authorization"].startswith("Basic ")


COMPANION_URL = "http://host.docker.internal:50123"


def test_the_driver_client_reaches_only_the_companion_with_its_token_and_no_proxy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for variable in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY"):  # never honoured: trust_env off
        monkeypatch.setenv(variable, PROXY)
    monkeypatch.setenv("PROPULSE_COMPANION_URL", COMPANION_URL)
    monkeypatch.setenv("PROPULSE_COMPANION_TOKEN", "per-start-token")
    clients: list[dict[str, Any]] = []

    class RecordingClient(httpx.Client):
        def __init__(self, **kwargs: Any) -> None:  # noqa: ANN401 - httpx.Client's own kwargs
            clients.append(kwargs)
            super().__init__(**kwargs)

    monkeypatch.setattr(httpx, "Client", RecordingClient)
    seen: list[httpx.Request] = []

    def companion(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(302, headers={"Location": "https://boards.greenhouse.io/"})

    settings = Settings()
    driver = CompanionFormDriver(
        settings.companion_url, settings.companion_token, transport=httpx.MockTransport(companion)
    )
    form_url = "https://boards.greenhouse.io/acme/jobs/1"
    driver.read_form(FormRequest(url=form_url))
    driver.fill_form(FillPlan(url=form_url))

    assert [(r.method, str(r.url)) for r in seen] == [
        ("POST", f"{COMPANION_URL}/ops/read_form"),
        ("POST", f"{COMPANION_URL}/ops/fill_form"),
    ]  # the redirect was not followed: the employer host is never reached from the container
    assert all(r.headers["Authorization"] == "Bearer per-start-token" for r in seen)
    assert len(clients) == 2
    assert all(kwargs.get("trust_env", True) is False for kwargs in clients)
    assert all(kwargs.get("follow_redirects", True) is False for kwargs in clients)


# ------------------------------------------------- the registry proposes itself (story 8.6a)

PROBE_LIST_PATHS = (
    re.compile(r"^/v1/boards/[A-Za-z0-9._%-]+/jobs$"),  # boards-api.greenhouse.io
    re.compile(r"^/v1/boards/[A-Za-z0-9._%-]+$"),  # its board, for its name only
    re.compile(r"^/v0/postings/[A-Za-z0-9._%-]+$"),  # api.lever.co, ?mode=json
    re.compile(r"^/posting-api/job-board/[A-Za-z0-9._%-]+$"),  # api.ashbyhq.com
)
ACCEPTED_WORKDAY = Employer(
    name="Northwind",
    aliases=("Northwind",),
    kind=AtsKind.WORKDAY,
    host="northwind.wd5.myworkdayjobs.com",
    tenant="northwind",
    sites=("NorthwindCareers",),
)
ACCEPTED_LEVER = Employer(
    name="Adventure Works", aliases=("Adventure Works",), kind=AtsKind.LEVER, board="adventureworks"
)
ACCEPTED_SITEMAP_HOST = "careers.woodgrove.example"
ACCEPTED_SITEMAP = Employer(
    name="Woodgrove",
    aliases=("Woodgrove",),
    kind=AtsKind.PHENOM,
    sitemaps=(f"https://{ACCEPTED_SITEMAP_HOST}/sitemap.xml",),
)
REVOKED_GENERIC = Employer(
    name="Contoso",
    aliases=("Contoso",),
    kind=AtsKind.GENERIC,
    sitemaps=("https://careers.contoso-revoked.com/sitemap.xml",),
)


SECRET = b"\x09" * 32


class NoScores:
    """No Offer is scored: only thin ones are worth reading."""

    def current(self, offer_ids: object) -> dict[UUID, object]:
        return {}


def _accept(store: MemoryEmployerRegistry, entry: Employer) -> Declaration:
    return store.add_declaration(
        NewDeclaration(
            action=DeclarationAction.ACCEPTED,
            provenance=Provenance.URL,
            company=entry.name,
            entry=entry,
        )
    )


def _revoke(store: MemoryEmployerRegistry, accepted: Declaration) -> None:
    store.add_declaration(
        NewDeclaration(
            action=DeclarationAction.REVOKED,
            provenance=accepted.provenance,
            company=accepted.company,
            entry=accepted.entry,
            entry_id=accepted.id,
        )
    )


def _example_registry(tmp_path: Path) -> EmployerRegistry:
    path = tmp_path / "config" / "employers.toml"
    path.parent.mkdir(exist_ok=True)
    shutil.copyfile(EMPLOYERS_EXAMPLE, path)
    return load_employers(path)


def test_a_runs_careers_hosts_are_the_file_and_the_active_accepted_entries_read_per_run(
    tmp_path: Path,
) -> None:
    file = _example_registry(tmp_path)
    store = MemoryEmployerRegistry()
    _accept(store, ACCEPTED_WORKDAY)
    _accept(store, ACCEPTED_LEVER)
    _revoke(store, _accept(store, REVOKED_GENERIC))
    seen: list[httpx.Request] = []

    def site(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        return httpx.Response(200, content=b"<urlset/>")

    live = LiveRegistry(file, store, lambda: SECRET)
    careers = HttpCareersFetcher(
        live.current,
        load_careers_config(),
        careers_cache_dir(tmp_path / "data"),
        version="0.1.0",
        transport=httpx.MockTransport(site),
        pause=lambda seconds: None,
    )

    active = (*file.employers, ACCEPTED_WORKDAY, ACCEPTED_LEVER)
    assert careers.permitted_hosts() == permitted_hosts(active)
    assert careers.permitted_hosts() == file.permitted_hosts | {ACCEPTED_WORKDAY.host}
    assert "careers.contoso-revoked.com" not in careers.permitted_hosts()  # revoked
    assert employer_hosts(ACCEPTED_LEVER) == frozenset()  # a board adds no host

    # Accepted after the fetcher was built: in the next run's set, without a restart.
    later = _accept(store, REVOKED_GENERIC)
    live.invalidate()  # what every declaration writer does
    with careers.run("0123456789abcdef") as run:
        assert run.get_sitemap(REVOKED_GENERIC.sitemaps[0]).ok
    # Revoked: gone from the next run, and nothing is sent to it.
    _revoke(store, later)
    live.invalidate()
    before = len(seen)
    with careers.run("fedcba9876543210") as run:  # pragma: allowlist secret
        refused = run.get_sitemap(REVOKED_GENERIC.sitemaps[0])
    assert refused.status is FetchStatus.HOST_REFUSED
    assert len(seen) == before
    assert {request.url.host for request in seen} <= permitted_hosts((*active, REVOKED_GENERIC))


def test_a_shadowed_or_job_board_entry_adds_no_host(tmp_path: Path) -> None:
    file = _example_registry(tmp_path)
    store = MemoryEmployerRegistry()
    shadow = Employer(
        name="Thales again",
        aliases=("Thales",),
        kind=AtsKind.GENERIC,
        sitemaps=("https://careers.thales-shadow.com/sitemap.xml",),
    )
    board = Employer(
        name="Boards",
        aliases=("Boards",),
        kind=AtsKind.GENERIC,
        sitemaps=("https://www.linkedin.com/jobs/sitemap.xml",),
    )
    _accept(store, shadow)
    _accept(store, board)

    hosts = LiveRegistry(file, store, lambda: SECRET).current().permitted_hosts

    assert hosts == file.permitted_hosts
    assert not any(job_board_of(host) for host in hosts)


def test_probes_reach_only_the_three_api_hosts_on_their_documented_list_paths(
    tmp_path: Path,
) -> None:
    seen: list[httpx.Request] = []

    def api(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        return httpx.Response(404, json={"error": "not found"})

    file = _example_registry(tmp_path)
    store = MemoryEmployerRegistry()
    live = LiveRegistry(file, store, lambda: SECRET)
    careers = HttpCareersFetcher(
        live.current,
        load_careers_config(),
        careers_cache_dir(tmp_path / "data"),
        version="0.1.0",
        transport=httpx.MockTransport(api),
        pause=lambda seconds: None,
    )
    offers = ListedOffers(
        [
            digest_offer("Mistral AI", "Solutions Architect", number=1),
            digest_offer("Société Générale", "Architecte Data", number=2),
            digest_offer("Thales", "Architecte IA", number=3),  # declared in the file
            digest_offer("Jobgether", "Data Architect", number=4),  # an aggregator
        ]
    )
    prober = RegistryProber(
        live.current,
        offers,
        store,
        careers,
        probe_board,
        ProbeLimits(
            max_companies=15,
            max_slugs=2,
            requests_per_host=40,
            denylist=Denylist(DEFAULT_DENYLIST, DEFAULT_DENYLIST_EXACT),
        ),
        threshold=50,
        scores=NoScores(),
        application=lambda offer_id: None,
        secret=lambda: SECRET,
        name=board_name,
        now=lambda: NOW,
    )
    hosts_before = careers.permitted_hosts()

    prober.run()

    probes = [request for request in seen if request.url.path != "/robots.txt"]
    assert len(probes) == 2 * 2 * 3  # two probeable companies, two slugs, three boards
    for request in seen:
        assert request.method == "GET"
        assert request.url.scheme == "https"
        assert request.url.host in ATS_API_HOSTS
        assert "Cookie" not in request.headers
        assert "Authorization" not in request.headers
        assert request.headers["Accept"] == "*/*"
    for request in probes:
        assert any(pattern.fullmatch(request.url.path) for pattern in PROBE_LIST_PATHS)
        assert request.url.query in (b"", b"mode=json")
    assert all(p.outcome is ProbeOutcome.NOT_FOUND for p in store.stored_probes)
    assert careers.permitted_hosts() == hosts_before  # probing declares nothing


def test_no_request_targets_a_host_from_a_pending_proposal(tmp_path: Path) -> None:
    file = _example_registry(tmp_path)
    store = MemoryEmployerRegistry()
    pending_url = "https://careers.pending.example/1"
    match = MatchedPosting(UUID(int=1), "AI Architect", "Paris", pending_url, 900)
    store.add_probe(
        NewProbe(
            "Pending Co",
            "pending co",
            AtsKind.LEVER,
            "pendingco",
            ProbeOutcome.PROPOSED,
            None,
            (match,),
            "0" * 16,
        )
    )
    careers = HttpCareersFetcher(
        LiveRegistry(file, store, lambda: SECRET).current,
        load_careers_config(),
        careers_cache_dir(tmp_path / "data"),
        version="0.1.0",
        transport=httpx.MockTransport(lambda request: httpx.Response(500)),
        pause=lambda seconds: None,
    )

    assert careers.permitted_hosts() == file.permitted_hosts
    with careers.run("0123456789abcdef") as run:
        assert run.get(pending_url).status is FetchStatus.HOST_REFUSED
        assert run.tallies["careers.pending.example"].requests == 0


def test_accepted_entries_never_widen_the_form_drivers_allowlist(tmp_path: Path) -> None:
    from companion import launcher  # noqa: PLC0415 - the companion's start
    from propulse.domain.form_hosts import form_host_verdict  # noqa: PLC0415

    store = MemoryEmployerRegistry()
    _accept(store, ACCEPTED_WORKDAY)
    _accept(store, ACCEPTED_LEVER)
    _accept(store, ACCEPTED_SITEMAP)
    registry = LiveRegistry(_example_registry(tmp_path), store, lambda: SECRET).current()
    registry_hosts = registry.permitted_hosts | {
        host for entry in registry.employers for host in employer_hosts(entry)
    }
    driver, launches = _production_driver()

    assert ACCEPTED_WORKDAY.host in registry_hosts and ACCEPTED_SITEMAP_HOST in registry_hosts
    for host in sorted(registry_hosts):  # independence: the code patterns alone decide
        assert _driver_admits(driver, f"https://{host}/apply") == (
            form_host_verdict("https", host, None).admitted
        ), host
    # A Workday tenant is admitted only because the pattern admits every tenant ...
    assert _driver_admits(driver, f"https://{ACCEPTED_WORKDAY.host}/x")
    assert _driver_admits(driver, "https://never-declared.wd5.myworkdayjobs.com/x")
    # ... while every sitemap host, from the file or accepted in the app, is refused.
    sitemap_hosts = {
        urlsplit(sitemap).hostname for entry in registry.employers for sitemap in entry.sitemaps
    }
    assert {"careers.thalesgroup.com", "careers.capgemini.com", ACCEPTED_SITEMAP_HOST} <= (
        sitemap_hosts
    )
    assert not any(_driver_admits(driver, f"https://{host}/x") for host in sitemap_hosts)
    assert not any(_driver_admits(driver, f"https://{host}/x") for host in ATS_API_HOSTS)
    assert all(form_host_verdict("https", host, None).admitted for host in launches)
    # The policy has no registry parameter, and the companion never reads the registry.
    policy = inspect.signature(launcher.start).parameters["host_policy"].default
    assert list(inspect.signature(policy).parameters) == ["scheme", "host", "port"]
    companion_source = "\n".join(
        path.read_text(encoding="utf-8") for path in Path("companion").rglob("*.py")
    )
    for name in ("registry_proposals", "employer_registry", "employer_declarations"):
        assert name not in companion_source  # the driver's policy never reads them
    assert "propulse.domain.employers" not in companion_source


# ----------------------------------------------- the form driver's allowlist (story 6.2, AD-5)

FORM_WORKDAY_SAMPLES = (
    "acme.wd5.myworkdayjobs.com",
    "fabrikam-group.wd103.myworkdayjobs.com",
    "wd3.myworkdaysite.com",
)
FORM_LOOK_ALIKES = (
    "boards.greenhouse.io.evil.example",
    "evilgreenhouse.io",
    "jobs-lever.co",
    "x.wd5.myworkdayjobs.com.example",
    "wd5.myworkdayjobs.com",
    "greenhouse.io",
    "www.greenhouse.io",
    "lever.co",
    "www.lever.co",
    "www.ashbyhq.com",
    "www.smartrecruiters.com",
    "api.smartrecruiters.com",
    "www.myworkday.com",
    "join.com",
    "acme.jobs.personio.de",
    "careers.example.com",
)


class _CountingLauncher:
    """The launcher seam: it records the host of every launch it is asked for, and fails it."""

    def __init__(self) -> None:
        self.launches: list[str] = []
        self.pending = ""

    def __call__(self) -> Any:  # noqa: ANN401 - Playwright's context manager
        self.launches.append(self.pending)
        raise RuntimeError("no browser in the contract test")


def _production_driver() -> tuple[Any, list[str]]:
    """The form driver exactly as ``launcher.start`` builds it, on a launcher that never opens."""
    from companion import launcher  # noqa: PLC0415
    from companion.driver import DriverStop  # noqa: PLC0415

    counting = _CountingLauncher()
    policy = inspect.signature(launcher.start).parameters["host_policy"].default
    driver = launcher._form_driver(
        {launcher.BROWSER_CHANNEL_VAR: "chrome"},
        policy,
        lambda channel: counting,
        DriverStop(),
        Path("unused-upload-root"),
    )
    driver._counting = counting  # type: ignore[attr-defined]
    return driver, counting.launches


def _driver_admits(driver: Any, url: str) -> bool:  # noqa: ANN401
    """Whether the driver asked for a window for ``url`` (a refusal never launches)."""
    counting = driver._counting
    counting.pending = urlsplit(url).hostname or ""
    before = len(counting.launches)
    status = driver.read_form(FormRequest(url=url)).status
    launched = len(counting.launches) > before
    assert launched == (status is DriverStatus.DRIVER_UNAVAILABLE), (url, status)
    return launched


def test_the_form_drivers_runtime_hosts_are_exactly_the_declared_form_hosts() -> None:
    from propulse.domain.form_hosts import FORM_HOSTS  # noqa: PLC0415

    driver, _ = _production_driver()
    candidates = (*FORM_HOSTS, *FORM_WORKDAY_SAMPLES, *FORM_LOOK_ALIKES, *ATS_API_HOSTS)

    admitted = {host for host in candidates if _driver_admits(driver, f"https://{host}/apply")}

    assert admitted == set(FORM_HOSTS) | set(FORM_WORKDAY_SAMPLES)
    for host in (*FORM_HOSTS, *FORM_WORKDAY_SAMPLES):
        assert _driver_admits(driver, f"https://{host}:443/apply")
        assert not _driver_admits(driver, f"http://{host}/apply")
        assert not _driver_admits(driver, f"https://{host}:8443/apply")


def test_every_job_board_is_refused_by_name_and_opens_no_window() -> None:
    driver, launches = _production_driver()
    hosts = [
        *((domain, domain) for domain in JOB_BOARD_DOMAINS),
        *((f"jobs.{domain}", domain) for domain in JOB_BOARD_DOMAINS),
        ("indeed.com.au", "indeed.com.au"),
        ("www.stepstone.de", "stepstone.de"),
        ("glassdoor.co.uk", "glassdoor.co.uk"),
    ]

    for host, board in hosts:
        url = f"https://{host}/jobs/1"
        form = driver.read_form(FormRequest(url=url))
        result = driver.fill_form(FillPlan(url=url))
        assert (form.status, form.refused_as) == (DriverStatus.JOB_BOARD_REFUSED, board), host
        assert (result.status, result.refused_as) == (DriverStatus.JOB_BOARD_REFUSED, board)

    assert launches == []


# --------------------------------------------- a pasted apply URL proposes its employer (8.6b)

PASTED_HOST = "fabrikam.wd3.myworkdayjobs.com"
PASTED_URL = f"https://{PASTED_HOST}/en-US/Fabrikam_Careers/job/Paris/AI-Architect_R42"
PASTED_JSON = f"https://{PASTED_HOST}/wday/cxs/fabrikam/Fabrikam_Careers/job/Paris/AI-Architect_R42"


def test_a_pasted_undeclared_url_reaches_its_host_only_after_acceptance(tmp_path: Path) -> None:
    from propulse.domain.offers import LINKEDIN_SOURCE, RawOffer  # noqa: PLC0415
    from propulse.pipeline.manual_offer import ManualOfferService  # noqa: PLC0415
    from propulse.pipeline.posting_url import PostingUrlReader  # noqa: PLC0415
    from propulse.pipeline.url_proposals import UrlProposals  # noqa: PLC0415
    from propulse.ports.errors import ApplyUrlUndeclared  # noqa: PLC0415
    from tests.fixtures.offers import MemoryOffers  # noqa: PLC0415
    from tests.fixtures.resolution import MemoryCareersHealth  # noqa: PLC0415

    seen: list[httpx.Request] = []

    def site(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        detail = {"jobPostingInfo": {"jobDescription": "<p>Design AI platforms.</p>"}}
        return httpx.Response(200, json=detail)

    file = _example_registry(tmp_path)
    store = MemoryEmployerRegistry()
    live = LiveRegistry(file, store, lambda: SECRET)
    careers = HttpCareersFetcher(
        live.current,
        load_careers_config(),
        careers_cache_dir(tmp_path / "data"),
        version="0.1.0",
        transport=httpx.MockTransport(site),
        pause=lambda seconds: None,
    )
    reader = PostingUrlReader(live.current, careers, read_posting)
    offers = MemoryOffers()
    offer = offers.add(
        RawOffer(
            source=LINKEDIN_SOURCE,
            native_id="42",
            title="AI Architect",
            company="Fabrikam",
            location="Paris",
            listing_url="https://www.linkedin.com/jobs/view/42",
            snippet="AI Architect · Paris",
        ),
        hydration="snippet_only",
        description=None,
    ).offer
    manual = ManualOfferService(offers, read_url=reader.read)
    urls = UrlProposals(
        store,
        live.merged,
        live.strict,
        manual.get,
        secret=lambda: SECRET,
        health=MemoryCareersHealth(),
        read=lambda offer_id, entry, url, hook: reader.read_entry(
            offer_id, entry, url, before=hook
        ),
        hydrate=manual.hydrate_read,
        invalidate=live.invalidate,
    )

    # Pasted, proposed, previewed: zero requests to anything, the host not in the set.
    with pytest.raises(ApplyUrlUndeclared):
        manual.hydrate(offer.id, text="", apply_url=PASTED_URL)
    view = urls.preview(offer.id, PASTED_URL)
    assert (view.host, view.tenant, view.site) == (PASTED_HOST, "fabrikam", "Fabrikam_Careers")
    assert seen == []
    assert PASTED_HOST not in careers.permitted_hosts()

    # Accepted: the declaration row exists, the host joins the set for its own read.
    done = urls.accept(offer.id, PASTED_URL)

    assert done.confirmed is not None
    assert PASTED_HOST in careers.permitted_hosts()
    assert careers.permitted_hosts() == file.permitted_hosts | {PASTED_HOST}
    assert [(r.method, r.url.host, r.url.path) for r in seen] == [
        ("GET", PASTED_HOST, "/robots.txt"),
        ("GET", PASTED_HOST, urlsplit(PASTED_JSON).path),
    ]
    for request in seen:
        assert request.url.scheme == "https"
        assert "Cookie" not in request.headers
        assert "Authorization" not in request.headers
