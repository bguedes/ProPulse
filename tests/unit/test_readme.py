"""The README is the repository's front page, in the order the UX fixed (story 7.1).

The opening paragraph and the one screenshot slot come before the first section; then the thesis,
the stack, the Quickstart, the claims, the evaluation's status and the licence, in that order. It
links the decision records, the Ensemble, the Quickstart, the claims map and the roadmap, and
every local link resolves, case for case, anchor included; it names the three stack pieces with
their decision records; it holds no hype word and never tells the reader to
``docker compose up``. Whether its claims match ``docs/claims.md`` is ``test_claims_map.py``'s job.
"""

import os
import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from urllib.parse import unquote

import pytest

from tests.unit.test_claims_map import anchors

REPO_ROOT = Path(__file__).resolve().parents[2]
README = REPO_ROOT / "README.md"
ROADMAP = REPO_ROOT / "ROADMAP.md"

FENCE = re.compile(r"^ {0,3}(?P<mark>`{3,}|~{3,})(?P<info>.*)$")
HEADING = re.compile(r"^ {0,3}(?P<level>#{1,6})[ \t]+(?P<title>.+?)(?:[ \t]+#+)?[ \t]*$")
CODE_SPAN = re.compile(r"(?P<ticks>`+)(?!`).*?(?<!`)(?P=ticks)(?!`)", re.DOTALL)
_TARGET = (
    r"\(\s*(?:<(?P<angle>[^>\n]*)>|(?P<bare>(?:[^()\s]|\([^()\s]*\))+))"
    r"(?:\s+(?:\"[^\"]*\"|'[^']*'|\([^()]*\)))?\s*\)"
)
IMAGE = re.compile(r"!\[[^\]]*\]" + _TARGET)
LINK = re.compile(r"\[[^\]]*\]" + _TARGET)
IMG_TAG = re.compile(r"<img\b[^>]*?\bsrc\s*=\s*([\"'])(?P<src>[^\"']*)\1[^>]*>", re.IGNORECASE)
BULLET = re.compile(r"^[-*+][ \t]+")
EXTERNAL = re.compile(r"^[a-z][a-z0-9+.-]*:", re.IGNORECASE)
DOCKER_COMPOSE_UP = re.compile(r"docker[ -]compose\b[^\n]*\bup\b", re.IGNORECASE)

SCREENSHOT = "docs/img/dashboard.png"
SCREENSHOT_SLOT = f"<!-- screenshot-slot: {SCREENSHOT} -->"
BADGE_DIR = "docs/badges/"

SECTIONS = (
    "Why agents live in one place",
    "Stack",
    "Quickstart",
    "What this repository claims",
    "Evaluation",
    "Licence",
)
"""The level-2 sections, in order: thesis, stack, Quickstart, claims, evaluation, licence."""

ADR_0001 = "docs/adr/0001-agents-live-in-exactly-one-place.md"
ADR_0011 = "docs/adr/0011-traces-stay-on-the-users-machine.md"
REQUIRED_LINKS = frozenset(
    {
        ADR_0001,
        "propulse/ensemble",
        "docs/QUICKSTART.md",
        "docs/claims.md",
        "ROADMAP.md",
        "docs/adr/README.md",
        "docs/architecture-spine.md",
    }
)
STACK = {"LangGraph": ADR_0001, "langchain-core": ADR_0001, "LangSmith": ADR_0011}
"""Each stack piece, as its line names it, and the decision record that line must link."""
QUICKSTART_LINES = ("uv sync", "LM Studio", "Ollama", "uv run python -m companion start")
"""What the Quickstart section's code block must hold: the three steps, both runtimes named."""

HYPE = (
    "ai-powered",
    "powered by ai",
    "revolutionary",
    "cutting-edge",
    "state-of-the-art",
    "game-changer",
    "game-changing",
    "next-generation",
    "best-in-class",
    "world-class",
    "seamless",
    "effortless",
    "powerful",
    "blazing",
    "supercharge",
    "unlock",
    "leverage",
    "passionate",
    "rockstar",
    "dynamic",
    "results-driven",
    "synergy",
    "magic",
)
"""Hype vocabulary, after the app's microcopy denylist; matched as whole words, any case."""


@dataclass(frozen=True)
class Line:
    """One line of a Markdown file, and whether it sits in a fenced code block."""

    text: str
    code: bool


# --------------------------------------------------------------------------- Markdown reading


def lines_of(text: str) -> list[Line]:
    """Each line of ``text``, fences included, marked as code or prose.

    A fence closes only on the same character, at least as long as the opener, with no info.

    Raises:
        ValueError: A fence is never closed.
    """
    out: list[Line] = []
    opener: str | None = None
    for raw in text.splitlines():
        match = FENCE.match(raw)
        if opener is None:
            if match is not None:
                opener = match["mark"]
                out.append(Line(raw, code=True))
            else:
                out.append(Line(raw, code=False))
            continue
        out.append(Line(raw, code=True))
        if (
            match is not None
            and match["mark"][0] == opener[0]
            and len(match["mark"]) >= len(opener)
            and not match["info"].strip()
        ):
            opener = None
    if opener is not None:
        raise ValueError(f"a {opener} fence is never closed")
    return out


def prose(text: str) -> str:
    """``text`` with every fenced code block blanked out, line for line."""
    return "\n".join("" if line.code else line.text for line in lines_of(text))


def without_code_spans(text: str) -> str:
    """``text`` with every inline code span blanked out."""
    return CODE_SPAN.sub(" ", text)


def _heading(line: Line) -> tuple[int, str] | None:
    match = None if line.code else HEADING.match(line.text)
    return None if match is None else (len(match["level"]), match["title"])


def headings(text: str, level: int) -> list[str]:
    """The titles of the headings of ``level`` outside code, in order."""
    return [
        found[1]
        for line in lines_of(text)
        if (found := _heading(line)) is not None and found[0] == level
    ]


def section_lines(text: str, title: str) -> list[Line]:
    """The lines of the level-2 section ``title``, up to the next heading of level 1 or 2."""
    body: list[Line] = []
    inside = False
    for line in lines_of(text):
        found = _heading(line)
        if found is not None and found[0] <= 2:
            inside = found == (2, title)
            continue
        if inside:
            body.append(line)
    return body


def section(text: str, title: str) -> str:
    """The prose of the level-2 section ``title``, its code blanked out."""
    return "\n".join("" if line.code else line.text for line in section_lines(text, title))


def section_code(text: str, title: str) -> str:
    """The fenced code of the level-2 section ``title``."""
    return "\n".join(line.text for line in section_lines(text, title) if line.code)


def preamble(text: str) -> str:
    """The prose before the first level-2 heading."""
    head: list[str] = []
    for line in lines_of(text):
        found = _heading(line)
        if found is not None and found[0] == 2:
            break
        head.append("" if line.code else line.text)
    return "\n".join(head)


def _target(match: re.Match[str]) -> str:
    return match["angle"] if match["angle"] is not None else match["bare"]


def images(text: str) -> list[str]:
    """Every image target outside code: Markdown images and ``<img>`` tags."""
    body = without_code_spans(prose(text))
    return [_target(m) for m in IMAGE.finditer(body)] + [m["src"] for m in IMG_TAG.finditer(body)]


def link_targets(text: str) -> list[str]:
    """Every link target outside code, images stripped first so a linked badge counts once."""
    body = IMAGE.sub("", without_code_spans(prose(text)))
    return [_target(match) for match in LINK.finditer(body)]


def normalised(target: str) -> tuple[str, str]:
    """A local link's repository path (no ``./``, no trailing ``/``) and its anchor."""
    path, _, anchor = target.partition("#")
    clean = str(PurePosixPath(unquote(path))) if path else ""
    return ("" if clean == "." else clean), unquote(anchor)


def links(text: str) -> set[str]:
    """Every local link's normalised repository path."""
    return {normalised(target)[0] for target in link_targets(text) if not EXTERNAL.match(target)}


def exists_exactly(root: Path, path: str) -> bool:
    """Whether ``path`` exists under ``root`` with every segment in its exact case."""
    current = root
    for part in PurePosixPath(path).parts:
        if part == "..":
            return False
        if not current.is_dir() or part not in os.listdir(current):
            return False
        current = current / part
    return True


def link_problems(text: str, source: Path, root: Path) -> list[str]:
    """Each local link in ``text`` (from ``source``, at ``root``) that does not resolve exactly."""
    problems = []
    for target in link_targets(text):
        if EXTERNAL.match(target):
            continue
        if target.startswith("/"):
            problems.append(f"{target}: a leading / is not a repository-relative link")
            continue
        path, anchor = normalised(target)
        resolved = path or source.relative_to(root).as_posix()
        if not exists_exactly(root, resolved):
            problems.append(f"{target}: no such path, in this exact case")
        elif anchor and (root / resolved).is_dir():
            problems.append(f"{target}: a folder has no anchors")
        elif anchor and anchor not in anchors((root / resolved).read_text(encoding="utf-8-sig")):
            problems.append(f"{target}: no heading with the anchor #{anchor}")
    return problems


def image_slots(text: str) -> list[str]:
    """The screenshot images and slots: every image outside the badges, and every slot marker."""
    found = [target for target in images(text) if not target.startswith(BADGE_DIR)]
    return found + [SCREENSHOT_SLOT] * prose(text).count(SCREENSHOT_SLOT)


def stack_lines(text: str) -> list[str]:
    """The bullets of the Stack section, each with its wrapped lines joined."""
    bullets: list[str] = []
    for line in section(text, "Stack").splitlines():
        if BULLET.match(line):
            bullets.append(line)
        elif bullets and line.startswith((" ", "\t")) and line.strip():
            bullets[-1] = f"{bullets[-1]} {line.strip()}"
    return bullets


def hype_words(text: str) -> list[str]:
    """The hype words the prose of ``text`` holds, link targets aside, and ``!`` if it exclaims."""
    body = prose(text).replace("<!--", "")
    body = IMAGE.sub("", body)
    body = LINK.sub(lambda match: match[0][: match[0].index("](") + 1], body)
    found = [
        word for word in HYPE if re.search(rf"(?<![\w-]){re.escape(word)}(?![\w-])", body, re.I)
    ]
    if "!" in body:
        found.append("!")
    return found


def flat(text: str) -> str:
    """``text`` with its whitespace collapsed, so a wrapped phrase still matches."""
    return " ".join(text.split())


# --------------------------------------------------------------------------- the real README


def _text() -> str:
    return README.read_text(encoding="utf-8-sig")


def _roadmap() -> str:
    return ROADMAP.read_text(encoding="utf-8-sig")


def test_the_preamble_holds_the_what_paragraph_then_the_one_screenshot_slot() -> None:
    head = preamble(_text())
    what = head.find("local, single-user job-search companion")
    slot = head.find(SCREENSHOT_SLOT) if SCREENSHOT_SLOT in head else head.find(SCREENSHOT)

    assert headings(_text(), 1) == ["ProPulse"]
    assert 0 <= what < slot
    for phrase in (
        "only user is its author",
        "not a service",
        "not multi-tenant",
        "has no operation that submits an application",
    ):
        assert phrase in flat(head)


def test_the_sections_come_in_the_fixed_order() -> None:
    assert headings(_text(), 2) == list(SECTIONS)


def test_the_readme_holds_exactly_one_screenshot_image_or_slot() -> None:
    slots = image_slots(_text())

    assert len(slots) == 1
    if slots != [SCREENSHOT_SLOT]:
        assert slots == [SCREENSHOT]
        assert exists_exactly(REPO_ROOT, SCREENSHOT), "the screenshot is linked, not committed"


def test_the_coverage_badge_is_the_generated_one() -> None:
    assert f"{BADGE_DIR}coverage.svg" in images(_text())
    assert exists_exactly(REPO_ROOT, f"{BADGE_DIR}coverage.svg")


def test_the_required_links_are_present() -> None:
    assert links(_text()) >= REQUIRED_LINKS


@pytest.mark.parametrize("path", [README, ROADMAP])
def test_every_local_link_resolves_exactly(path: Path) -> None:
    assert link_problems(path.read_text(encoding="utf-8-sig"), path, REPO_ROOT) == []


def test_the_thesis_links_adr_0001_and_the_ensemble() -> None:
    thesis = section(_text(), SECTIONS[0])

    assert links(thesis) >= {ADR_0001, "propulse/ensemble"}
    for phrase in (
        "two hostile readers",
        "single prompt",
        "one extraction call",
        "Judge",
        "deterministic, sequential pipeline",
    ):
        assert phrase in flat(thesis)


@pytest.mark.parametrize(("name", "adr"), STACK.items())
def test_each_stack_piece_has_one_line_with_its_decision_record(name: str, adr: str) -> None:
    lines = [line for line in stack_lines(_text()) if name in line]

    assert len(lines) == 1
    assert adr in links(lines[0])


def test_the_tracing_line_names_a_self_hosted_langfuse() -> None:
    (line,) = [line for line in stack_lines(_text()) if "LangSmith" in line]

    assert "OpenTelemetry" in line
    assert "self-hosted Langfuse" in line


def test_the_quickstart_gives_the_three_lines_and_why_the_companion_starts_the_app() -> None:
    quickstart = section(_text(), "Quickstart")
    code = section_code(_text(), "Quickstart")

    assert "docs/QUICKSTART.md" in links(quickstart)
    for line in QUICKSTART_LINES:
        assert line in code
    assert "keychain" in quickstart


def test_the_evaluation_status_is_honest() -> None:
    evaluation = flat(section(_text(), "Evaluation"))

    assert "not yet been measured" in evaluation
    assert "upper bound" in evaluation
    assert "PROPULSE_ENSEMBLE" in evaluation
    assert "off by default" in evaluation


@pytest.mark.parametrize("path", [README, ROADMAP])
def test_no_hype_word(path: Path) -> None:
    assert hype_words(path.read_text(encoding="utf-8-sig")) == []


@pytest.mark.parametrize("path", [README, ROADMAP])
def test_no_docker_compose_up_instruction(path: Path) -> None:
    assert DOCKER_COMPOSE_UP.search(path.read_text(encoding="utf-8-sig")) is None


def test_the_readme_links_the_roadmap_once() -> None:
    targets = [normalised(target)[0] for target in link_targets(_text())]

    assert targets.count("ROADMAP.md") == 1


def test_the_roadmap_lists_built_in_progress_deferred_and_pending() -> None:
    assert headings(_roadmap(), 2) == [
        "Built",
        "In progress",
        "Deferred",
        "Pending from the author",
    ]


# --------------------------------------------------------------------------- the rules


def test_an_image_outside_the_badges_counts_as_a_screenshot() -> None:
    assert image_slots("![a](docs/badges/coverage.svg)\n![b](docs/img/x.png)") == ["docs/img/x.png"]
    assert image_slots(f"{SCREENSHOT_SLOT}\n![b]({SCREENSHOT})") == [SCREENSHOT, SCREENSHOT_SLOT]
    assert image_slots('<img alt="x" src="docs/img/y.png">') == ["docs/img/y.png"]
    assert image_slots("```\n![b](docs/img/x.png)\n```") == []
    assert image_slots("`![b](docs/img/x.png)`") == []


def test_fences_close_only_on_a_matching_fence() -> None:
    text = "````md\n```\n![b](x.png)\n````\n![c](y.png)"

    assert images(text) == ["y.png"]
    assert images("~~~\n```\n![b](x.png)\n~~~") == []
    with pytest.raises(ValueError, match="never closed"):
        lines_of("```\nno end")


def test_links_take_titles_angle_brackets_and_linked_badges() -> None:
    text = '[a](docs/a.md "title") [b](<docs/b c.md>) [![badge](x.svg)](docs/c.md)'

    assert link_targets(text) == ["docs/a.md", "docs/b c.md", "docs/c.md"]
    assert link_targets("`[a](docs/a.md)`") == []


def test_targets_are_normalised_and_a_leading_slash_is_refused(tmp_path: Path) -> None:
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "a.md").write_text("# Top\n\n## Some part\n", encoding="utf-8")
    source = tmp_path / "README.md"
    source.write_text("", encoding="utf-8")

    assert normalised("./docs/a.md#x") == ("docs/a.md", "x")
    assert normalised("propulse/ensemble/") == ("propulse/ensemble", "")
    assert link_problems("[a](./docs/a.md#some-part) [b](docs/)", source, tmp_path) == []
    assert link_problems("[a](/docs/a.md)", source, tmp_path) == [
        "/docs/a.md: a leading / is not a repository-relative link"
    ]
    assert link_problems("[a](docs/A.md)", source, tmp_path) == [
        "docs/A.md: no such path, in this exact case"
    ]
    assert link_problems("[a](docs/a.md#nope)", source, tmp_path) == [
        "docs/a.md#nope: no heading with the anchor #nope"
    ]


def test_headings_tolerate_indent_tabs_and_closing_hashes() -> None:
    text = "   ## One ##\n##\tTwo\n    ## code, not a heading\n## Three\n"

    assert headings(text, 2) == ["One", "Two", "Three"]
    assert preamble("intro\n ## Next\nafter") == "intro"


def test_the_hype_check_reads_prose_only() -> None:
    assert hype_words("An AI-powered tool.") == ["ai-powered"]
    assert hype_words("It runs dynamically.") == []
    assert hype_words("Done!") == ["!"]
    assert hype_words("<!-- slot -->\n![badge](x.svg)") == []
    assert hype_words("[the doc](docs/magic.md)") == []
    assert hype_words("```\nmagic!\n```") == []


def test_docker_compose_up_variants_are_caught() -> None:
    for text in ("docker compose up", "Docker-Compose up -d", "docker compose -f x.yml up"):
        assert DOCKER_COMPOSE_UP.search(text) is not None
    assert DOCKER_COMPOSE_UP.search("Docker Compose runs the app") is None


def test_a_wrapped_stack_bullet_is_joined() -> None:
    text = "## Stack\n\n- **A** does\n  [x](y.md).\n- **B**\n\n## Next\n"

    assert stack_lines(text) == ["- **A** does [x](y.md).", "- **B**"]
