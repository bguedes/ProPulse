"""A fake Playwright seam for the form driver: browser, context, page and locator doubles.

The page is a small DOM parsed from the same fixture HTML the browser tests serve, and the
locator understands exactly the selectors the driver writes: tag names, ``.class``, ``[attr]``,
``[attr=value]`` / ``[attr="value"]`` (and ``*=``, ``^=``), ``:not(tag)``, comma lists, and the
driver's XPath constants. Every method the driver may call is recorded, with the element it
targeted, so a test can assert what was called on what. Any other attribute raises, so a
banned call fails loudly.
"""

import re
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from playwright.sync_api import Error as PlaywrightError

from companion.driver import _dom, _scope, _walls

FORMS = Path(__file__).resolve().parents[2] / "fixtures" / "forms"
VOID = frozenset({"input", "meta", "link", "br", "img", "hr", "source"})


@dataclass(eq=False)
class El:
    """One element of the fake DOM."""

    tag: str
    attrs: dict[str, str]
    parent: "El | None" = None
    children: list["El"] = field(default_factory=list)
    texts: list[str] = field(default_factory=list)
    checked: bool = False
    value: str = ""

    def ancestors(self) -> Iterator["El"]:
        node = self.parent
        while node is not None:
            yield node
            node = node.parent

    def descendants(self) -> Iterator["El"]:
        for child in self.children:
            yield child
            yield from child.descendants()

    def text(self) -> str:
        if self.tag in {"script", "style"}:
            return ""
        parts = list(self.texts) + [child.text() for child in self.children]
        return " ".join(part for part in parts if part.strip())

    def hidden(self) -> bool:
        node: El | None = self
        while node is not None:
            hidden_input = node.tag == "input" and node.attrs.get("type") == "hidden"
            if "hidden" in node.attrs or hidden_input:
                return True
            node = node.parent
        return False

    def describe(self) -> str:
        key = self.attrs.get("id") or self.attrs.get("name") or self.text()[:20]
        return f"{self.tag}:{key}"


class _Builder(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = El("#document", {})
        self.current = self.root

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        element = El(tag, {name: value or "" for name, value in attrs}, parent=self.current)
        self.current.children.append(element)
        if tag not in VOID:
            self.current = element

    def handle_endtag(self, tag: str) -> None:
        node: El | None = self.current
        while node is not None and node.tag != tag:
            node = node.parent
        if node is not None and node.parent is not None:
            self.current = node.parent

    def handle_data(self, data: str) -> None:
        self.current.texts.append(data)


def parse(html: str) -> El:
    builder = _Builder()
    builder.feed(html)
    return builder.root


# --------------------------------------------------------------------------- selectors

_ATTR = re.compile(r'\[([\w-]+)(?:([*^]?=)("(?:[^"\\]|\\.)*"|[^\]]+))?\]')
_CLASS = re.compile(r"\.([\w-]+)")
_NOT = re.compile(r":not\(([\w-]+)\)")
_TAG = re.compile(r"^([a-z][\w-]*)")


def _unquote(raw: str) -> str:
    if raw.startswith('"'):
        return re.sub(r"\\(.)", r"\1", raw[1:-1])
    return raw


def _compare(actual: str, operator: str, wanted: str) -> bool:
    if operator == "*=":
        return wanted in actual
    if operator == "^=":
        return actual.startswith(wanted)
    return actual == wanted


def _matches(element: El, compound: str) -> bool:
    tag = _TAG.match(compound)
    if tag and element.tag != tag.group(1):
        return False
    for name, operator, raw in _ATTR.findall(compound):
        if name not in element.attrs:
            return False
        if raw and not _compare(element.attrs[name], operator, _unquote(raw)):
            return False
    classes = element.attrs.get("class", "").split()
    if any(wanted not in classes for wanted in _CLASS.findall(_ATTR.sub("", compound))):
        return False
    return all(element.tag != excluded for excluded in _NOT.findall(compound))


def _split(selector: str) -> list[str]:
    parts, depth, current = [], 0, ""
    for char in selector:
        if char in "([":
            depth += 1
        elif char in ")]":
            depth -= 1
        if char == "," and depth == 0:
            parts.append(current.strip())
            current = ""
        else:
            current += char
    parts.append(current.strip())
    return parts


def select(root: El, selector: str) -> list[El]:
    """The descendants of ``root`` matching ``selector``, in document order."""
    compounds = _split(selector)
    return [el for el in root.descendants() if any(_matches(el, c) for c in compounds)]


def _has_handler(element: El) -> bool:
    return any(name.startswith("on") for name in element.attrs)


_IN_FORM = re.compile(re.escape(_scope.IN_FORM).replace(r"\{index\}", r"(\d+)"))
_HEADINGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6", "p"})
_CONTROLS = frozenset({"input", "select", "textarea"})


def _root(element: El) -> El:
    node = element
    while node.parent is not None:
        node = node.parent
    return node


def _in_form(element: El, index: int) -> list[El]:
    forms = [el for el in _root(element).descendants() if el.tag == "form"]
    nearest = next((a for a in element.ancestors() if a.tag == "form"), None)
    if nearest is None or nearest not in forms:
        return []
    return [nearest] if forms.index(nearest) == index else []


def _standalone(el: El) -> bool:
    if el.tag in _HEADINGS:
        return True
    return (
        el.tag == "label"
        and "for" not in el.attrs
        and not any(d.tag in _CONTROLS for d in el.descendants())
    )


def _preceding_question(element: El) -> list[El]:
    before: list[El] = []
    ancestors = set(map(id, element.ancestors()))
    for el in _root(element).descendants():
        if el is element:
            break
        if id(el) not in ancestors and _standalone(el):
            before.append(el)
    return before[-1:]


def _xpath(element: El, selector: str) -> list[El]:
    if selector == _dom.WRAPPING_LABEL:
        return [a for a in element.ancestors() if a.tag == "label"][:1]
    if selector == _dom.GROUP_LEGEND:
        fieldset = next((a for a in element.ancestors() if a.tag == "fieldset"), None)
        legends = [] if fieldset is None else [c for c in fieldset.children if c.tag == "legend"]
        return legends[:1]
    found_form = _IN_FORM.fullmatch(selector)
    if found_form is not None:
        return _in_form(element, int(found_form.group(1)))
    if selector == _scope.IN_MAIN:
        return [a for a in element.ancestors() if a.tag == "main"]
    if selector == _dom.PRECEDING_QUESTION:
        return _preceding_question(element)
    if selector == _dom.ROLE_GROUP:
        groups = [a for a in element.ancestors() if a.attrs.get("role") in {"radiogroup", "group"}]
        return groups[:1]
    for tag, self_selector in _dom.SELF_OF.items():
        if selector == self_selector:
            css = _dom.CATEGORY_SELECTORS[tag]
            return [element] if any(_matches(element, c) for c in _split(css)) else []
    if selector == _dom.ACTION_ANCESTOR:
        return [
            a
            for a in element.ancestors()
            if a.tag in {"button", "a"} or a.attrs.get("role") in {"button", "link"}
        ]
    if selector == _dom.INLINE_HANDLER:
        return [a for a in (element, *element.ancestors()) if _has_handler(a)]
    if selector == _dom.OWN_INLINE_HANDLER:
        return [element] if _has_handler(element) else []
    if selector == _dom.IN_DOCUMENT:
        if any(a.tag == "template" and "shadowrootmode" in a.attrs for a in element.ancestors()):
            return []  # XPath stops at a shadow root
        return [a for a in element.ancestors() if a.tag == "html"]
    if selector == _walls.SUBMIT_BOUND:
        bound = element.tag in {"button", "input"} or "data-callback" in element.attrs
        return [element] if bound else []
    if selector == _walls.PAGE_CHROME:
        chrome = {"header", "footer", "nav"}
        roles = {"banner", "contentinfo", "navigation"}
        return [a for a in element.ancestors() if a.tag in chrome or a.attrs.get("role") in roles]
    raise AssertionError(f"the fake knows no XPath {selector!r}")


# --------------------------------------------------------------------------- the doubles


@dataclass
class Call:
    """One recorded driver call on an element."""

    method: str
    target: str
    argument: object = None
    kwargs: dict[str, Any] = field(default_factory=dict)


class FakeLocator:
    """A Playwright ``Locator`` double over the fake DOM."""

    def __init__(self, page: "FakePage", resolve: Callable[[], list[El]]) -> None:
        self._page = page
        self._resolve = resolve

    def __getattr__(self, name: str) -> Any:  # noqa: ANN401 - any other call is a test failure
        raise AssertionError(f"the driver called Locator.{name}, which the fake does not allow")

    def _one(self) -> El:
        self._page.check_open()
        found = self._resolve()
        if len(found) != 1:
            raise PlaywrightError(f"strict mode: {len(found)} elements")
        return found[0]

    def count(self) -> int:
        self._page.check_open()
        return len(self._resolve())

    def nth(self, index: int) -> "FakeLocator":
        return FakeLocator(self._page, lambda: self._resolve()[index : index + 1])

    @property
    def first(self) -> "FakeLocator":
        return self.nth(0)

    def wait_for(self, *, state: str, timeout: float) -> None:
        self._page.waits.append((state, timeout))
        if self.count() == 0:
            raise PlaywrightError("Timeout waiting for locator")

    def locator(self, selector: str) -> "FakeLocator":
        def resolve() -> list[El]:
            found = self._resolve()
            if not found:
                return []
            if selector.startswith("xpath="):
                return [el for el in _xpath(found[0], selector) if el is not None]
            return select(found[0], selector)

        return FakeLocator(self._page, resolve)

    def get_attribute(self, name: str, *, timeout: float | None = None) -> str | None:
        element = self._one()
        self._page.reads += 1
        return element.attrs.get(name)

    def inner_text(self, *, timeout: float | None = None) -> str:
        element = self._one()
        if self._page.raise_on_text:
            raise PlaywrightError("inner_text failed")
        return element.text()

    def is_visible(self, *, timeout: float | None = None) -> bool:
        return not self._one().hidden()

    def _record(self, method: str, argument: object, **kwargs: Any) -> El:  # noqa: ANN401
        element = self._one()
        self._page.calls.append(Call(method, element.describe(), argument, kwargs))
        self._page.log.append(("call", method))
        hook = self._page.on_call
        if hook is not None:
            hook(method, element)
        return element

    def fill(self, value: str, *, timeout: float | None = None) -> None:
        self._record("fill", value, timeout=timeout).value = value

    def select_option(self, value: str, *, timeout: float | None = None) -> None:
        self._record("select_option", value, timeout=timeout).value = value

    def set_input_files(self, files: str, *, timeout: float | None = None) -> None:
        self._record("set_input_files", files, timeout=timeout)

    def set_checked(self, checked: bool, *, timeout: float | None = None) -> None:
        self._record("set_checked", checked, timeout=timeout).checked = checked


@dataclass
class FakeResponse:
    ok: bool = True


@dataclass
class FakeRequest:
    method: str
    url: str
    navigation: bool = False
    frame: Any = None

    def is_navigation_request(self) -> bool:
        return self.navigation


class FakePopup:
    """A popup the page opened: its URL, its listeners, and whether the driver closed it."""

    def __init__(self, url: str = "about:blank") -> None:
        self.url = url
        self.closed = False
        self.listeners: dict[str, list[Callable[[Any], None]]] = {}
        self.main_frame = FakeMainFrame(self)  # type: ignore[arg-type]

    def on(self, event: str, handler: Callable[[Any], None]) -> None:
        assert event == "request", event
        self.listeners.setdefault(event, []).append(handler)

    def emit(self, event: str, payload: Any) -> None:  # noqa: ANN401
        for handler in self.listeners.get(event, []):
            handler(payload)

    def close(self) -> None:
        self.closed = True


def _frame_url(base: str, frame: El) -> str:
    src = frame.attrs.get("src", "")
    return src if "://" in src else f"{base}{src}"


class FakeFrame:
    """A child frame: its own document, the element that holds it, and its parent frame."""

    def __init__(
        self,
        page: "FakePage",
        root: El,
        url: str,
        element: El | None = None,
        parent: Any = None,  # noqa: ANN401 - a FakeFrame or the page's main frame
    ) -> None:
        self._page = page
        self.root = root
        self.url = url
        self.element = element if element is not None else El("iframe", {})
        self.parent_frame = parent if parent is not None else page.main_frame
        self.child_frames: list[FakeFrame] = []

    def frame_element(self) -> FakeLocator:
        return FakeLocator(self._page, lambda: [self.element])

    def locator(self, selector: str) -> FakeLocator:
        return FakeLocator(self._page, lambda: select(self.root, selector))


class FakeMainFrame:
    def __init__(self, page: "FakePage") -> None:
        self._page = page
        self.parent_frame = None

    @property
    def url(self) -> str:
        return self._page.url

    @property
    def child_frames(self) -> list[FakeFrame]:
        return self._page.frames_now


class FakePage:
    """A Playwright ``Page`` double: one fixture document, its calls, and whether it is closed."""

    def __init__(
        self, pages: dict[str, str], *, fail_goto: bool = False, status_ok: bool = True
    ) -> None:
        self._pages = pages
        self._fail_goto = fail_goto
        self._status_ok = status_ok
        self.root = El("#document", {})
        self.calls: list[Call] = []
        self.log: list[tuple[str, str]] = []
        self.visits: list[tuple[str, dict[str, Any]]] = []
        self.closed = threading.Event()
        self.reads = 0
        self.raise_on_text = False
        self.close_on_goto = False
        self.on_call: Callable[[str, El], None] | None = None
        self.on_settle: Callable[[], None] | None = None
        self.redirects: dict[str, str] = {}
        self.hops: dict[str, list[str]] = {}
        self.listeners: dict[str, list[Callable[[Any], None]]] = {}
        self.waits: list[tuple[str, float]] = []
        self.settles: list[float] = []
        self.url = "about:blank"
        self.frames_now: list[FakeFrame] = []
        self.main_frame = FakeMainFrame(self)

    def __getattr__(self, name: str) -> Any:  # noqa: ANN401 - any other call is a test failure
        raise AssertionError(f"the driver called Page.{name}, which the fake does not allow")

    def check_open(self) -> None:
        if self.closed.is_set():
            raise PlaywrightError("Target page, context or browser has been closed")

    def goto(self, url: str, **kwargs: Any) -> FakeResponse:  # noqa: ANN401
        self.visits.append((url, kwargs))
        for hop in self.hops.get(url, ()):  # the navigation requests a redirect chain sends
            self.emit("request", FakeRequest("GET", hop, navigation=True, frame=self.main_frame))
        if self.close_on_goto:
            self.closed.set()
        self.check_open()
        url = self.redirects.get(url, url)
        if self._fail_goto or url not in self._pages:
            raise PlaywrightError("net::ERR_CONNECTION_REFUSED")
        self.url = url
        self.root = parse(self._pages[url])
        base = url.rsplit("/", 1)[0]
        self.frames_now = [
            FakeFrame(
                self,
                parse(self._pages.get(_frame_url(base, frame), "")),
                _frame_url(base, frame),
                frame,
            )
            for frame in select(self.root, "iframe")
        ]
        self.emit("framenavigated", self.main_frame)
        return FakeResponse(ok=self._status_ok)

    @property
    def context(self) -> "FakePage":
        """The browser context's events are the page's own in the fake."""
        return self

    @property
    def frames(self) -> list[Any]:
        nested = [child for frame in self.frames_now for child in frame.child_frames]
        return [self.main_frame, *self.frames_now, *nested]

    def title(self) -> str:
        self.check_open()
        heads = [el for el in self.root.descendants() if el.tag == "head"]
        titles = [el for head in heads[:1] for el in head.descendants() if el.tag == "title"]
        return titles[0].text().strip() if titles else ""

    def on(self, event: str, handler: Callable[[Any], None]) -> None:
        assert event in {"request", "framenavigated", "popup"}, event
        self.listeners.setdefault(event, []).append(handler)

    def emit(self, event: str, payload: Any) -> None:  # noqa: ANN401
        for handler in self.listeners.get(event, []):
            handler(payload)

    def wait_for_timeout(self, timeout: float) -> None:
        self.check_open()
        self.settles.append(timeout)
        if self.on_settle is not None:
            self.on_settle()

    def locator(self, selector: str) -> FakeLocator:
        self.log.append(("locator", selector))
        return FakeLocator(self, lambda: select(self.root, selector))

    def is_closed(self) -> bool:
        return self.closed.is_set()

    def close_by_hand(self) -> None:
        self.closed.set()

    def close(self) -> None:
        self.closed.set()


class FakeContext:
    def __init__(self, page: FakePage, *, fail_new_page: bool = False) -> None:
        self.page = page
        self.closed = False
        self._fail_new_page = fail_new_page
        self.routes: list[tuple[Callable[[str], bool], Callable[[Any], None]]] = []

    def __getattr__(self, name: str) -> Any:  # noqa: ANN401
        raise AssertionError(f"the driver called BrowserContext.{name}")

    def route(self, matcher: Callable[[str], bool], handler: Callable[[Any], None]) -> None:
        self.routes.append((matcher, handler))

    def new_page(self) -> FakePage:
        if self._fail_new_page:
            raise PlaywrightError("new_page failed")
        return self.page

    def close(self) -> None:
        self.closed = True


class FakeBrowser:
    def __init__(self, page: FakePage, **context_options: Any) -> None:  # noqa: ANN401
        self.page = page
        self.contexts: list[tuple[dict[str, Any], FakeContext]] = []
        self.connected = True
        self.closed = threading.Event()
        self._context_options = context_options

    def __getattr__(self, name: str) -> Any:  # noqa: ANN401
        raise AssertionError(f"the driver called Browser.{name}")

    def new_context(self, **kwargs: Any) -> FakeContext:  # noqa: ANN401
        context = FakeContext(self.page, **self._context_options)
        self.contexts.append((kwargs, context))
        return context

    def is_connected(self) -> bool:
        return self.connected

    def close(self) -> None:
        self.closed.set()


class FakeLauncher:
    """The launcher seam: each call yields a fresh fake browser around ``page_factory()``."""

    def __init__(
        self,
        page_factory: Callable[[], FakePage],
        *,
        fail: BaseException | None = None,
        fail_close: bool = False,
        **context_options: Any,  # noqa: ANN401
    ) -> None:
        self._page_factory = page_factory
        self._fail = fail
        self._fail_close = fail_close
        self._context_options = context_options
        self.browsers: list[FakeBrowser] = []
        self.threads: list[str] = []

    @contextmanager
    def _session(self) -> Iterator[FakeBrowser]:
        self.threads.append(threading.current_thread().name)
        if self._fail is not None:
            raise self._fail
        browser = FakeBrowser(self._page_factory(), **self._context_options)
        self.browsers.append(browser)
        try:
            yield browser
        finally:
            browser.close()
            if self._fail_close:
                raise PlaywrightError("close failed")

    def __call__(self) -> Any:  # noqa: ANN401
        return self._session()


def fixture_pages(base: str = "http://127.0.0.1:8765") -> dict[str, str]:
    """Every fixture form, keyed by the URL the fake page answers it on."""
    return {
        f"{base}/{path.name}": path.read_text(encoding="utf-8") for path in FORMS.glob("*.html")
    }
