"""The HTTP clients of the ``offer`` and ``criteria`` commands, on the serving app (AD-13).

``offer adapt`` starts a generation job through :mod:`propulse.api.jobs` (story 3.7), then
follows it: :meth:`OfferClient.follow` reads the job's snapshot every :data:`FOLLOW_POLL_S`
seconds, each request with the normal read timeout, until the job is finished or a deadline
passes. A read that times out or finds the app unreachable is retried up to
:data:`FOLLOW_RETRIES` times. The synchronous
route of :mod:`propulse.api.package` keeps its client, :meth:`OfferClient.adapt`.

The serving process is the only writer, so ``python -m propulse.main offer ...``, run inside
the container, never opens the store: it calls the endpoints of :mod:`propulse.api.offers` over
``http://127.0.0.1:8000`` and parses the envelope into :class:`OfferDTO` models.
"""

import builtins
import math
import time
from collections.abc import Callable, Iterable
from typing import Any, Final, NamedTuple, NoReturn
from uuid import UUID

import httpx
from pydantic import BaseModel, ConfigDict, StrictBool, TypeAdapter, ValidationError

from propulse.api.common import CLIENT_HEADER, CLIENT_VALUE
from propulse.api.criteria import CRITERIA_PATH, UNCHANGED_META
from propulse.api.cv_client import BAD_RESPONSE, CONNECT_TIMEOUT_SECONDS, TIMED_OUT, UNREACHABLE
from propulse.api.ensemble import ENSEMBLE_PATH, LATEST_PATH, EnsembleRunView
from propulse.api.hidden_offers import CHROME_HIDDEN_META, UNHIDE_PATH
from propulse.api.jobs import GENERATE_PATH, JOB_PATH, JobView
from propulse.api.offers import HYDRATE_PATH, OFFER_PATH, OFFERS_PATH, SCORE_PATH
from propulse.api.package import ADAPT_PATH
from propulse.api.server import APP_URL
from propulse.config.models import ImportBudgetError
from propulse.domain.jobs import JobEvent, JobStarted, JobStatus
from propulse.domain.offers import Hydration, OfferDTO
from propulse.domain.scoring import CriteriaVersion
from propulse.pipeline.offer_scoring import CriteriaStored

READ_TIMEOUT_SECONDS: Final = 60.0
SCORE_MARGIN_SECONDS: Final = 60.0
"""What scoring may need beyond one gateway call: waiting for the worker's current Offer."""
MAX_SCORE_READ_TIMEOUT_SECONDS: Final = 6 * 60 * 60.0
ADAPT_MARGIN_SECONDS: Final = 60.0
"""What adapting may need beyond its gateway calls: the stores and the comparator."""
ADAPT_ATTEMPTS: Final = 3
"""The adaptation stage's attempts per run (``propulse.pipeline.stages.adapt.MAX_ATTEMPTS``)."""
ADAPT_RUNS: Final = 2
"""A request's own run, and the one it may wait behind."""
MAX_ADAPT_READ_TIMEOUT_SECONDS: Final = 6 * 60 * 60.0
ENSEMBLE_MARGIN_SECONDS: Final = 60.0
"""What the Ensemble may need beyond its slowest node: reading the inputs and the prompts."""
FOLLOW_POLL_S: Final = 1.0
"""How often ``offer adapt`` reads its job's snapshot, in seconds."""
FOLLOW_RETRIES: Final = 3
"""How many times one failed read of a followed job is retried, when it timed out or found the
app unreachable."""
FOLLOW_TIMEOUT: Final = "follow_timeout"
_FOLLOW_TIMEOUT_MESSAGE: Final = "the job did not finish before the adaptation's deadline"
_RETRIED: Final = frozenset({TIMED_OUT, UNREACHABLE})
_UNREACHABLE_MESSAGE: Final = (
    f"ProPulse did not answer on {APP_URL}: start it with `uv run python -m companion start`"
)
_TIMEOUT_MESSAGE: Final = "ProPulse did not answer in time: check the app's output, then retry"
_BAD_RESPONSE_MESSAGE: Final = "ProPulse answered with something that is not a valid envelope"
_OFFERS: Final = TypeAdapter(list[OfferDTO])


def score_read_timeout(call_budget_s: float) -> float:
    """The read timeout of ``POST .../score``: two gateway calls (the worker's, then this one).

    Returns:
        ``2 × call_budget_s + 60``, in seconds, at most six hours.

    Raises:
        ImportBudgetError: The timeout is not a positive finite number.
    """
    timeout = 2 * call_budget_s + SCORE_MARGIN_SECONDS
    if not (math.isfinite(timeout) and timeout > 0):
        raise ImportBudgetError(
            "the scoring read timeout is not a positive finite number of seconds: lower "
            "timeout_s or max_retries for SCORER in models.toml"
        )
    return min(timeout, MAX_SCORE_READ_TIMEOUT_SECONDS)


def ensemble_read_timeout(node_budgets_s: Iterable[float]) -> float:
    """The read timeout of ``POST .../ensemble``: the slowest node's timeout, plus a margin.

    The nodes run at once, each stopped at its own timeout, so the run lasts at most the
    longest of them.

    Returns:
        ``max(node_budgets_s) + 60``, in seconds, at most six hours.

    Raises:
        ImportBudgetError: The timeout is not a positive finite number.
    """
    timeout = max(node_budgets_s, default=0.0) + ENSEMBLE_MARGIN_SECONDS
    if not (math.isfinite(timeout) and timeout > ENSEMBLE_MARGIN_SECONDS):
        raise ImportBudgetError(
            "the Ensemble read timeout is not a positive finite number of seconds: lower "
            "timeout_s or max_retries for ENSEMBLE_ATS, ENSEMBLE_RECRUITER, ENSEMBLE_BALANCED, "
            "CLAIM_EXTRACTOR or JUDGE in models.toml"
        )
    return min(timeout, MAX_ADAPT_READ_TIMEOUT_SECONDS)


def adapt_read_timeout(adapter_budget_s: float, extractor_budget_s: float) -> float:
    """The read timeout of ``POST .../adapt``: every attempt of two runs, plus a margin.

    One run makes up to three attempts, each a ``CV_ADAPTER`` call then a ``CLAIM_EXTRACTOR``
    call, and the stage runs one adaptation at a time, so a request may wait behind another
    one's run before making its own.

    Returns:
        ``3 × (adapter_budget_s + extractor_budget_s) × 2 + 60``, in seconds, at most six
        hours.

    Raises:
        ImportBudgetError: The timeout is not a positive finite number.
    """
    per_run = ADAPT_ATTEMPTS * (adapter_budget_s + extractor_budget_s)
    timeout = ADAPT_RUNS * per_run + ADAPT_MARGIN_SECONDS
    if not (math.isfinite(timeout) and timeout > 0):
        raise ImportBudgetError(
            "the adaptation read timeout is not a positive finite number of seconds: lower "
            "timeout_s or max_retries for CV_ADAPTER or CLAIM_EXTRACTOR in models.toml"
        )
    return min(timeout, MAX_ADAPT_READ_TIMEOUT_SECONDS)


class Adapted(BaseModel):
    """What ``POST /api/offers/{ref}/adapt`` answers.

    Attributes:
        status: ``ok``.
        cache_hit: The stored adaptation was returned without a model call.
        run_key: The run's key.
        display_no: The Offer's number.
        url: The package page.
        tone_flags: How many tone violations the stored CV carries; 0 when it is clean.
        keyword_flags: How many matched keywords its opening lacks; 0 when none.
    """

    model_config = ConfigDict(frozen=True)

    status: str
    cache_hit: bool
    run_key: str | None
    display_no: int
    url: str
    tone_flags: int = 0
    keyword_flags: int = 0


class Hydrated(BaseModel):
    """What ``POST /api/offers/{ref}/hydrate`` answers.

    Attributes:
        previous_hydration: The Offer's hydration before.
        application_created: Whether this first hydration created its Application.
        offer: The Offer as now stored.
    """

    model_config = ConfigDict(frozen=True)

    previous_hydration: Hydration
    application_created: StrictBool
    offer: OfferDTO


class Added(BaseModel):
    """What ``POST /api/offers`` answers.

    Attributes:
        offer: The Offer now stored.
        created: Whether it was created.
        hydrated: Whether an existing ``snippet_only`` Offer took the text.
    """

    model_config = ConfigDict(frozen=True)

    offer: OfferDTO
    created: StrictBool
    hydrated: StrictBool = False


type Pause = Callable[[float], None]
type Clock = Callable[[], float]
type OnEvent = Callable[[JobEvent], None]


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


class Listing(NamedTuple):
    """A ``GET /api/offers`` answer: the Offers and the two counts of those left out.

    Attributes:
        offers: The Offers listed.
        hidden: ``meta.hidden``: below the threshold or in a language Bruno does not work in.
        chrome_hidden: ``meta.chrome_hidden``: hidden as digest chrome (quick fix QF-1).
    """

    offers: list[OfferDTO]
    hidden: int
    chrome_hidden: int


class OfferClient:
    """Calls the Offer and criteria endpoints and returns validated DTOs."""

    def __init__(
        self,
        client: httpx.Client | None = None,
        *,
        pause: Pause = time.sleep,
        clock: Clock = time.monotonic,
    ) -> None:
        """Bind the client.

        Args:
            client: The HTTP client; one on ``APP_URL`` by default, a test client in tests.
            pause: Waits between two reads of a followed job, in seconds.
            clock: A monotonic clock, in seconds, for a followed job's deadline.
        """
        if client is None:
            timeout = httpx.Timeout(CONNECT_TIMEOUT_SECONDS, read=READ_TIMEOUT_SECONDS)
            client = httpx.Client(base_url=APP_URL, timeout=timeout)
        self._client = client
        self._pause = pause
        self._clock = clock

    def close(self) -> None:
        """Release the connections."""
        self._client.close()

    def add(self, *, url: str, title: str, company: str, location: str | None, text: str) -> Added:
        """``POST /api/offers``.

        Returns:
            The Offer now stored, whether it was created, and whether it was hydrated.
        """
        body = {"url": url, "title": title, "company": company, "location": location, "text": text}
        data = self._call("POST", OFFERS_PATH, body=body)
        return self._parse(lambda: Added.model_validate(data))

    def hydrate(self, ref: UUID | int, *, text: str, apply_url: str | None) -> Hydrated:
        """``POST /api/offers/{ref}/hydrate``, ``ref`` a number or a UUID."""
        body = {"text": text, "apply_url": apply_url}
        data = self._call("POST", HYDRATE_PATH.format(ref=ref), body=body)
        return self._parse(lambda: Hydrated.model_validate(data))

    def get(self, ref: UUID | int) -> OfferDTO:
        """``GET /api/offers/{ref}``, ``ref`` a number or a UUID."""
        data = self._call("GET", OFFER_PATH.format(ref=ref))
        return self._parse(lambda: OfferDTO.model_validate(data))

    def list(self, *, include_all: bool = False) -> list[OfferDTO]:
        """``GET /api/offers``, with ``?all=true`` when ``include_all``."""
        return self.queue(include_all=include_all)[0]

    def queue(self, *, include_all: bool = False) -> tuple[builtins.list[OfferDTO], int]:
        """``GET /api/offers``: the Offers, and ``meta.hidden`` (0 when absent)."""
        listed = self.listing(include_all=include_all)
        return listed.offers, listed.hidden

    def listing(self, *, include_all: bool = False, hidden: bool = False) -> Listing:
        """``GET /api/offers`` (``?all=true``, or ``?hidden=true``), with both meta counts."""
        query = "?hidden=true" if hidden else "?all=true" if include_all else ""
        data, meta = self._envelope("GET", f"{OFFERS_PATH}{query}")
        found = meta if isinstance(meta, dict) else {}
        counts = (found.get("hidden", 0), found.get(CHROME_HIDDEN_META, 0))
        if any(not isinstance(n, int) or isinstance(n, bool) or n < 0 for n in counts):
            raise OfferApiError(BAD_RESPONSE, _BAD_RESPONSE_MESSAGE)
        offers = self._parse(lambda: _OFFERS.validate_python(data))
        return Listing(offers, counts[0], counts[1])

    def unhide(self, ref: UUID | int) -> OfferDTO:
        """``POST /api/offers/{ref}/unhide``: the Offer, shown again."""
        data = self._call("POST", UNHIDE_PATH.format(ref=ref))
        return self._parse(lambda: OfferDTO.model_validate(data))

    def score(
        self, ref: UUID | int, *, force: bool = False, read_timeout_s: float = READ_TIMEOUT_SECONDS
    ) -> tuple[OfferDTO, bool]:
        """``POST /api/offers/{ref}/score``, with ``?force=true`` when ``force``.

        Returns:
            The Offer as scored, and whether the stored result was returned.
        """
        path = SCORE_PATH.format(ref=ref) + ("?force=true" if force else "")
        data = self._call("POST", path, read_timeout_s=read_timeout_s)
        if not isinstance(data, dict) or not isinstance(data.get("cache_hit"), bool):
            raise OfferApiError(BAD_RESPONSE, _BAD_RESPONSE_MESSAGE)
        cache_hit: bool = data["cache_hit"]
        return self._parse(lambda: OfferDTO.model_validate(data.get("offer"))), cache_hit

    def adapt(
        self, ref: UUID | int, *, force: bool = False, read_timeout_s: float = READ_TIMEOUT_SECONDS
    ) -> Adapted:
        """``POST /api/offers/{ref}/adapt``, with ``?force=true`` when ``force``."""
        path = ADAPT_PATH.format(ref=ref) + ("?force=true" if force else "")
        data = self._call("POST", path, read_timeout_s=read_timeout_s)
        return self._parse(lambda: Adapted.model_validate(data))

    def ensemble(
        self,
        ref: UUID | int,
        *,
        force: bool = False,
        read_timeout_s: float = READ_TIMEOUT_SECONDS,
    ) -> EnsembleRunView:
        """``POST /api/offers/{ref}/ensemble``: the stored run, scores and verdicts, no CV text.

        With ``force``, the body is ``{"force": true}``: the Ensemble alone is re-run after the
        pre-run cap check, and its winner adopted when generation's Ensemble is on (story 4.6).
        """
        body = {"force": True} if force else None
        path = ENSEMBLE_PATH.format(ref=ref)
        data = self._call("POST", path, body=body, read_timeout_s=read_timeout_s)
        return self._parse(lambda: EnsembleRunView.model_validate(data))

    def ensemble_latest(self, ref: UUID | int) -> EnsembleRunView:
        """``GET /api/offers/{ref}/ensemble/latest``: the latest stored run, as written."""
        data = self._call("GET", LATEST_PATH.format(ref=ref))
        return self._parse(lambda: EnsembleRunView.model_validate(data))

    def generate(
        self, ref: UUID | int, *, force: bool = False, answers_only: bool = False
    ) -> JobStarted:
        """``POST /api/offers/{ref}/generate``, with ``?force=true`` when ``force``.

        With ``answers_only`` (story 9.2), ``?scope=answers``: only the answers are redone,
        the adapted CV kept; it is never forced, which the server refuses.

        Returns:
            The job: a new one, or the one already in flight for the Offer.
        """
        query = "?scope=answers" if answers_only else ("?force=true" if force else "")
        if answers_only and force:
            query = "?scope=answers&force=true"  # the server names the refusal
        path = GENERATE_PATH.format(ref=ref) + query
        data = self._call("POST", path)
        return self._parse(lambda: JobStarted.model_validate(data))

    def job(self, job_id: UUID) -> JobView:
        """``GET /api/jobs/{id}``: the job and every event it has."""
        data = self._call("GET", JOB_PATH.format(job_id=job_id))
        return self._parse(lambda: JobView.model_validate(data))

    def follow(self, job_id: UUID, on_event: OnEvent, *, deadline_s: float) -> JobView:
        """Read the job every :data:`FOLLOW_POLL_S` seconds until it is finished.

        Args:
            job_id: The job.
            on_event: Called once per new event, in ``seq`` order, as soon as it is read.
            deadline_s: How long to follow it, in seconds.

        Returns:
            The finished job.

        Raises:
            OfferApiError: ``follow_timeout`` once the deadline passed; a read that failed
                :data:`FOLLOW_RETRIES` more times, or failed otherwise.
        """
        until = self._clock() + deadline_s
        last = 0
        while True:
            view = self._read_job(job_id)
            for event in view.events:
                if event.seq > last:
                    on_event(event)
                    last = event.seq
            if view.status is JobStatus.FINISHED:
                return view
            if self._clock() >= until:
                raise OfferApiError(FOLLOW_TIMEOUT, _FOLLOW_TIMEOUT_MESSAGE)
            self._pause(FOLLOW_POLL_S)

    def _read_job(self, job_id: UUID) -> JobView:
        """``GET /api/jobs/{id}``, retried :data:`FOLLOW_RETRIES` times on a timeout or no app."""
        failures = 0
        while True:
            try:
                return self.job(job_id)
            except OfferApiError as err:
                failures += 1
                if err.code not in _RETRIED or failures > FOLLOW_RETRIES:
                    raise
            self._pause(FOLLOW_POLL_S)

    def criteria(self) -> CriteriaVersion:
        """``GET /api/criteria``."""
        data = self._call("GET", CRITERIA_PATH)
        return self._parse(lambda: CriteriaVersion.model_validate(data))

    def set_criteria(self, criteria: dict[str, Any]) -> CriteriaStored:
        """``PUT /api/criteria``; ``created`` is ``False`` when the criteria were unchanged."""
        data, meta = self._envelope("PUT", CRITERIA_PATH, body=criteria)
        version = self._parse(lambda: CriteriaVersion.model_validate(data))
        unchanged = isinstance(meta, dict) and meta.get(UNCHANGED_META) is True
        return CriteriaStored(version, created=not unchanged)

    def _call(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, Any] | None = None,
        read_timeout_s: float | None = None,
    ) -> object:
        """Send one request and return the envelope's ``data``.

        Raises:
            OfferApiError: The app is unreachable, answered no envelope, or answered an error.
        """
        return self._envelope(method, path, body=body, read_timeout_s=read_timeout_s)[0]

    def _envelope(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, Any] | None = None,
        read_timeout_s: float | None = None,
    ) -> tuple[object, object]:
        """Send one request and return the envelope's ``data`` and ``meta``.

        Raises:
            OfferApiError: The app is unreachable, answered no envelope, or answered an error.
        """
        extra: dict[str, Any] = (
            {}
            if read_timeout_s is None
            else {"timeout": httpx.Timeout(CONNECT_TIMEOUT_SECONDS, read=read_timeout_s)}
        )
        try:
            response = self._client.request(
                method, path, json=body, headers={CLIENT_HEADER: CLIENT_VALUE}, **extra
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
            return envelope.get("data"), envelope.get("meta")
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
