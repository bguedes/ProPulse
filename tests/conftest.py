"""Isolation for every test suite: the inference probe never reaches the network.

The inference probe runs before the CV check (story 2.8), so its default transport refuses every
connection: a test, unit or integration, that does not inject its own probe or transport sees
the local servers down at once, and no request leaves the machine.
"""

import httpx
import pytest

from propulse.adapters.llm import probe as probe_module


def _refuse(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("no network in tests", request=request)


@pytest.fixture(autouse=True)
def no_probe_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Give the inference probe a default transport that refuses every connection."""
    defaults = dict(probe_module.probe_inference.__kwdefaults__ or {})
    defaults["transport"] = httpx.MockTransport(_refuse)
    monkeypatch.setattr(probe_module.probe_inference, "__kwdefaults__", defaults)
