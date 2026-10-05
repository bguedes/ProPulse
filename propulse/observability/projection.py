"""The audit projection: renders queried entries and writes the report to stdout.

This module owns the report's rendering and its stdout write, so stdout stays inside the
observability ring. Two formats:

- the default human line: timestamp, component, level, event, actor, offer id or ``-``,
  status or ``-``, then the compact ``payload`` JSON;
- ``--json``: one full entry per line, ``detail`` included.

Either way the last line is ``N entries``. Every line is ASCII-only, and a text field that
could break the line (whitespace, control or non-ASCII characters) is rendered as a JSON
string, so one entry is always one line.

The ``gate`` command's report is written here too: one line per precondition,
``<name>: <outcome> - <resolved>``, then ``; remedy: <remedy>`` when the check failed;
ASCII-only, like the audit lines. The roles that leave the machine follow (story 2.12), one
``  <ROLE> -> <provider> | <model>[ (fallback)] | <data policy>`` line each, or one line saying
none does; every start prints the same list before serving.

The ``cv`` command's output is written here too: the import summary, the confirmation
question, the saved version and the claims listing. It is display to Bruno, like the
decrypted audit query, so it may show CV text; control characters are escaped so each item
stays on one line.

The ``cost`` command's report is written here too: the month, its spend, the cap and the share
spent, then one line per role with its calls, tokens and cost, then a ``by provider`` section
(story 2.12) whose lines sum to the month's spend. Amounts are shown in euros.

The ``offer`` command's output is written here too: the add result, one Offer's fields and the
listing, with the Score, its band and the aging flag once computed by the server. An Offer's
text never reaches stdout: ``offer show`` gives its length and hash only; nor does the Scorer's
rationale, which the API and the audit ``detail`` carry. The ``criteria`` command's output is
Bruno's own stated criteria, one field per line.

The ``watch`` command's output is written here too (story 2.3): a run's status, trigger and
counts, then one ``format_changed digest <Date header>: <counts>`` line per digest whose
format changed, then its remedy when it is not ``ok``; or the Source state, the last run and the
last successful pull, the last run followed by its digest lines. No Offer text, no subject
and no URL reaches it.
"""

import json
import os
import re
import sys
import unicodedata
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime
from types import MappingProxyType
from typing import Final, TextIO

from propulse.domain.claims import ClaimStatus
from propulse.domain.cost import MonthSpend, format_eur
from propulse.domain.cv import CvSummary
from propulse.domain.hashing import short_hash
from propulse.domain.inputs import ConfirmResult, DraftStarted
from propulse.domain.llm import HostedRoute, provider_label
from propulse.domain.offers import MAX_SCORE_FAILURES, OfferDTO, Paused, PauseReason
from propulse.domain.preconditions import CheckOutcome, CheckResult, GateReport
from propulse.domain.scoring import CriteriaVersion
from propulse.domain.watcher import CareersDegraded, WatcherRun, WatcherState
from propulse.observability.envelope import AuditEntry, format_timestamp

MISSING: Final = "-"
INSUFFICIENT_TEXT_LABEL: Final = "texte insuffisant"
"""How a line names an Offer with too little text to score (quick fix QF-2), as the list does."""
COUNT_SUFFIX: Final = "entries"
REPORT_FAILED: Final = "observability: the audit report could not be written to stdout"
CV_REPORT_FAILED: Final = "observability: the CV report could not be written to stdout"
YES_ANSWERS: Final = frozenset({"y", "yes"})
KEPT_REASONS: Final = {
    "changed": "it changed after the import read it",
    "outside_inbox": "it is outside the inbox",
    "delete_failed": "it could not be deleted",
}
BY_PROVIDER_HEADER: Final = "by provider"
COST_REPORT_FAILED: Final = "observability: the cost report could not be written to stdout"
GATE_REPORT_FAILED: Final = "observability: the gate report could not be written to stdout"
HOSTED_REPORT_FAILED: Final = (
    "observability: the roles that leave the machine could not be written to stdout"
)
HOSTED_HEADER: Final = "Roles that leave the machine"
NO_HOSTED: Final = "none - everything runs locally"
FALLBACK_SUFFIX: Final = " (fallback)"
TRACES_LINE: Final = "Traces leave the app for: {host} (OTLP over HTTP, ADR-0011)"
OFFER_REPORT_FAILED: Final = "observability: the Offer report could not be written to stdout"
HIDDEN_LINE: Final = (
    "{count} hidden (below the threshold or in a language you do not work in): offer list --all"
)
CHROME_HIDDEN_LINE: Final = (
    "{count} hidden as lines of a digest's layout, not Offers: offer list --hidden, "
    "then offer unhide N for one that is a real job"
)
PAUSE_REASONS: Final[Mapping[PauseReason, str]] = {
    "cost_cap": "cost cap reached, retried on {day}, or raise the cap and restart",
    "max_failures": f"scoring failed {MAX_SCORE_FAILURES} times, retried on {{day}}",
    "precondition": "waiting for criteria or CV, retried when they change or on {day}",
}
"""Why an Offer is paused and when it is tried again, by reason; ``{day}`` is the retry date."""
MONTH_NAMES: Final = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)
_SEPARATORS: Final = (",", ":")
_BARE_TOKEN: Final = re.compile(r"[\x21-\x7e]+")


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=True, allow_nan=False, separators=_SEPARATORS)


def _token(value: str | None) -> str:
    """Render one text field as a single, ASCII-only token; ``-`` when it is unset."""
    if value is None:
        return MISSING
    if value != MISSING and _BARE_TOKEN.fullmatch(value) is not None:
        return value
    return _json(value)


def render_line(entry: AuditEntry) -> str:
    """Render ``entry`` as one human-readable line, without ``detail``.

    Args:
        entry: The entry to render.

    Returns:
        The core fields separated by spaces, then the compact ``payload`` JSON.
    """
    fields = (
        entry.timestamp,
        entry.component.value,
        entry.level,
        _token(entry.event),
        entry.actor,
        MISSING if entry.offer_id is None else str(entry.offer_id),
        _token(entry.status),
    )
    payload = entry.model_dump(mode="json", include={"payload"})["payload"]
    return " ".join((*fields, _json(payload)))


def render_json(entry: AuditEntry) -> str:
    """Render ``entry`` as one full JSON object, ``detail`` included.

    Args:
        entry: The entry to render.

    Returns:
        One ASCII-only JSON line.
    """
    return _json(entry.model_dump(mode="json"))


def count_line(count: int) -> str:
    """Render the report's closing line, for example ``3 entries``."""
    return f"{count} {COUNT_SUFFIX}"


def render_report(entries: Sequence[AuditEntry], *, as_json: bool) -> list[str]:
    """Render every entry in the given order, then the count line.

    Args:
        entries: The entries, already in chronological order.
        as_json: Full JSON objects instead of human-readable lines.

    Returns:
        The report's lines, without newlines.
    """
    render = render_json if as_json else render_line
    return [*(render(entry) for entry in entries), count_line(len(entries))]


def write_report(
    entries: Sequence[AuditEntry], *, as_json: bool, stream: TextIO | None = None
) -> bool:
    """Write the report to stdout (or ``stream``).

    A failing stream is named on stderr by its error's type name only, never with a
    traceback, and reported through the return value. When the process's own stdout fails
    with an ``OSError`` (a broken pipe, typically), descriptor 1 is redirected to the null
    device so nothing more is reported at interpreter shutdown.

    Args:
        entries: The entries, already in chronological order.
        as_json: Full JSON objects instead of human-readable lines.
        stream: Where to write; the process's current ``sys.stdout`` by default.

    Returns:
        ``True`` when every line was written, ``False`` otherwise.
    """
    return _write_lines(render_report(entries, as_json=as_json), REPORT_FAILED, stream)


def _escape(value: str) -> str:
    """Keep printable ASCII; escape every control or non-ASCII character, so one line stays one.

    A backslash is escaped too, doubled, so a literal backslash and ``n`` never read as an
    escaped newline.
    """
    return "".join(
        char if " " <= char <= "~" and char != "\\" else char.encode("unicode_escape").decode()
        for char in value
    )


def render_gate_line(result: CheckResult) -> str:
    """Render one precondition as ``<name>: <outcome> - <resolved>``, plus a failure's remedy.

    Args:
        result: The check's result.

    Returns:
        One ASCII-only line, without a newline; control and non-ASCII characters in a value
        are backslash-escaped.
    """
    line = f"{result.precondition.value}: {result.outcome.value} - {_escape(result.resolved)}"
    if result.outcome is CheckOutcome.FAIL and result.remedy is not None:
        line = f"{line}; remedy: {_escape(result.remedy)}"
    return line


def write_gate_report(report: GateReport, *, stream: TextIO | None = None) -> bool:
    """Write the gate report to stdout (or ``stream``), one line per precondition.

    Failures are handled as in :func:`write_report`.

    Args:
        report: The gate report.
        stream: Where to write; the process's current ``sys.stdout`` by default.

    Returns:
        ``True`` when every line was written, ``False`` otherwise.
    """
    lines = [
        *(render_gate_line(result) for result in report.results),
        *render_hosted_lines(report.hosted, collector=report.trace_collector),
    ]
    return _write_lines(lines, GATE_REPORT_FAILED, stream)


def render_hosted_route(route: HostedRoute) -> str:
    """Render one route as ``  <ROLE> -> <provider> | <model>[ (fallback)] | <data policy>``.

    The provider is the endpoint's name on an ``openai_compatible`` row. Control and
    non-ASCII characters in the provider, the model and the note are backslash-escaped.
    """
    suffix = FALLBACK_SUFFIX if route.fallback else ""
    return (
        f"  {route.role.value} -> {_escape(route.provider_label)} | {_escape(route.model)}"
        f"{suffix} | {_escape(route.data_policy)}"
    )


def render_hosted_lines(
    routes: Sequence[HostedRoute], *, collector: str | None = None
) -> list[str]:
    """Render the roles that leave the machine: a header then one line each, or ``none``.

    Args:
        routes: The hosted routes.
        collector: The trace collector's host when tracing is on (story 4.8); it adds one
            line naming it, backslash-escaped like the routes.
    """
    traces = [] if collector is None else [TRACES_LINE.format(host=_escape(collector))]
    if not routes:
        return [f"{HOSTED_HEADER}: {NO_HOSTED}", *traces]
    return [f"{HOSTED_HEADER}:", *(render_hosted_route(route) for route in routes), *traces]


def write_hosted_routes(
    routes: Sequence[HostedRoute],
    *,
    collector: str | None = None,
    stream: TextIO | None = None,
) -> bool:
    """Write the roles that leave the machine to stdout (or ``stream``), at every start.

    Failures are handled as in :func:`write_report`.

    Args:
        routes: The hosted routes.
        collector: The trace collector's host when tracing is on; named on its own line.
        stream: Where to write; the process's current ``sys.stdout`` by default.

    Returns:
        ``True`` when every line was written, ``False`` otherwise.
    """
    lines = render_hosted_lines(routes, collector=collector)
    return _write_lines(lines, HOSTED_REPORT_FAILED, stream)


def _write_lines(lines: Sequence[str], failure: str, stream: TextIO | None) -> bool:
    """Write ``lines`` to ``stream`` or stdout; name a failure on stderr by type only."""
    text = "".join(f"{line}\n" for line in lines)
    try:
        target = sys.stdout if stream is None else stream
        target.write(text)
        target.flush()
    except Exception as err:  # closed, None, broken pipe: never a traceback
        try:
            sys.stderr.write(f"{failure} ({type(err).__name__})\n")
            sys.stderr.flush()
        except Exception:  # both output streams are gone: nothing is left to tell
            pass
        if stream is None and isinstance(err, OSError):  # BrokenPipeError included
            _silence_stdout()
        return False
    return True


def _silence_stdout() -> None:
    """Point file descriptor 1 at the null device after stdout broke.

    The text still buffered in ``sys.stdout`` is flushed again at interpreter shutdown; aimed
    at a broken pipe, that flush would print "Exception ignored" on stderr. This is the
    pattern the Python documentation gives for ``BrokenPipeError`` (``signal`` notes).
    """
    try:
        devnull = os.open(os.devnull, os.O_WRONLY)
        try:
            os.dup2(devnull, sys.stdout.fileno())
        finally:
            os.close(devnull)
    except (OSError, ValueError, AttributeError):  # no real descriptor behind sys.stdout
        pass


def _display(value: str) -> str:
    """Keep printable text, non-ASCII and spaces such as NBSP included; escape the rest.

    Control characters and backslashes are escaped (a backslash is doubled), so a literal
    backslash and ``n`` never read as an escaped newline; a ``Zs`` space (U+00A0, U+202F in
    French typography) passes through.
    """
    return "".join(
        char
        if (char.isprintable() or unicodedata.category(char) == "Zs") and char != "\\"
        else char.encode("unicode_escape").decode("ascii")
        for char in value
    )


def render_cv_summary(started: DraftStarted) -> list[str]:
    """Render an import's summary, one item per line.

    Args:
        started: The draft id and summary.

    Returns:
        The lines, without newlines.
    """
    summary: CvSummary = started.summary
    lines = [
        f"CV import draft {started.draft_id}",
        f"summary: {summary.summary_sentences} sentences",
        f"experience: {len(summary.experience)} entries",
    ]
    lines.extend(
        f"  {_display(item.employer)} | {_display(item.role)} | {_display(item.period_text)}"
        for item in summary.experience
    )
    lines.extend(
        [
            f"education: {summary.education} entries",
            f"certifications: {summary.certifications} entries",
            f"languages: {summary.languages} entries",
            f"voice samples: {summary.voice_samples} files",
            f"claims: {summary.claim_count}",
            f"source coverage: {summary.source_coverage_percent}% of source lines, "
            f"{summary.unmatched_source_lines} not found in the import",
        ]
    )
    return lines


def render_confirm_result(result: ConfirmResult) -> list[str]:
    """Render what a confirmation did.

    Args:
        result: The confirmation's result.

    Returns:
        The lines, without newlines.
    """
    if result.status == "created":
        lines = [f"saved: CV version {result.version}, {result.claim_count} claims"]
    else:
        lines = [
            f"unchanged: CV version {result.version} already holds this CV, "
            f"{result.claim_count} claims"
        ]
    previous = "none" if result.previous_version is None else str(result.previous_version)
    lines.append(
        f"previous version: {previous}; claims added: {result.claims_added}, "
        f"removed: {result.claims_removed}"
    )
    if result.orphaned_required:
        orphans = ", ".join(result.orphaned_required)
        lines.append(f"required flags matching no claim any more: {orphans}")
    lines.extend(f"deleted from the inbox: {_display(name)}" for name in result.removed)
    lines.extend(
        f"kept: {_display(item.name)} ({KEPT_REASONS[item.reason]}): delete it yourself"
        for item in result.kept
    )
    return lines


def render_claim(claim: ClaimStatus) -> str:
    """Render one claim: fingerprint, kind, ``required`` or ``-``, then the text."""
    flag = "required" if claim.required else MISSING
    kind = MISSING if claim.kind is None else claim.kind.value
    return f"{claim.fingerprint} {kind} {flag} {_display(claim.text)}"


def render_claims(claims: Sequence[ClaimStatus]) -> list[str]:
    """Render every claim, then ``N claims``."""
    return [*(render_claim(claim) for claim in claims), f"{len(claims)} claims"]


def write_cv_lines(lines: Sequence[str], *, stream: TextIO | None = None) -> bool:
    """Write the ``cv`` command's lines to stdout (or ``stream``).

    Failures are handled as in :func:`write_report`.

    Returns:
        ``True`` when every line was written, ``False`` otherwise.
    """
    return _write_lines(lines, CV_REPORT_FAILED, stream)


def write_cv_error(lines: Sequence[str]) -> None:
    """Write the ``cv`` command's refusal to stderr; a failing stderr is ignored.

    Args:
        lines: The error line, then any offending strings; control characters are escaped.
    """
    try:
        sys.stderr.write("".join(f"{_display(line)}\n" for line in lines))
        sys.stderr.flush()
    except Exception:  # both output streams are gone: nothing is left to tell
        pass


def ask_yes_no(
    question: str, *, stream: TextIO | None = None, answers: TextIO | None = None
) -> bool:
    """Write ``question`` then read one answer line; only ``y`` or ``yes`` mean yes.

    Args:
        question: The question, written without a newline.
        stream: Where to write; stdout by default.
        answers: Where to read; stdin by default.

    Returns:
        ``True`` for ``y`` or ``yes`` (any case, surrounding spaces ignored); ``False`` for
        anything else, end of input, or a stream that failed.
    """
    try:
        target = sys.stdout if stream is None else stream
        target.write(f"{question} ")
        target.flush()
        line = (sys.stdin if answers is None else answers).readline()
    except Exception:  # a closed or missing stream: no answer is a no
        return False
    return line.strip().lower() in YES_ANSWERS


def render_cost_report(spend: MonthSpend) -> list[str]:
    """Render the ``cost`` command: the month's total against the cap, then one line per role.

    Args:
        spend: The month's spend.

    Returns:
        ``month <YYYY-MM> spent €x.xx cap €y.yy <n>%``, then per role and provider
        ``  <ROLE> <label> <n> calls <n> in <n> out €x.xx``, the label as in the section below;
        then, when the month has entries, ``by provider`` and per provider label
        (``anthropic``, ``ollama``, ``lmstudio``, ``cache`` or an endpoint's name)
        ``  <label> <n> calls <n> in <n> out €x.xx``. Control characters in a role or a label
        are escaped.
    """
    header = (
        f"month {spend.month} spent {format_eur(spend.spent_micro_eur)} "
        f"cap {format_eur(spend.cap_micro_eur)} {spend.percent}%"
    )
    return [
        header,
        *(
            f"  {_escape(role.role)} {_escape(provider_label(role.provider, role.endpoint))} "
            f"{role.calls} calls "
            f"{role.input_tokens} in "
            f"{role.output_tokens} out {format_eur(role.cost_micro_eur)}"
            for role in spend.roles
        ),
        *_by_provider_lines(spend),
    ]


def _by_provider_lines(spend: MonthSpend) -> list[str]:
    """The ``by provider`` section; none for a month without entries."""
    providers = spend.by_provider()
    if not providers:
        return []
    return [
        BY_PROVIDER_HEADER,
        *(
            f"  {_escape(line.label)} {line.calls} calls {line.input_tokens} in "
            f"{line.output_tokens} out {format_eur(line.cost_micro_eur)}"
            for line in providers
        ),
    ]


def write_cost_report(spend: MonthSpend, *, stream: TextIO | None = None) -> bool:
    """Write the ``cost`` command's report to stdout (or ``stream``).

    Failures are handled as in :func:`write_report`.

    Returns:
        ``True`` when every line was written, ``False`` otherwise.
    """
    return _write_lines(render_cost_report(spend), COST_REPORT_FAILED, stream)


def render_offer_added(offer: OfferDTO, *, created: bool, hydrated: bool = False) -> str:
    """``Offer #N created``, ``Offer #N hydrated ...`` or ``already Offer #N``.

    A duplicate that held only a snippet and took the text reads as hydrated.
    """
    if created:
        return f"Offer #{offer.display_no} created"
    if hydrated:
        return render_offer_hydrated(offer, previous="snippet_only")
    return f"already Offer #{offer.display_no}"


def render_offer_hydrated(offer: OfferDTO, *, previous: str) -> str:
    """``Offer #N hydrated (was snippet_only), queued for scoring``; the text is never shown."""
    return f"Offer #{offer.display_no} hydrated (was {previous}), queued for scoring"


def render_offer(offer: OfferDTO, *, today: date | None = None) -> list[str]:
    """Render one Offer's fields; its text is shown only as a length and a hash.

    Args:
        offer: The Offer.
        today: The UTC date, for a pause's retry date; the system clock's by default.

    Returns:
        The lines, without newlines.
    """
    text = offer.description
    lines = [
        f"Offer #{offer.display_no} {offer.id}",
        f"title: {_display(offer.title)}",
        f"company: {_display(offer.company)}",
        f"location: {MISSING if offer.location is None else _display(offer.location)}",
        f"source: {_display(offer.source)}",
        f"url: {_display(offer.listing_url)}",
        *([] if offer.apply_url is None else [f"apply url: {_display(offer.apply_url)}"]),
        f"hydration: {offer.hydration}",
        f"first seen: {offer.first_seen_at}",
        f"aging: {'yes' if offer.is_aging else 'no'}",
        "text: none" if text is None else f"text: {len(text)} characters, hash {short_hash(text)}",
    ]
    if offer.score is not None:
        lines.append(f"target language: {offer.target_language or MISSING}")
        lines.append(f"score: {offer.score} ({offer.score_band or MISSING})")
    elif offer.paused is not None:
        lines.append(f"paused: {describe_pause(offer.paused, today=today)}")
    return lines


def _day(day: date, today: date) -> str:
    """``1 October``, or ``1 January 2027`` in another year than ``today``; locale-independent."""
    name = f"{day.day} {MONTH_NAMES[day.month - 1]}"
    return name if day.year == today.year else f"{name} {day.year}"


def describe_pause(paused: Paused, *, today: date | None = None) -> str:
    """Why an Offer is paused and when it is tried again.

    For example ``scoring failed 3 times, retried on 1 October``.

    Args:
        paused: The pause.
        today: The UTC date; the system clock's by default.
    """
    now = datetime.now(UTC).date() if today is None else today
    return PAUSE_REASONS[paused.reason].format(day=_day(paused.retry_on, now))


def _offer_line(offer: OfferDTO, today: date | None) -> str:
    line = (
        f"#{offer.display_no} {_display(offer.title)} | {_display(offer.company)} | "
        f"{MISSING if offer.location is None else _display(offer.location)}"
    )
    if offer.score is not None:
        line += f" | {offer.score} {offer.score_band or MISSING}"
        line += f" | target language: {offer.target_language or MISSING}"
    elif offer.insufficient_text:
        line += f" | {INSUFFICIENT_TEXT_LABEL}"
    elif offer.paused is not None:
        line += f" | paused: {describe_pause(offer.paused, today=today)}"
    return f"{line} | aging" if offer.is_aging else line


def render_offers(
    offers: Sequence[OfferDTO],
    *,
    hidden: int = 0,
    today: date | None = None,
    chrome_hidden: int = 0,
) -> list[str]:
    """Render one line per Offer, ``#N title | company | location``, then the count.

    A scored Offer adds ``| <score> <band> | target language: <code>``, one with too little
    text to score ``| texte insuffisant`` (quick fix QF-2), an unscored one the Scorer parked
    ``| paused: <reason>, <when>``, an aging one ``| aging``. The count reads
    ``1 offer`` or ``N offers``; when the default list left Offers out, a last line says how
    many and how to see them; so does one more line when Offers are hidden as digest chrome
    (``chrome_hidden``, quick fix QF-1). ``today`` (UTC) dates a pause; the system clock's by
    default.
    """
    lines = [_offer_line(offer, today) for offer in offers]
    noun = "offer" if len(offers) == 1 else "offers"
    tail = [HIDDEN_LINE.format(count=hidden)] if hidden > 0 else []
    if chrome_hidden > 0:
        tail.append(CHROME_HIDDEN_LINE.format(count=chrome_hidden))
    return [*lines, f"{len(offers)} {noun}", *tail]


def write_offer_lines(lines: Sequence[str], *, stream: TextIO | None = None) -> bool:
    """Write the ``offer`` command's lines to stdout (or ``stream``).

    Failures are handled as in :func:`write_report`.

    Returns:
        ``True`` when every line was written, ``False`` otherwise.
    """
    return _write_lines(lines, OFFER_REPORT_FAILED, stream)


def render_scored(offer: OfferDTO, *, cache_hit: bool) -> str:
    """``Offer #N scored 92 (high), target language: en, aging: no``.

    A cache hit ends with `` (stored result)``. An Offer with too little text to score reads
    ``Offer #N not scored: texte insuffisant, aging: no`` (quick fix QF-2).
    """
    if offer.insufficient_text:
        aging = "yes" if offer.is_aging else "no"
        return f"Offer #{offer.display_no} not scored: {INSUFFICIENT_TEXT_LABEL}, aging: {aging}"
    suffix = " (stored result)" if cache_hit else ""
    band = offer.score_band or MISSING
    score = MISSING if offer.score is None else str(offer.score)
    return (
        f"Offer #{offer.display_no} scored {score} ({band}), "
        f"target language: {offer.target_language or MISSING}, "
        f"aging: {'yes' if offer.is_aging else 'no'}{suffix}"
    )


def render_adapted(
    display_no: int,
    status: str,
    url: str,
    *,
    cache_hit: bool,
    tone_flags: int = 0,
    keyword_flags: int = 0,
) -> list[str]:
    """``Offer #N adapted: ok``, then the page to open.

    ``(stored result)`` follows for a cache hit, and ``(tone flags: N, missing keywords: M)``
    when the stored CV is flagged, each part shown only when it is not zero.
    """
    suffix = " (stored result)" if cache_hit else ""
    flags = [
        f"{label}: {count}"
        for label, count in (("tone flags", tone_flags), ("missing keywords", keyword_flags))
        if count > 0
    ]
    if flags:
        suffix += f" ({', '.join(flags)})"
    return [f"Offer #{display_no} adapted: {_display(status)}{suffix}", f"open {_display(url)}"]


def render_answers_failed(display_no: int, status: str, reason: str | None) -> str:
    """``Offer #N answers degraded: <reason>``: the drafting's own end, apart from the CV's."""
    shown = _display(reason) if reason else "check the app's output"
    return f"Offer #{display_no} answers {_display(status)}: {shown}"


def render_job_annotation(annotation: str) -> str:
    """One generation job event's annotation as ``offer adapt`` prints it (story 3.7)."""
    return _display(annotation)


def render_criteria(version: CriteriaVersion) -> list[str]:
    """Render the criteria version, then one ``field: a, b`` line per field."""
    lines = [f"criteria version {version.version} ({version.created_at})"]
    for name, value in version.criteria.model_dump().items():
        items = value if isinstance(value, tuple | list) else (value,)
        shown = ", ".join(_display(str(item)) for item in items) or MISSING
        lines.append(f"{name}: {shown}")
    return lines


def _run_counts(run: WatcherRun) -> str:
    return (
        f"{run.messages} messages, {run.cards} cards, {run.created} created, "
        f"{run.duplicates} duplicates, {run.unparsed} unparsed, {run.ignored} ignored"
    )


def render_watcher_run(run: WatcherRun, remedy: str | None) -> list[str]:
    """``watcher run <status> (<trigger>): <counts>``, digest lines, then the remedy.

    One ``format_changed digest <Date header>: <counts>`` line follows per digest whose format
    changed, then ``remedy: ...`` when the run is not ``ok``.
    """
    lines = [f"watcher run {run.status} ({run.trigger}): {_run_counts(run)}"]
    lines.extend(digest.label for digest in run.offending_digests)
    if remedy is not None:
        lines.append(f"remedy: {_display(remedy)}")
    return lines


def render_watcher_state(state: WatcherState) -> list[str]:
    """The Source state, the last run, the last pull, the schedule, each degraded careers site."""
    last = state.last_run
    pulled = state.last_successful_pull
    lines = [
        f"source: {state.source_state}",
        "last run: never"
        if last is None
        else (
            f"last run: {format_timestamp(last.started_at)} {last.trigger} {last.status}: "
            f"{_run_counts(last)}"
        ),
        *(() if last is None else (digest.label for digest in last.offending_digests)),
        f"last successful pull: {'never' if pulled is None else format_timestamp(pulled)}",
        "schedule: not running"
        if not state.schedule_running
        else (
            "schedule: running, next run "
            f"{'unknown' if state.next_run is None else format_timestamp(state.next_run)}"
        ),
    ]
    if state.remedy is not None:
        lines.append(f"remedy: {_display(state.remedy)}")
    lines.extend(careers_line(entry) for entry in state.careers_degraded)
    return lines


CAREERS_SOURCE_WORDS: Final = MappingProxyType(
    {
        "sitemap": "sitemap",
        "board": "job board API",
        "cxs": "Workday search",
        "detail": "posting pages",
    }
)
"""Each careers source in plain words (story 8.5), as the morning list says them."""
CAREERS_CAUSE_WORDS: Final = MappingProxyType(
    {
        "no_posting_urls": "no posting links found",
        "wrong_shape": "answer in an unexpected shape",
        "no_parsed_postings": "postings listed, none readable",
        "posting_unparseable": "posting pages no longer readable",
        "invalid_xml": "sitemap no longer valid XML",
        "not_a_sitemap": "no longer a sitemap",
        "invalid_json": "answer no longer valid JSON",
        "no_sitemap_in_robots": "no sitemap listed in its robots.txt",
        "robots_unavailable": "its robots.txt could not be read",
        "robots_crawl_delay_too_long": "its robots.txt asks for too long a crawl delay",
    }
)
"""Each named cause in plain words; another reads as ``an unexpected answer``."""


def careers_line(entry: CareersDegraded) -> str:
    """One degraded careers source, in plain words, with the day its streak began (UTC)."""
    cause = CAREERS_CAUSE_WORDS.get(entry.cause, "an unexpected answer")
    day = entry.since.astimezone(UTC).date().isoformat()
    head = (
        f"careers site changed: {_display(entry.employer)}, "
        f"{CAREERS_SOURCE_WORDS[entry.source]} ({cause}) since {day}"
    )
    if entry.source == "cxs":
        return f"{head}: offers still resolve through the sitemap, with fewer postings"
    return f"{head}: its offers need a paste until the reader is fixed"
