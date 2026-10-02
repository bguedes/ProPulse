"""HTML as plain text, and the JSON-LD a page carries (ADR-0010, story 8.4a).

Parsed with the standard library's :class:`html.parser.HTMLParser`, never executed and never
fetched further. :func:`html_to_text` keeps the text a reader sees: block elements become line
breaks (a blank line around a paragraph, a line break before a list item), runs of whitespace
collapse to one space and blank lines to one, entities are decoded, and ``script``, ``style``,
``noscript``, ``template``, ``svg`` and ``head`` are dropped. :func:`page_text` is the visible
text of a page: its ``<main>``, or without one its ``<body>`` minus ``nav``, ``header`` and
``footer``. :func:`json_ld_blocks` returns the raw content of every
``<script type="application/ld+json">``. Nothing here fetches or logs.

This is the one module allowed to import ``html.parser`` (an import-linter contract).
"""

import html
import re
from html.parser import HTMLParser
from typing import Final

PARAGRAPH_TAGS: Final = frozenset(
    {"address", "article", "aside", "blockquote", "div", "dl", "figcaption", "figure"}
    | {"footer", "form", "h1", "h2", "h3", "h4", "h5", "h6", "header", "hr", "main", "nav"}
    | {"ol", "p", "pre", "section", "table", "ul"}
)
"""Elements set apart by a blank line."""
LINE_TAGS: Final = frozenset({"br", "li", "tr", "dt", "dd"})
"""Elements that start a line of their own."""
CELL_TAGS: Final = frozenset({"td", "th"})
"""Table cells, kept apart by a space."""
HIDDEN_TAGS: Final = frozenset({"script", "style", "noscript", "template", "head", "svg"})
"""Elements whose content is never text a reader sees."""
CHROME_TAGS: Final = frozenset({"nav", "header", "footer"})
"""A page's navigation and frame, dropped from its ``<body>`` text."""
MAIN_TAG: Final = "main"
SCRIPT_TAG: Final = "script"
LD_JSON_TYPE: Final = "application/ld+json"
PARAGRAPH: Final = "\n\n"
LINE: Final = "\n"
CELL: Final = " "
_SPACES: Final = re.compile(r"[^\S\n]+")
_WHITESPACE: Final = re.compile(r"\s+")
_BLANK_LINES: Final = re.compile(r"\n{3,}")


def _break_before(tag: str) -> str:
    """What starting ``tag`` puts in the text: a blank line, a line break, a space or nothing."""
    if tag in PARAGRAPH_TAGS:
        return PARAGRAPH
    if tag in LINE_TAGS:
        return LINE
    return CELL if tag in CELL_TAGS else ""


def _is_ld_json(attrs: list[tuple[str, str | None]]) -> bool:
    """Whether a ``script`` tag's ``type`` is ``application/ld+json`` (parameters ignored)."""
    for name, value in attrs:
        if name == "type" and value is not None:
            return value.split(";", 1)[0].strip().casefold() == LD_JSON_TYPE
    return False


class _TextParser(HTMLParser):
    """Collects the visible text: all of it, outside the chrome, inside ``<main>``; and JSON-LD."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.text: list[str] = []
        self.body: list[str] = []
        self.main: list[str] = []
        self.ld_json: list[str] = []
        self._hidden = 0
        self._chrome = 0
        self._main = 0
        self._ld: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == SCRIPT_TAG and self._ld is None and _is_ld_json(attrs):
            self._ld = []
        if tag in HIDDEN_TAGS:
            self._hidden += 1
            return
        if tag in CHROME_TAGS:
            self._chrome += 1
        if tag == MAIN_TAG:
            self._main += 1
        self._emit(_break_before(tag))

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag not in HIDDEN_TAGS:
            self._emit(_break_before(tag))

    def handle_endtag(self, tag: str) -> None:
        if tag == SCRIPT_TAG and self._ld is not None:
            self.ld_json.append("".join(self._ld))
            self._ld = None
        if tag in HIDDEN_TAGS:
            self._hidden = max(0, self._hidden - 1)
            return
        if tag in PARAGRAPH_TAGS:
            self._emit(PARAGRAPH)
        if tag in CHROME_TAGS:
            self._chrome = max(0, self._chrome - 1)
        if tag == MAIN_TAG:
            self._main = max(0, self._main - 1)

    def handle_data(self, data: str) -> None:
        if self._ld is not None:
            self._ld.append(data)
            return
        self._emit(_WHITESPACE.sub(" ", data))

    def _emit(self, text: str) -> None:
        if self._hidden or not text:
            return
        self.text.append(text)
        if self._main:
            self.main.append(text)
        if not self._chrome:
            self.body.append(text)


def _parse(markup: str) -> _TextParser:
    parser = _TextParser()
    parser.feed(markup)
    parser.close()
    return parser


def tidy(text: str) -> str:
    """``text`` with spaces collapsed in each line, lines stripped and blank lines kept to one."""
    lines = (_SPACES.sub(" ", line).strip() for line in text.replace("\r", "\n").split("\n"))
    return _BLANK_LINES.sub(PARAGRAPH, "\n".join(lines)).strip()


def html_to_text(markup: str) -> str:
    """The plain text of an HTML fragment or page.

    A fragment whose markup was itself escaped (``&lt;p&gt;``, as Greenhouse's ``content`` and
    some JSON-LD descriptions are) is unescaped once first, so its tags are read as tags.
    """
    source = html.unescape(markup) if "<" not in markup and "&lt;" in markup else markup
    return tidy("".join(_parse(source).text))


def escaped_html_to_text(markup: str) -> str:
    """The plain text of an HTML fragment whose markup is entity-escaped (Greenhouse)."""
    return tidy("".join(_parse(html.unescape(markup)).text))


def page_text(markup: str) -> str:
    """A page's visible text: its ``<main>``, else its ``<body>`` minus nav, header, footer."""
    parser = _parse(markup)
    main = tidy("".join(parser.main))
    return main or tidy("".join(parser.body))


def json_ld_blocks(markup: str) -> tuple[str, ...]:
    """The raw content of each ``<script type="application/ld+json">`` of a page, in order."""
    return tuple(_parse(markup).ld_json)
