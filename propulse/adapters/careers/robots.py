"""One host's ``robots.txt`` as the careers fetcher obeys it (RFC 9309, ADR-0010).

An in-house matcher, because the standard library's applies the first matching rule and knows
neither ``*`` nor ``$``. Per RFC 9309:

- the group is the one whose ``user-agent`` is ProPulse's product token, ``propulse``, compared
  case-insensitively; failing that, the ``*`` group; several groups for one token are merged;
- the rule is the longest matching path pattern, ``Allow`` winning a tie; ``*`` matches any
  sequence and a trailing ``$`` anchors the end; an empty ``Disallow`` is no rule;
- paths and patterns are compared percent-encoding-normalised: an encoded unreserved character
  is decoded, any other escape is upper-cased, and non-ASCII is UTF-8 percent-encoded.

Its ``Sitemap:`` lines, which belong to no group, are kept in order (story 8.6b: an entry
accepted from a pasted URL records them on first contact).

What a response means: a 2xx body is parsed, a 4xx answer allows everything, and a 5xx, a 429
or no answer at all disallows everything for the run. A ``Crawl-delay`` (fractional allowed)
above :data:`MAX_CRAWL_DELAY_SECONDS` closes the host too: ProPulse never reads faster than
asked, and never stalls a run waiting.
"""

import re
import string
from dataclasses import dataclass
from enum import StrEnum, unique
from typing import Final
from urllib.parse import urlsplit

ROBOTS_PATH: Final = "/robots.txt"
PRODUCT_TOKEN: Final = "propulse"
ANY_AGENT: Final = "*"
TOO_MANY_REQUESTS: Final = 429
MAX_CRAWL_DELAY_SECONDS: Final = 60.0
MAX_SITEMAP_LINES: Final = 50
"""The most ``Sitemap:`` lines kept from one ``robots.txt``."""
MAX_ROBOTS_BYTES: Final = 500 * 1024
"""RFC 9309 asks crawlers to parse at least 500 KiB; the rest is ignored."""
_UNRESERVED: Final = frozenset(string.ascii_letters + string.digits + "-._~")
ASCII_END: Final = 0x80
_ESCAPE: Final = re.compile(r"%([0-9A-Fa-f]{2})")


@unique
class RobotsState(StrEnum):
    """What the host's ``robots.txt`` came to; the audit names it per host."""

    PARSED = "parsed"
    ALLOW_ALL = "allow_all"
    UNAVAILABLE = "unavailable"
    CRAWL_DELAY_TOO_LONG = "crawl_delay_too_long"


@dataclass(frozen=True)
class Rule:
    """One ``Allow`` or ``Disallow`` line, its pattern normalised."""

    allow: bool
    pattern: str

    def matches(self, path: str) -> bool:
        """Whether the pattern matches ``path`` from its start (``*`` any, ``$`` the end)."""
        anchored = self.pattern.endswith("$")
        body = self.pattern[:-1] if anchored else self.pattern
        regex = ".*".join(re.escape(part) for part in body.split("*"))
        return re.match(regex + (r"\Z" if anchored else ""), path, re.DOTALL) is not None


@dataclass(frozen=True)
class RobotsPolicy:
    """The rules one run obeys on one host.

    Attributes:
        state: Parsed, allow-all (a 4xx), unavailable (a 5xx, a 429, no answer), or a
            ``Crawl-delay`` too long to wait.
        rules: The rules of ProPulse's group when ``state`` is ``parsed``.
        crawl_delay: That group's ``Crawl-delay``, in seconds, if any.
        sitemaps: The ``Sitemap:`` URLs listed, in order, whatever the group; unchecked.
    """

    state: RobotsState
    rules: tuple[Rule, ...] = ()
    crawl_delay: float | None = None
    sitemaps: tuple[str, ...] = ()

    @property
    def available(self) -> bool:
        """Whether the host may be read at all this run."""
        return self.state in (RobotsState.PARSED, RobotsState.ALLOW_ALL)

    def allows(self, url: str) -> bool:
        """Whether ProPulse may GET ``url``: the longest matching rule, ``Allow`` on a tie."""
        if not self.available:
            return False
        path = _target(url)
        if path == ROBOTS_PATH:
            return True
        best: Rule | None = None
        for rule in self.rules:
            if not rule.matches(path):
                continue
            if best is None or (len(rule.pattern), rule.allow) > (len(best.pattern), best.allow):
                best = rule
        return best is None or best.allow


ALLOW_ALL: Final = RobotsPolicy(RobotsState.ALLOW_ALL)
UNAVAILABLE: Final = RobotsPolicy(RobotsState.UNAVAILABLE)


def normalise(text: str) -> str:
    """``text`` percent-encoding-normalised for comparison (RFC 9309 section 2.2.2)."""
    encoded = "".join(
        char if ord(char) < ASCII_END else "".join(f"%{b:02X}" for b in char.encode("utf-8"))
        for char in text
    )

    def unescape(match: re.Match[str]) -> str:
        char = chr(int(match.group(1), 16))
        return char if char in _UNRESERVED else f"%{match.group(1).upper()}"

    return _ESCAPE.sub(unescape, encoded)


def _target(url: str) -> str:
    """The path and query of ``url`` as robots rules see them; ``/`` for an empty path."""
    parts = urlsplit(url)
    path = parts.path or "/"
    return normalise(f"{path}?{parts.query}" if parts.query else path)


@dataclass(frozen=True)
class _Group:
    agents: tuple[str, ...]
    rules: tuple[Rule, ...] = ()
    delays: tuple[float, ...] = ()


def _parse_delay(value: str) -> float | None:
    try:
        delay = float(value)
    except ValueError:
        return None
    return delay if delay >= 0 else None  # NaN fails the test; infinity is too long


def _groups(text: str) -> tuple[_Group, ...]:
    """The ``user-agent`` groups of ``text``, in order; lines outside a group are ignored."""
    groups: list[_Group] = []
    collecting_agents = False
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        key, colon, value = line.partition(":")
        if not colon:
            continue
        key, value = key.strip().casefold(), value.strip()
        if key == "user-agent":
            agent = re.split(r"[/\s]", value, maxsplit=1)[0].casefold()  # the product token
            if collecting_agents and groups:
                last = groups[-1]
                groups[-1] = _Group((*last.agents, agent), last.rules, last.delays)
            else:
                groups.append(_Group((agent,)))
            collecting_agents = True
            continue
        if not groups or key not in ("allow", "disallow", "crawl-delay"):
            continue  # a sitemap line, an unknown key, or a rule before any group
        collecting_agents = False
        last = groups[-1]
        if key == "crawl-delay":
            delay = _parse_delay(value)
            if delay is not None:
                groups[-1] = _Group(last.agents, last.rules, (*last.delays, delay))
        elif value:
            rule = Rule(allow=key == "allow", pattern=normalise(value))
            groups[-1] = _Group(last.agents, (*last.rules, rule), last.delays)
    return tuple(groups)


def _sitemaps(text: str) -> tuple[str, ...]:
    """The ``Sitemap:`` values of ``text`` in order, each once, at most ``MAX_SITEMAP_LINES``."""
    found: list[str] = []
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        key, colon, value = line.partition(":")
        if not colon or key.strip().casefold() != "sitemap":
            continue
        url = value.strip()
        if url and url not in found:
            found.append(url)
        if len(found) == MAX_SITEMAP_LINES:
            break
    return tuple(found)


def parse_robots(body: bytes, product: str = PRODUCT_TOKEN) -> RobotsPolicy:
    """Parse a 2xx ``robots.txt`` body for ``product``; undecodable bytes are replaced.

    Returns:
        The merged rules of ``product``'s groups, else of the ``*`` groups, else no rule; or a
        ``crawl_delay_too_long`` policy when their ``Crawl-delay`` exceeds the ceiling.
    """
    text = body[:MAX_ROBOTS_BYTES].decode("utf-8", errors="replace")
    groups = _groups(text)
    token = product.casefold()
    chosen = [group for group in groups if token in group.agents] or [
        group for group in groups if ANY_AGENT in group.agents
    ]
    rules = tuple(rule for group in chosen for rule in group.rules)
    delays = [delay for group in chosen for delay in group.delays]
    delay = max(delays) if delays else None
    sitemaps = _sitemaps(text)
    if delay is not None and delay > MAX_CRAWL_DELAY_SECONDS:
        return RobotsPolicy(RobotsState.CRAWL_DELAY_TOO_LONG, crawl_delay=delay, sitemaps=sitemaps)
    return RobotsPolicy(RobotsState.PARSED, rules, delay, sitemaps)


def policy_for(http_status: int | None, body: bytes | None) -> RobotsPolicy:
    """The policy an answer to ``/robots.txt`` gives.

    Args:
        http_status: The final status received, or ``None`` when nothing usable came back (a
            network error, a refused redirect, a body too large).
        body: The body of a 2xx answer.

    Returns:
        Parsed rules for a 2xx, allow-all for a 4xx other than 429, unavailable otherwise.
    """
    if http_status is None:
        return UNAVAILABLE
    if 200 <= http_status < 300:  # noqa: PLR2004 - the 2xx class
        return parse_robots(body or b"")
    if 400 <= http_status < 500 and http_status != TOO_MANY_REQUESTS:  # noqa: PLR2004 - 4xx
        return ALLOW_ALL
    return UNAVAILABLE
