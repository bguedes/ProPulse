"""``GET`` and ``PUT /api/settings/ui``: the colour mode, behind the gate (story 2.5)."""

import json
from collections.abc import Iterator, Mapping
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import JsonValue

from propulse import observability
from propulse.api.app import create_app
from propulse.api.settings import read_welcomed
from propulse.domain.preconditions import CheckOutcome
from propulse.ports.errors import StoreError, StoreUnavailable
from tests.fixtures.cv.fakes import RecordingSink
from tests.unit.api.support import report_of

PATH = "/api/settings/ui"
APP = {"X-ProPulse-Client": "app"}
SAME_ORIGIN = {**APP, "Sec-Fetch-Site": "same-origin"}


GREEN = report_of(CheckOutcome.PASS)
RED = report_of(CheckOutcome.FAIL)


class MemorySettings:
    """An in-memory settings repository; ``fail`` makes every call raise."""

    def __init__(self, documents: dict[str, JsonValue] | None = None) -> None:
        self.documents: dict[str, JsonValue] = {} if documents is None else dict(documents)
        self.writes: list[tuple[str, JsonValue]] = []
        self.fail: StoreError | None = None

    def read(self, key: str) -> JsonValue | None:
        if self.fail is not None:
            raise self.fail
        return self.documents.get(key)

    def write(self, key: str, value: JsonValue) -> None:
        if self.fail is not None:
            raise self.fail
        self.writes.append((key, value))
        self.documents[key] = value

    def update(
        self, key: str, patch: Mapping[str, JsonValue]
    ) -> tuple[JsonValue | None, dict[str, JsonValue]]:
        previous = self.read(key)
        base = previous if isinstance(previous, dict) else {}
        merged: dict[str, JsonValue] = {**base, **patch}
        self.write(key, merged)
        return previous, merged


@pytest.fixture(autouse=True)
def sink() -> Iterator[RecordingSink]:
    recording = RecordingSink()
    observability.configure(recording)
    yield recording
    observability.configure(None)


@pytest.fixture
def store() -> MemorySettings:
    return MemorySettings()


@pytest.fixture
def client(store: MemorySettings) -> Iterator[TestClient]:
    with TestClient(create_app(lambda: GREEN, settings=store, ttl=0)) as built:
        yield built


def _error(response: Any) -> dict[str, str]:  # noqa: ANN401 - an httpx response
    body = response.json()
    assert set(body) == {"ok", "data", "error", "meta"}
    assert body["ok"] is False
    assert body["data"] is None
    error: dict[str, str] = body["error"]
    return error


def test_the_theme_is_null_before_any_pick(client: TestClient) -> None:
    response = client.get(PATH)

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {"ok": True, "data": {"theme": None}, "error": None, "meta": {}}


@pytest.mark.parametrize("theme", ["daylight", "lamplight"])
def test_a_stored_theme_is_read(store: MemorySettings, client: TestClient, theme: str) -> None:
    store.documents["ui"] = {"theme": theme}

    assert client.get(PATH).json()["data"] == {"theme": theme}


@pytest.mark.parametrize("theme", ["daylight", "lamplight"])
def test_a_pick_is_stored_and_answered(
    store: MemorySettings, client: TestClient, sink: RecordingSink, theme: str
) -> None:
    response = client.put(PATH, json={"theme": theme}, headers=SAME_ORIGIN)

    assert response.status_code == 200
    assert response.json() == {"ok": True, "data": {"theme": theme}, "error": None, "meta": {}}
    assert store.writes == [("ui", {"theme": theme})]
    assert client.get(PATH).json()["data"] == {"theme": theme}
    [entry] = sink.by_event("settings.changed")
    assert entry.actor == "bruno"
    assert entry.component.value == "api"
    assert entry.payload == {"key": "ui", "theme": theme}


def test_re_picking_the_stored_theme_records_nothing(
    store: MemorySettings, client: TestClient, sink: RecordingSink
) -> None:
    store.documents["ui"] = {"theme": "lamplight"}

    response = client.put(PATH, json={"theme": "lamplight"}, headers=APP)

    assert response.status_code == 200
    assert response.json()["data"] == {"theme": "lamplight"}
    assert sink.by_event("settings.changed") == []


@pytest.mark.parametrize("document", [[1], "daylight", 3, None])
def test_a_non_object_document_is_replaced_by_a_pick(
    store: MemorySettings, client: TestClient, sink: RecordingSink, document: JsonValue
) -> None:
    store.documents["ui"] = document

    response = client.put(PATH, json={"theme": "lamplight"}, headers=APP)

    assert response.status_code == 200
    assert store.documents["ui"] == {"theme": "lamplight"}
    assert client.get(PATH).json()["data"] == {"theme": "lamplight"}
    assert len(sink.by_event("settings.changed")) == 1


def test_a_pick_without_sec_fetch_site_is_accepted(client: TestClient) -> None:
    assert client.put(PATH, json={"theme": "lamplight"}, headers=APP).status_code == 200


def test_a_pick_keeps_the_other_ui_keys(store: MemorySettings, client: TestClient) -> None:
    store.documents["ui"] = {"theme": "daylight", "later": [1]}

    client.put(PATH, json={"theme": "lamplight"}, headers=APP)

    assert store.documents["ui"] == {"theme": "lamplight", "later": [1]}


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"X-ProPulse-Client": "cli"},
        {"X-ProPulse-Client": "page"},
        {"X-ProPulse-Client": "APP"},
    ],
)
def test_a_pick_without_the_app_header_is_refused(
    store: MemorySettings, client: TestClient, sink: RecordingSink, headers: dict[str, str]
) -> None:
    response = client.put(PATH, json={"theme": "lamplight"}, headers=headers)

    assert response.status_code == 403
    error = _error(response)
    assert error["code"] == "forbidden"
    assert "X-ProPulse-Client: app" in error["message"]
    assert store.writes == []
    assert sink.by_event("settings.changed") == []


def test_a_same_origin_pick_without_the_client_header_is_refused(
    store: MemorySettings, client: TestClient
) -> None:
    response = client.put(
        PATH, json={"theme": "lamplight"}, headers={"Sec-Fetch-Site": "same-origin"}
    )

    assert response.status_code == 403
    assert _error(response)["code"] == "forbidden"
    assert store.writes == []


@pytest.mark.parametrize("site", ["cross-site", "same-site", "none"])
def test_a_pick_from_another_site_is_refused(
    store: MemorySettings, client: TestClient, site: str
) -> None:
    response = client.put(
        PATH, json={"theme": "lamplight"}, headers={**APP, "Sec-Fetch-Site": site}
    )

    assert response.status_code == 403
    assert _error(response)["code"] == "forbidden"
    assert store.writes == []


@pytest.mark.parametrize(
    "body",
    [
        b'{"theme": "sepia"}',
        b'{"theme": null}',
        b'{"theme": "LAMPLIGHT"}',
        b'{"theme": 1}',
        b"{}",
        b'{"theme": "daylight", "extra": true}',
        b'["daylight"]',
        b'"daylight"',
        b"not json",
        b"",
        b'{"theme": "' + b"d" * 2_000 + b'"}',
    ],
)
def test_a_bad_pick_is_422_and_nothing_is_stored(
    store: MemorySettings, client: TestClient, sink: RecordingSink, body: bytes
) -> None:
    response = client.put(PATH, content=body, headers={**APP, "Content-Type": "application/json"})

    assert response.status_code == 422
    error = _error(response)
    assert error["code"] == "invalid_input"
    assert "sepia" not in error["message"]
    assert store.writes == []
    assert sink.by_event("settings.changed") == []


@pytest.mark.parametrize("failure", [StoreUnavailable("disk"), StoreError("secret detail")])
def test_a_store_failure_is_a_500_envelope_without_its_message(
    store: MemorySettings, client: TestClient, sink: RecordingSink, failure: StoreError
) -> None:
    store.fail = failure

    for response in (client.get(PATH), client.put(PATH, json={"theme": "daylight"}, headers=APP)):
        assert response.status_code == 500
        error = _error(response)
        assert error["code"] == "store_unavailable"
        assert "secret detail" not in error["message"]
    assert sink.by_event("settings.changed") == []


@pytest.mark.parametrize("document", [{"theme": "sepia"}, ["daylight"], "daylight"])
def test_an_invalid_stored_document_is_a_500(
    store: MemorySettings, client: TestClient, document: JsonValue
) -> None:
    store.documents["ui"] = document

    response = client.get(PATH)

    assert response.status_code == 500
    assert _error(response)["code"] == "store_unavailable"


def test_the_routes_are_gated(store: MemorySettings) -> None:
    with TestClient(create_app(lambda: RED, settings=store, ttl=0)) as client:
        assert client.get(PATH).status_code == 503
        response = client.put(PATH, json={"theme": "daylight"}, headers=APP)

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "preconditions_failed"
    assert store.writes == []


def test_there_is_no_cors(client: TestClient) -> None:
    response = client.options(
        PATH,
        headers={"Origin": "https://example.com", "Access-Control-Request-Method": "PUT"},
    )

    assert "access-control-allow-origin" not in response.headers
    assert (
        "access-control-allow-origin"
        not in client.get(PATH, headers={"Origin": "https://example.com"}).headers
    )


def test_the_schema_types_both_routes() -> None:
    app = create_app(lambda: GREEN, settings=MemorySettings())
    schema = app.openapi()
    route = schema["paths"][PATH]
    schemas = schema["components"]["schemas"]

    ok = "#/components/schemas/"
    assert route["get"]["responses"]["200"]["content"]["application/json"]["schema"] == {
        "$ref": f"{ok}UiSettingsEnvelope"
    }
    assert route["put"]["responses"]["200"]["content"]["application/json"]["schema"] == {
        "$ref": f"{ok}ThemeChoiceEnvelope"
    }
    assert route["put"]["requestBody"]["content"]["application/json"]["schema"] == {
        "$ref": f"{ok}ThemeChoice"
    }
    for status in ("403", "422", "500"):
        assert route["put"]["responses"][status]["content"]["application/json"]["schema"] == {
            "$ref": f"{ok}ErrorEnvelope"
        }
    assert schemas["Theme"]["enum"] == ["daylight", "lamplight"]
    assert schemas["UiSettings"]["required"] == ["theme"]
    assert schemas["ThemeChoice"]["additionalProperties"] is False
    assert json.dumps(schema)  # serialisable, as the export writes it


# --------------------------------------------------------------------------- the welcome flag

WELCOMED = "/api/settings/ui/welcomed"


def test_the_welcome_flag_is_merged_into_the_ui_document(
    store: MemorySettings, client: TestClient, sink: RecordingSink
) -> None:
    store.documents["ui"] = {"theme": "lamplight"}

    response = client.put(WELCOMED, headers=SAME_ORIGIN)

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {"ok": True, "data": {"welcomed": True}, "error": None, "meta": {}}
    assert store.documents["ui"] == {"theme": "lamplight", "welcomed": True}
    assert client.get(PATH).json()["data"] == {"theme": "lamplight"}
    [entry] = sink.by_event("settings.changed")
    assert entry.payload == {"key": "ui", "welcomed": True}


def test_welcoming_twice_records_once(
    store: MemorySettings, client: TestClient, sink: RecordingSink
) -> None:
    for _ in range(2):
        assert client.put(WELCOMED, headers=APP).status_code == 200

    assert store.documents["ui"] == {"welcomed": True}
    assert len(sink.by_event("settings.changed")) == 1


@pytest.mark.parametrize(
    "headers",
    [{}, {"X-ProPulse-Client": "cli"}, {**APP, "Sec-Fetch-Site": "cross-site"}],
)
def test_the_welcome_flag_is_refused_without_the_app_or_from_another_site(
    store: MemorySettings, client: TestClient, headers: dict[str, str]
) -> None:
    response = client.put(WELCOMED, headers=headers)

    assert response.status_code == 403
    assert _error(response)["code"] == "forbidden"
    assert store.writes == []


def test_a_welcome_store_failure_is_a_500_without_its_message(
    store: MemorySettings, client: TestClient
) -> None:
    store.fail = StoreError("secret detail")

    response = client.put(WELCOMED, headers=APP)

    assert response.status_code == 500
    assert _error(response)["code"] == "store_unavailable"
    assert "secret detail" not in response.text


def test_the_welcome_flag_is_gated(store: MemorySettings) -> None:
    with TestClient(create_app(lambda: RED, settings=store, ttl=0)) as client:
        response = client.put(WELCOMED, headers=APP)

    assert response.json()["error"]["code"] == "preconditions_failed"
    assert store.writes == []


@pytest.mark.parametrize(
    ("document", "welcomed"),
    [(None, False), ({}, False), ({"welcomed": True}, True), ({"welcomed": "yes"}, False)],
)
def test_read_welcomed_is_true_only_for_true(document: JsonValue, welcomed: bool) -> None:
    store = MemorySettings({} if document is None else {"ui": document})

    assert read_welcomed(store) is welcomed


def test_the_schema_types_the_welcome_route() -> None:
    schema = create_app(lambda: GREEN, settings=MemorySettings()).openapi()
    route = schema["paths"][WELCOMED]["put"]

    assert route["responses"]["200"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/WelcomedEnvelope"
    }
    assert "requestBody" not in route
