"""The package page of the thin slice (story 3.1): a server-rendered Python string, like the gate.

Rendering the page writes nothing. It shows the clipboard block in a ``<pre>``, the adaptation's
language and date (Paris time, as ``28 September 2026, 14:05``), that the claim check passed
with a reminder to open the file before uploading it, the package version the Copy button
freezes (story 3.10A: a new one, or the latest reused when nothing changed), and a **Copy**
button. The button sends ``POST /api/offers/{ref}/package`` with ``X-ProPulse-Client: page``,
which freezes the package (both files of the version and its snapshot) and answers the block,
so the files and the text describe the same package. The browser owns the clipboard (AD-15):
with ``ClipboardItem``, the write starts inside the click and receives the block as a promise,
so a slow export or Safari's strict user-activation rule cannot void it; without it, the page
falls back to fetching, then ``writeText``. On success the page says
``Copied to clipboard. CV exported to <path> (PDF: <pdf path>). Package version <N>.``, the
``.docx`` first, the ``.pdf`` rendered from the same CV beside it (story 3.6), and the version
line under the adaptation's date then says which version was frozen or copied again (nothing when
the reply names no version); a line of the page says that an answer line reading like a field
marker is copied with a leading space. On failure, a
JSON error or a reply that is not JSON (the gate's page, for instance), it shows a readable
error inline.

When the adaptation carries tone flags (story 3.5: it passed the claim check, but no attempt
passed the tone gate), a **Tone flags** section above the Copy button lists each violation, its
rule and, in ``<code>``, the phrase or bullet. Copy still exports it. When the adaptation's
opening lacks some of the Offer's matched keywords (story 3.6), a **Missing keywords** section
beside it lists each, in ``<code>``. Copy still exports it too.

A **Structure** line states how many of the standard structure checks the adapted CV passes
(``Structure: P/N standard checks``), computed from the CV's structure, and names each failed
check.

When the Offer's adaptation failed the claim check (story 3.4), the page shows the rejection
instead: a ``role="alert"`` banner, each rejected claim quoted in ``<code>``, each dropped claim
listed, the ungated CV as plain text in a ``<pre>`` under **Not exported**, and the exact command
that retries, with a button that copies that command. There is no package Copy button: a
rejection is never exported. A rejection by the language check (story 3.6) says so in its title
and banner, naming the language detected and the Offer's target language.

Every value that reaches the page is HTML-escaped. The page loads no external asset and makes
no other network call: its one style and its scripts are inline, and the
``Content-Security-Policy`` header allows exactly those, by hash, plus same-origin ``fetch``.
"""

import base64
import hashlib
from datetime import datetime
from html import escape
from typing import Final
from zoneinfo import ZoneInfo

from propulse.domain.adaptation import Adaptation, Rejection
from propulse.domain.claim_diff import FabricationReason
from propulse.domain.claims import PART_SEPARATOR
from propulse.domain.cv import CvDocument
from propulse.domain.cv_structure import CHECK_LABELS, SectionRegularity, section_regularity
from propulse.domain.offers import Offer
from propulse.domain.scoring import language_name
from propulse.domain.tone import MAX_MEAN_WORDS, ToneRule, ToneViolation

API_PACKAGE_PATH: Final = "/api/offers/{ref}/package"
COPY_LABEL: Final = "Copy"
UNAVAILABLE_TITLE: Final = "The package is not available"
COPIED_PREFIX: Final = "Copied to clipboard. CV exported to "
PDF_PREFIX: Final = " (PDF: "
PDF_SUFFIX: Final = ")"
VERSION_PREFIX: Final = ". Package version "
VERSION_SUFFIX: Final = "."
NEW_VERSION_NOTE: Final = "Copy freezes this package as version {version}."
SAME_VERSION_NOTE: Final = (
    "Nothing changed since version {version}: Copy copies it again, and its files stay as they are."
)
FROZEN_NOTE_PREFIX: Final = "Frozen as version "
FROZEN_NOTE_SUFFIX: Final = "."
AGAIN_NOTE_PREFIX: Final = "Copied version "
AGAIN_NOTE_SUFFIX: Final = " again, unchanged."
MARKER_NOTE: Final = (
    "A line of an answer that reads like a field marker (--- Label ---) is copied with a "
    "leading space, so the block keeps its fields apart."
)
STRUCTURE_LINE: Final = "Structure: {passed}/{checks} standard checks"
STRUCTURE_FAILED: Final = "Failed: "
COPY_FAILED_PREFIX: Final = "Copy failed: "
PASSED_NOTE: Final = (
    "The claim check passed: every claim of this adapted CV restates your CV. Open the file "
    "before uploading it all the same."
)
TONE_HEADING: Final = "Tone flags"
TONE_NOTE: Final = (
    "No attempt passed every check, and the one kept, with the fewest flags, breaks the tone "
    "rules below. It passed the claim check and Copy still exports it: fix these in the file, "
    "or adapt again."
)
KEYWORDS_HEADING: Final = "Missing keywords"
KEYWORDS_NOTE: Final = (
    "The attempt kept does not name these skills the Offer matched, which your CV's opening "
    "holds, in its summary or first position. Copy still exports it: add them there in the "
    "file, or adapt again."
)
TONE_LABELS: Final[dict[ToneRule, str]] = {
    ToneRule.BANNED_PHRASE: "banned phrase",
    ToneRule.SENTENCE_LENGTH: f"mean sentence length over {MAX_MEAN_WORDS} words",
    ToneRule.EM_DASH: "em-dash inside a bullet",
}
REJECTED_TITLE: Final = "Offer #{display_no}: the adapted CV failed the claim check"
REJECTED_BANNER: Final = (
    "The last attempt at adapting the CV failed the claim check, so it cannot be exported or "
    "copied. The claims below are why."
)
LANGUAGE_REJECTED_TITLE: Final = "Offer #{display_no}: the adapted CV is in the wrong language"
BOTH_REJECTED_TITLE: Final = (
    "Offer #{display_no}: the adapted CV failed the claim check and the language check"
)
LANGUAGE_BANNER: Final = (
    "The last attempt wrote the adapted CV in {detected} rather than {target}, the Offer's "
    "language, so it cannot be exported or copied."
)
FABRICATIONS_HEADING: Final = "Claims your CV does not support"
DROPS_HEADING: Final = "Required claims left out"
UNGATED_HEADING: Final = "Not exported"
UNGATED_NOTE: Final = "The last attempt, as the model wrote it. It never leaves this page."
RETRY_HEADING: Final = "Retry"
RETRY_NOTE: Final = "Run this command to adapt the CV again:"
RETRY_COMMAND: Final = "uv run python -m companion offer adapt {display_no} --force"
COPY_COMMAND_LABEL: Final = "Copy command"
COMMAND_COPIED: Final = "Command copied."
REASON_LABELS: Final[dict[FabricationReason, str]] = {
    "not_extracted": "not paired with any claim of your CV",
    "no_source": "restates no claim of your CV",
    "unknown_source": "paired with a claim your CV does not have",
    "numbers_differ": "its numbers differ from your CV's",
}
PAGE_TIMEZONE: Final = ZoneInfo("Europe/Paris")
MONTHS: Final = (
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

STYLE: Final = (
    "body{font-family:system-ui,sans-serif;margin:2rem auto;max-width:60rem;padding:0 1rem;"
    "color:#1b1b1b;background:#fff}"
    "pre{border:1px solid #ccc;padding:1rem;white-space:pre-wrap;overflow-wrap:anywhere}"
    "button{font:inherit;padding:.5rem 1.25rem;cursor:pointer}"
    ".error{color:#b00020}.check{font-weight:600}"
    ".alert{border:2px solid #b00020;padding:1rem}"
    "@media (prefers-color-scheme:dark){body{color:#eee;background:#161616}"
    "pre{border-color:#444}.error{color:#ff6b6b}}"
)
SCRIPT: Final = (
    "(function(){"
    'var b=document.getElementById("copy"),s=document.getElementById("status"),path="",pdf="",'
    'version="",created=false;'
    'function fail(m){s.className="error";s.textContent="' + COPY_FAILED_PREFIX + '"+m;}'
    'function note(){var n=document.getElementById("version");if(!n){return;}'
    'n.textContent=!version?"":created?"'
    + FROZEN_NOTE_PREFIX
    + '"+version+"'
    + FROZEN_NOTE_SUFFIX
    + '":"'
    + AGAIN_NOTE_PREFIX
    + '"+version+"'
    + AGAIN_NOTE_SUFFIX
    + '";}'
    'function done(){s.className="";s.textContent="' + COPIED_PREFIX + '"+path+'
    '(pdf?"' + PDF_PREFIX + '"+pdf+"' + PDF_SUFFIX + '":"")+'
    '(version?"' + VERSION_PREFIX + '"+version+"' + VERSION_SUFFIX + '":"");note();}'
    "function load(){"
    'return fetch(b.getAttribute("data-src"),{method:"POST",cache:"no-store",'
    'credentials:"same-origin",headers:{"X-ProPulse-Client":"page"}})'
    ".then(function(r){return r.text().then(function(t){var e;"
    "try{e=JSON.parse(t);}catch(x){throw new Error("
    '"ProPulse answered "+r.status+" without a package: reload the page, then retry");}'
    "if(!e||e.ok!==true||!e.data){var x=e&&e.error;"
    'throw new Error(x?x.code+": "+x.message:"the package could not be read");}'
    'path=e.data.host_path;pdf=e.data.pdf_host_path||"";'
    'version=typeof e.data.package_version==="number"?String(e.data.package_version):"";'
    "created=e.data.created===true;"
    "return e.data.block;});});}"
    'b.addEventListener("click",function(){s.className="";s.textContent="";'
    "var c=navigator.clipboard,w,p;"
    'if(!c){fail("this browser does not offer the clipboard here");return;}'
    'if(typeof ClipboardItem==="function"&&c.write){p=load();'
    'w=c.write([new ClipboardItem({"text/plain":p.then(function(t){'
    'return new Blob([t],{type:"text/plain"});})})])'
    ".then(function(){return p;},function(err){return p.then(function(){throw err;});});}"
    "else{w=load().then(function(t){return c.writeText(t);});}"
    "w.then(done).catch(function(err){fail(err&&err.message?err.message:String(err));});});"
    "})();"
)


COMMAND_SCRIPT: Final = (
    "(function(){"
    'var b=document.getElementById("copy-command"),s=document.getElementById("status");'
    'b.addEventListener("click",function(){var c=navigator.clipboard;s.className="";'
    'if(!c){s.className="error";s.textContent="' + COPY_FAILED_PREFIX + "this browser does "
    'not offer the clipboard here";return;}'
    'c.writeText(document.getElementById("command").textContent).then(function(){'
    's.textContent="' + COMMAND_COPIED + '";},function(err){s.className="error";'
    's.textContent="' + COPY_FAILED_PREFIX + '"+(err&&err.message?err.message:String(err));});});'
    "})();"
)


def _source_hash(source: str) -> str:
    digest = hashlib.sha256(source.encode("utf-8")).digest()
    return f"'sha256-{base64.b64encode(digest).decode('ascii')}'"


CONTENT_SECURITY_POLICY: Final = (
    "default-src 'none'; "
    f"style-src {_source_hash(STYLE)}; "
    f"script-src {_source_hash(SCRIPT)} {_source_hash(COMMAND_SCRIPT)}; "
    "connect-src 'self'; "
    "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)
PAGE_HEADERS: Final = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": CONTENT_SECURITY_POLICY,
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
}


def readable_time(timestamp: str) -> str:
    """``timestamp`` (UTC ISO-8601) in Paris time, as ``28 September 2026, 14:05``.

    The month is spelled in English whatever the machine's locale; a value that is not a
    timestamp is returned as it is.
    """
    try:
        moment = datetime.fromisoformat(timestamp)
    except ValueError:
        return timestamp
    if moment.tzinfo is None:
        return timestamp
    local = moment.astimezone(PAGE_TIMEZONE)
    return f"{local.day} {MONTHS[local.month - 1]} {local.year}, {local:%H:%M}"


def _document(title: str, body: str, *, script: bool = False, extra: str = "") -> str:
    source = SCRIPT if script else extra
    tail = f"<script>{source}</script>" if source else ""
    return (
        "<!DOCTYPE html>\n"
        '<html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{escape(title)}</title><style>{STYLE}</style></head>"
        f"<body><h1>{escape(title)}</h1>{body}{tail}</body></html>\n"
    )


def _tone_flags(violations: tuple[ToneViolation, ...]) -> str:
    """The tone flags section; nothing when there is no flag."""
    if not violations:
        return ""
    items = "".join(
        f"<li>{escape(TONE_LABELS[violation.rule])}: <code>{escape(violation.phrase)}</code></li>"
        for violation in violations
    )
    return (
        f'<section class="alert" aria-labelledby="tone-flags"><h2 id="tone-flags">'
        f"{escape(TONE_HEADING)}</h2><p>{escape(TONE_NOTE)}</p><ul>{items}</ul></section>"
    )


def _missing_keywords(keywords: tuple[str, ...]) -> str:
    """The missing keywords section; nothing when no keyword is missing."""
    if not keywords:
        return ""
    items = "".join(f"<li><code>{escape(keyword)}</code></li>" for keyword in keywords)
    return (
        f'<section class="alert" aria-labelledby="missing-keywords"><h2 id="missing-keywords">'
        f"{escape(KEYWORDS_HEADING)}</h2><p>{escape(KEYWORDS_NOTE)}</p><ul>{items}</ul>"
        "</section>"
    )


def _pdf_note(pdf_host_path: str) -> str:
    """Where the ``.pdf`` goes, after the ``.docx``'s path."""
    if not pdf_host_path:
        return ", with a PDF of the same CV beside it"
    return f", with a PDF of the same CV at <code>{escape(pdf_host_path)}</code>"


def _structure(regularity: SectionRegularity) -> str:
    """The structure line, then the failed checks by name when a check failed."""
    line = STRUCTURE_LINE.format(passed=regularity.passed, checks=regularity.checks)
    failed = ""
    if regularity.failed:
        items = "".join(f"<li>{escape(CHECK_LABELS[code])}</li>" for code in regularity.failed)
        failed = f"<p>{escape(STRUCTURE_FAILED)}</p><ul>{items}</ul>"
    return f'<section aria-label="Structure"><p>{escape(line)}</p>{failed}</section>'


def render_package_page(
    offer: Offer,
    adaptation: Adaptation,
    block: str,
    host_path: str,
    pdf_host_path: str = "",
    *,
    version: int = 1,
    created: bool = True,
) -> str:
    """Render the page of ``offer``'s package; nothing is written.

    Args:
        offer: The Offer.
        adaptation: The adaptation packaged, for its language, its date, its tone flags and
            its missing keywords.
        block: The clipboard block's text.
        host_path: Where the Copy button exports the CV's ``.docx``, on the host.
        pdf_host_path: Where it exports its ``.pdf``, on the host; ``""`` when not known.
        version: The package version the Copy button freezes.
        created: Whether that is a new version, rather than the latest reused.

    Returns:
        A complete HTML document.
    """
    title = f"Offer #{offer.display_no} package"
    source = API_PACKAGE_PATH.format(ref=offer.display_no)
    language = language_name(adaptation.target_language)
    note = NEW_VERSION_NOTE if created else SAME_VERSION_NOTE
    body = (
        f"<p>{escape(offer.title)} at {escape(offer.company)}</p>"
        f"<p>Adapted CV in {escape(language)} ({escape(adaptation.target_language)}), "
        f"adapted {escape(readable_time(adaptation.created_at))} (Paris time); "
        "Copy exports it to "
        f"<code>{escape(host_path)}</code>{_pdf_note(pdf_host_path)}</p>"
        f'<p class="check">{escape(PASSED_NOTE)}</p>'
        f'<p id="version">{escape(note.format(version=version))}</p>'
        f'<p class="note">{escape(MARKER_NOTE)}</p>'
        f"{_structure(section_regularity(adaptation.cv_document))}"
        f'<pre id="block">{escape(block)}</pre>'
        f"{_tone_flags(adaptation.tone_violations)}"
        f"{_missing_keywords(adaptation.missing_keywords)}"
        f'<button id="copy" type="button" data-src="{escape(source)}">{COPY_LABEL}</button>'
        '<p id="status" role="status" aria-live="polite"></p>'
    )
    return _document(title, body, script=True)


def render_unavailable_page(code: str, message: str) -> str:
    """Render the inline error shown instead of a package: its code and message, no script."""
    body = f'<p class="error" role="alert">{escape(code)}: {escape(message)}</p>'
    return _document(UNAVAILABLE_TITLE, body, script=False)


def cv_text(document: CvDocument) -> str:
    """``document`` as plain text, section by section, for reading on the page."""
    header = document.header
    lines = [
        part
        for part in (header.name, header.headline, header.location_text, *header.contacts)
        if part
    ]
    if document.summary:
        lines += ["", *document.summary]
    for item in document.experience:
        position = PART_SEPARATOR.join(part for part in (item.role, item.employer) if part)
        lines += ["", f"{position} ({item.period_text})" if item.period_text else position]
        lines += [f"- {bullet}" for bullet in item.bullets]
        if item.technologies:
            lines.append(", ".join(item.technologies))
    for credential in (*document.education, *document.certifications):
        parts = (credential.title, credential.issuer, credential.period_text)
        lines += ["", PART_SEPARATOR.join(part for part in parts if part)]
    if document.languages:
        lines.append("")
        lines += [
            f"{language.name} ({language.level})" if language.level else language.name
            for language in document.languages
        ]
    return "\n".join(lines)


def _rejection_lists(rejection: Rejection) -> str:
    """The quoted fabrications, then the dropped claims; a section only when it has items."""
    parts: list[str] = []
    if rejection.findings:
        items = "".join(
            f"<li><code>{escape(finding.text)}</code> ({escape(finding.kind.value)}: "
            f"{escape(REASON_LABELS[finding.reason])})</li>"
            for finding in rejection.findings
        )
        parts.append(f"<h2>{escape(FABRICATIONS_HEADING)}</h2><ul>{items}</ul>")
    if rejection.drops:
        items = "".join(
            f"<li><code>{escape(claim.text)}</code> ({escape(claim.kind.value)})</li>"
            for claim in rejection.drops
        )
        parts.append(f"<h2>{escape(DROPS_HEADING)}</h2><ul>{items}</ul>")
    return "".join(parts)


def _rejection_title(rejection: Rejection) -> str:
    """The title template: the claim check's, the language check's, or both."""
    if rejection.detected_language is None:
        return REJECTED_TITLE
    return BOTH_REJECTED_TITLE if rejection.claims_failed else LANGUAGE_REJECTED_TITLE


def _rejection_banners(rejection: Rejection) -> str:
    """The language banner when the language check failed, the claim banner when claims did."""
    parts: list[str] = []
    detected = rejection.detected_language
    if detected is not None:
        banner = LANGUAGE_BANNER.format(
            detected=language_name(detected),
            target=language_name(rejection.target_language),
        )
        parts.append(f"<p>{escape(banner)}</p>")
    if detected is None or rejection.claims_failed:
        parts.append(f"<p>{escape(REJECTED_BANNER)}</p>")
    return "".join(parts)


def render_rejection_page(offer: Offer, rejection: Rejection) -> str:
    """Render the rejection of ``offer``'s adaptation: why, the ungated CV, and the retry.

    Nothing is written, and nothing on the page exports or copies the CV.

    Args:
        offer: The Offer.
        rejection: The stored rejection.

    Returns:
        A complete HTML document.
    """
    title = _rejection_title(rejection).format(display_no=offer.display_no)
    command = RETRY_COMMAND.format(display_no=offer.display_no)
    body = (
        f"<p>{escape(offer.title)} at {escape(offer.company)}</p>"
        f'<div class="alert" role="alert">{_rejection_banners(rejection)}'
        f"{_rejection_lists(rejection)}</div>"
        f"<h2>{escape(RETRY_HEADING)}</h2><p>{escape(RETRY_NOTE)}</p>"
        f'<pre id="command">{escape(command)}</pre>'
        f'<button id="copy-command" type="button">{escape(COPY_COMMAND_LABEL)}</button>'
        '<p id="status" role="status" aria-live="polite"></p>'
        f"<h2>{escape(UNGATED_HEADING)}</h2><p>{escape(UNGATED_NOTE)}</p>"
        f'<pre id="ungated">{escape(cv_text(rejection.cv_document))}</pre>'
    )
    return _document(title, body, extra=COMMAND_SCRIPT)
