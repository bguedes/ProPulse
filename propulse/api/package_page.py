"""The package page of the thin slice (story 3.1): a server-rendered Python string, like the gate.

Rendering the page writes nothing. It shows the clipboard block in a ``<pre>``, the adaptation's
language and date (Paris time, as ``28 September 2026, 14:05``), a reminder to open and check
the file before uploading it, and a **Copy** button. The button sends
``POST /api/offers/{ref}/package`` with ``X-ProPulse-Client: page``, which exports the file and
answers the block, so the file and the text describe the same adaptation. The browser owns the
clipboard (AD-15): with ``ClipboardItem``, the write starts inside the click and receives the
block as a promise, so a slow export or Safari's strict user-activation rule cannot void it;
without it, the page falls back to fetching, then ``writeText``. On success the page says
``Copied to clipboard. CV exported to <path>``; on failure, a JSON error or a reply that is not
JSON (the gate's page, for instance), it shows a readable error inline.

Every value that reaches the page is HTML-escaped. The page loads no external asset and makes
no other network call: its one style and its one script are inline, and the
``Content-Security-Policy`` header allows exactly those two, by hash, plus same-origin
``fetch``.
"""

import base64
import hashlib
from datetime import datetime
from html import escape
from typing import Final
from zoneinfo import ZoneInfo

from propulse.domain.adaptation import Adaptation
from propulse.domain.offers import Offer

API_PACKAGE_PATH: Final = "/api/offers/{ref}/package"
COPY_LABEL: Final = "Copy"
UNAVAILABLE_TITLE: Final = "The package is not available"
COPIED_PREFIX: Final = "Copied to clipboard. CV exported to "
COPY_FAILED_PREFIX: Final = "Copy failed: "
CHECK_NOTE: Final = (
    "Open the file and check it before uploading it: no fidelity check has run on this "
    "adapted CV yet."
)
LANGUAGE_NAMES: Final = {"en": "English", "fr": "French"}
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
    "@media (prefers-color-scheme:dark){body{color:#eee;background:#161616}"
    "pre{border-color:#444}.error{color:#ff6b6b}}"
)
SCRIPT: Final = (
    "(function(){"
    'var b=document.getElementById("copy"),s=document.getElementById("status"),path="";'
    'function fail(m){s.className="error";s.textContent="' + COPY_FAILED_PREFIX + '"+m;}'
    'function done(){s.className="";s.textContent="' + COPIED_PREFIX + '"+path;}'
    "function load(){"
    'return fetch(b.getAttribute("data-src"),{method:"POST",cache:"no-store",'
    'credentials:"same-origin",headers:{"X-ProPulse-Client":"page"}})'
    ".then(function(r){return r.text().then(function(t){var e;"
    "try{e=JSON.parse(t);}catch(x){throw new Error("
    '"ProPulse answered "+r.status+" without a package: reload the page, then retry");}'
    "if(!e||e.ok!==true||!e.data){var x=e&&e.error;"
    'throw new Error(x?x.code+": "+x.message:"the package could not be read");}'
    "path=e.data.host_path;return e.data.block;});});}"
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


def _source_hash(source: str) -> str:
    digest = hashlib.sha256(source.encode("utf-8")).digest()
    return f"'sha256-{base64.b64encode(digest).decode('ascii')}'"


CONTENT_SECURITY_POLICY: Final = (
    "default-src 'none'; "
    f"style-src {_source_hash(STYLE)}; "
    f"script-src {_source_hash(SCRIPT)}; "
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


def _document(title: str, body: str, *, script: bool) -> str:
    tail = f"<script>{SCRIPT}</script>" if script else ""
    return (
        "<!DOCTYPE html>\n"
        '<html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{escape(title)}</title><style>{STYLE}</style></head>"
        f"<body><h1>{escape(title)}</h1>{body}{tail}</body></html>\n"
    )


def render_package_page(offer: Offer, adaptation: Adaptation, block: str, host_path: str) -> str:
    """Render the page of ``offer``'s package; nothing is written.

    Args:
        offer: The Offer.
        adaptation: The adaptation packaged, for its language and date.
        block: The clipboard block's text.
        host_path: Where the Copy button exports the CV, on the host.

    Returns:
        A complete HTML document.
    """
    title = f"Offer #{offer.display_no} package"
    source = API_PACKAGE_PATH.format(ref=offer.display_no)
    language = LANGUAGE_NAMES.get(adaptation.target_language, adaptation.target_language)
    body = (
        f"<p>{escape(offer.title)} at {escape(offer.company)}</p>"
        f"<p>Adapted CV in {escape(language)} ({escape(adaptation.target_language)}), "
        f"adapted {escape(readable_time(adaptation.created_at))} (Paris time); "
        "Copy exports it to "
        f"<code>{escape(host_path)}</code></p>"
        f'<p class="check">{escape(CHECK_NOTE)}</p>'
        f'<pre id="block">{escape(block)}</pre>'
        f'<button id="copy" type="button" data-src="{escape(source)}">{COPY_LABEL}</button>'
        '<p id="status" role="status" aria-live="polite"></p>'
    )
    return _document(title, body, script=True)


def render_unavailable_page(code: str, message: str) -> str:
    """Render the inline error shown instead of a package: its code and message, no script."""
    body = f'<p class="error" role="alert">{escape(code)}: {escape(message)}</p>'
    return _document(UNAVAILABLE_TITLE, body, script=False)
