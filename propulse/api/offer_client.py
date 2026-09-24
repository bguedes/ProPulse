"""The HTTP client the ``offer`` command uses to reach the serving app's Offer endpoints (AD-13).

The serving process is the only writer, so ``python -m propulse.main offer ...``, run inside
the container, never opens the store: it calls the endpoints of :mod:`propulse.api.offers` over
``http://127.0.0.1:8000`` and parses the envelope into :class:`OfferDTO` models.
"""

from collections.abc import Callable
from typing import Any, Final, NoReturn
from uuid import UUID

import httpx
from pydantic import TypeAdapter, ValidationError

from propulse.api.cv import CLIENT_HEADER, CLIENT_VALUE
from propulse.api.cv_client import BAD_RESPONSE, CONNECT_TIMEOUT_SECONDS, TIMED_OUT, UNREACHABLE
from propulse.api.offers import OFFER_PATH, OFFERS_PATH
from propulse.api.server import APP_URL
from propulse.domain.offers import OfferDTO

READ_TIMEOUT_SECONDS: Final = 60.0
_UNREACHABLE_MESSAGE: Final = (
    f"ProPulse did not answer on {APP_URL}: start it with `uv run python -m companion start`"
)
_TIMEOUT_MESSAGE: Final = "ProPulse did not answer in time: check the app's output, then retry"
_BAD_RESPONSE_MESSAGE: Final = "ProPulse answered with something that is not a valid envelope"
_OFFERS: Final = TypeAdapter(list[OfferDTO])


class OfferApiError(Exception):
    """The app refused the request, or could not be reached.

    Attributes:
        code: The envelope's error code, ``app_unreachable``, ``app_timeout`` or
            ``bad_response``.
        message: The displayable message.
    """

    def __init__(self, code: str, message: str) -> None:
        """Build the error from the envelope's fields."""
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


class OfferClient:
    """Calls the three Offer endpoints and returns validated DTOs."""

    def __init__(self, client: httpx.Client | None = None) -> None:
        """Bind the client.

        Args:
            client: The HTTP client; one on ``APP_URL`` by default, a test client in tests.
        """
        if client is None:
            timeout = httpx.Timeout(CONNECT_TIMEOUT_SECONDS, read=READ_TIMEOUT_SECONDS)
            client = httpx.Client(base_url=APP_URL, timeout=timeout)
        self._client = client

    def close(self) -> None:
        """Release the connections."""
        self._client.close()

    def add(
        self, *, url: str, title: str, company: str, location: str | None, text: str
    ) -> tuple[OfferDTO, bool]:
        """``POST /api/offers``.

        Returns:
            The Offer now stored, and whether it was created.
        """
        body = {"url": url, "title": title, "company": company, "location": location, "text": text}
        data = self._call("POST", OFFERS_PATH, body=body)
        if not isinstance(data, dict) or not isinstance(data.get("created"), bool):
            raise OfferApiError(BAD_RESPONSE, _BAD_RESPONSE_MESSAGE)
        created: bool = data["created"]
        offer = self._parse(lambda: OfferDTO.model_validate(data.get("offer")))
        return offer, created

    def get(self, ref: UUID | int) -> OfferDTO:
        """``GET /api/offers/{ref}``, ``ref`` a number or a UUID."""
        data = self._call("GET", OFFER_PATH.format(ref=ref))
        return self._parse(lambda: OfferDTO.model_validate(data))

    def list(self) -> list[OfferDTO]:
        """``GET /api/offers``."""
        data = self._call("GET", OFFERS_PATH)
        return self._parse(lambda: _OFFERS.validate_python(data))

    def _call(self, method: str, path: str, *, body: dict[str, Any] | None = None) -> object:
        """Send one request and return the envelope's ``data``.

        Raises:
            OfferApiError: The app is unreachable, answered no envelope, or answered an error.
        """
        try:
            response = self._client.request(
                method, path, json=body, headers={CLIENT_HEADER: CLIENT_VALUE}
            )
        except httpx.TimeoutException as err:
            raise OfferApiError(TIMED_OUT, _TIMEOUT_MESSAGE) from err
        except httpx.HTTPError as err:
            raise OfferApiError(UNREACHABLE, _UNREACHABLE_MESSAGE) from err
        try:
            envelope = response.json()
        except ValueError as err:
            raise OfferApiError(BAD_RESPONSE, _BAD_RESPONSE_MESSAGE) from err
        if not isinstance(envelope, dict) or not isinstance(envelope.get("ok"), bool):
            raise OfferApiError(BAD_RESPONSE, _BAD_RESPONSE_MESSAGE)
        if envelope["ok"]:
            return envelope.get("data")
        _raise_error(envelope.get("error"))

    @staticmethod
    def _parse[T](build: Callable[[], T]) -> T:
        try:
            return build()
        except ValidationError as err:
            raise OfferApiError(BAD_RESPONSE, _BAD_RESPONSE_MESSAGE) from err


def _raise_error(error: object) -> NoReturn:
    """Raise the envelope's error as an :class:`OfferApiError`."""
    if not isinstance(error, dict):
        raise OfferApiError(BAD_RESPONSE, _BAD_RESPONSE_MESSAGE)
    raise OfferApiError(str(error.get("code", BAD_RESPONSE)), str(error.get("message", "")))
