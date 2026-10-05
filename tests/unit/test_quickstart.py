"""The Quickstart shows only commands the companion has, and paths the repository holds (story 7.2).

Every ``uv run python -m companion ...`` in the code blocks of ``docs/QUICKSTART.md`` must parse
with the companion's real parsers: its own (``start`` takes only ``--no-browser``, ``help`` takes
a command and at most one action), the ``key`` parser, and the container's parser for the
pass-through commands, arguments and options included. Every relative link and every code span
naming a repository path must exist inside the repository. No code block may hold a command the
architecture makes fail by design (Compose run by hand, a separate migration, the container's
entry point), and prose may name ``docker compose up`` only to say it is not the way in. Values
that drift (the model, the app's URL, the setting names, the UI wording) are pinned to their
sources. The "Verified on" table must exist with its platform rows; only a real run on a clean
machine fills them, so this test never checks whether they are empty.
"""

import argparse
import contextlib
import io
import re
import shlex
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote

import pytest

from companion import __main__ as companion_cli
from companion import help_command, key_command, launcher

REPO_ROOT = Path(__file__).resolve().parents[2]
QUICKSTART = REPO_ROOT / "docs" / "QUICKSTART.md"
MODELS = REPO_ROOT / "propulse" / "config" / "models.toml"
ENV_EXAMPLE = REPO_ROOT / ".env.example"
ONBOARDING_COPY = REPO_ROOT / "frontend" / "src" / "copy" / "onboarding.ts"

COMPANION = ("uv", "run", "python", "-m", "companion")
COMPANION_TEXT = "python -m companion"
SHELL_OPERATORS = frozenset({"<", ">", ">>", "|", "&&", "||", ";"})
OPENING_FENCE = re.compile(r"^ {0,3}(?P<fence>`{3,}|~{3,})")
CONTINUATIONS = ("\\", "`")  # POSIX shells, then PowerShell
LINK = re.compile(
    r"\[[^\]]*\]\(\s*(?:<(?P<angled>[^>]*)>|(?P<target>(?:[^()\s]|\([^()\s]*\))+))"
    r"(?:\s+(?:\"[^\"]*\"|'[^']*'|\([^)]*\)))?\s*\)"
)
CODE_SPAN = re.compile(r"`(?P<code>[^`\n]+)`")
EXTERNAL = re.compile(r"^[a-z][a-z0-9+.-]*:", re.IGNORECASE)
REPO_PREFIXES = ("docs/", "propulse/", "companion/", "config/", "frontend/", "scripts/", "eval/")
FILE_SUFFIXES = frozenset(
    {".md", ".py", ".toml", ".yml", ".yaml", ".json", ".cfg", ".txt", ".example", ".lock"}
)
DATA_SUFFIXES = frozenset({".docx", ".pdf", ".db"})
# Files the reader creates, which the repository must not hold, with why each is named.
NOT_IN_REPO = frozenset(
    {
        ".env",  # copied from .env.example by the reader
        ".venv",  # created by uv sync
        "criteria.toml",  # copied from criteria.example.toml, git-ignored
        "keyringrc.cfg",  # a keyring override on the reader's machine
    }
)
# Short names the page uses for a file, and the file they mean.
SHORT_NAMES = {"models.toml": "propulse/config/models.toml"}
FORBIDDEN = (
    re.compile(
        r"\bdocker[ -]compose\b(?:\s+(?:-\S+(?:\s+\S+\.ya?ml)?|\S+\.ya?ml))*\s+"
        r"(?:up|start|create|run)\b"
    ),
    re.compile(r"\balembic\b"),
    re.compile(r"\bpropulse\.main\b"),
)
COMPOSE_UP = re.compile(r"docker[ -]compose\s+up\b")
WHY_NOT = re.compile(r"(?:\bnot|\binstead of)\s+`?docker[ -]compose\s+up\b", re.IGNORECASE)
VERIFIED_HEADING = re.compile(r"^## Verified on$", re.MULTILINE)
VERIFIED_HEADER = ("Platform", "Date", "ProPulse commit", "By")
PLATFORMS = ("Windows 11", "macOS 14+")
UNESCAPED_PIPE = re.compile(r"(?<!\\)\|")
DELIMITER_CELL = re.compile(r"^:?-{3,}:?$")
LOCAL_URL = re.compile(r"http://127\.0\.0\.1:\d+")
SETTING = re.compile(r"\b(?:PROPULSE|LMSTUDIO|OLLAMA)_[A-Z0-9_]+\b")
LMS_MODEL = re.compile(r"\blms\s+(?:get|load)\s+(?P<model>\S+)")
TS_STRING = re.compile(r"(?P<name>\w+)\s*[=:]\s*\"(?P<value>[^\"]+)\"")
# The onboarding copy the page quotes, by its name in onboarding.ts.
QUOTED_COPY = (
    "FIRST_RUN_TITLE",
    "FIRST_RUN_INTRO",
    "keychain",
    "local_inference",
    "cv_location",
    "pass",
    "fail",
    "waiting",
    "import",
    "CHECK_AGAIN",
    "HOSTED_TITLE",
    "NO_HOSTED",
    "IMPORT",
    "SUMMARY_TITLE",
    "CONFIRM",
    "DISCARD",
    "WELCOME",
)


class MarkdownError(ValueError):
    """The page cannot be read as the test expects: an unclosed fence."""


@dataclass(frozen=True)
class Document:
    """The page split into its fenced code blocks and its prose lines."""

    blocks: tuple[tuple[str, ...], ...]
    prose: tuple[str, ...]

    @property
    def code(self) -> tuple[str, ...]:
        """Every code line, each block's continuations joined."""
        return tuple(line for block in self.blocks for line in logical_lines(block))


def split(text: str) -> Document:
    """Separate the fenced code blocks from the prose; a fence closes only on a matching line.

    Raises:
        MarkdownError: A fence is never closed.
    """
    blocks: list[tuple[str, ...]] = []
    prose: list[str] = []
    current: list[str] = []
    closing: re.Pattern[str] | None = None
    for line in text.splitlines():
        if closing is None:
            opened = OPENING_FENCE.match(line)
            if opened:
                fence = opened.group("fence")
                closing = re.compile(rf"^ {{0,3}}{re.escape(fence[0])}{{{len(fence)},}}\s*$")
                current = []
            else:
                prose.append(line)
        elif closing.match(line):
            blocks.append(tuple(current))
            closing = None
        else:
            current.append(line)
    if closing is not None:
        raise MarkdownError("a code fence is never closed")
    return Document(blocks=tuple(blocks), prose=tuple(prose))


def logical_lines(lines: tuple[str, ...]) -> list[str]:
    """Join the lines that end with a shell continuation to the line after them."""
    joined: list[str] = []
    pending = ""
    for line in lines:
        stripped = line.rstrip()
        if stripped.endswith(CONTINUATIONS):
            pending += stripped[:-1] + " "
            continue
        joined.append(pending + line)
        pending = ""
    if pending:
        joined.append(pending)
    return joined


@dataclass(frozen=True)
class Calls:
    """The companion calls found in code lines, and the lines that could not be tokenised."""

    calls: tuple[tuple[str, ...], ...]
    unparseable: tuple[str, ...]


def companion_calls(lines: tuple[str, ...]) -> Calls:
    """The words after ``uv run python -m companion``, up to a shell operator, per call."""
    calls: list[tuple[str, ...]] = []
    unparseable: list[str] = []
    for line in lines:
        if COMPANION_TEXT not in line:
            continue
        try:
            words = shlex.split(line, comments=True, posix=True)
        except ValueError:
            unparseable.append(line)
            continue
        for start in range(len(words) - len(COMPANION) + 1):
            if tuple(words[start : start + len(COMPANION)]) == COMPANION:
                rest = words[start + len(COMPANION) :]
                end = next((i for i, w in enumerate(rest) if w in SHELL_OPERATORS), len(rest))
                calls.append(tuple(rest[:end]))
    return Calls(calls=tuple(calls), unparseable=tuple(unparseable))


def _choices(parser: argparse.ArgumentParser) -> dict[str, argparse.ArgumentParser]:
    for action in parser._actions:  # argparse exposes its sub-commands only there
        if isinstance(action, argparse._SubParsersAction):
            return dict(action.choices)
    return {}


def _parse_error(parse: Callable[[], object]) -> str | None:
    """Run ``parse`` silently; argparse's usage error when it refuses, else ``None``."""
    err = io.StringIO()
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
        try:
            parse()
        except SystemExit as stop:
            if stop.code not in (0, None):
                return err.getvalue().strip().splitlines()[-1] if err.getvalue() else "refused"
    return None


def _topic_error(topic: tuple[str, ...]) -> str | None:
    """Why ``help <topic>`` names no real command and action, or ``None``."""
    if len(topic) > help_command.MAX_TOPIC_WORDS:
        return "help takes a command and at most one action"
    if not topic:
        return None
    command, actions = topic[0], topic[1:]
    if command not in _choices(companion_cli._parser()):
        return f"help names an unknown command {command!r}"
    if command == key_command.KEY_COMMAND:
        owner = _choices(key_command.parser())
    elif command in companion_cli.PASSTHROUGH:
        sub = _choices(help_command.container_parser()).get(command)
        if sub is None:
            return f"the container's parser has no {command!r}"
        owner = _choices(sub)
    else:
        owner = {}
    if actions and actions[0] not in owner:
        return f"help names an unknown action {command!r} {actions[0]!r}"
    return None


def unresolved(call: tuple[str, ...]) -> str | None:
    """Why ``call`` does not parse as a companion command line, or ``None`` when it does."""
    if not call:
        return None  # the bare companion prints its help
    command, rest = call[0], call[1:]
    if command not in _choices(companion_cli._parser()):
        return f"unknown command {command!r}"
    if command == companion_cli.START:  # its one option, --no-browser (story 9.1)
        return _parse_error(lambda: companion_cli._parser().parse_args([command, *rest]))
    if command == help_command.HELP_COMMAND:
        return _topic_error(rest)
    if command == key_command.KEY_COMMAND:
        return _parse_error(lambda: key_command.parser().parse_args(list(rest)))
    container = help_command.container_parser()
    if command not in _choices(container):
        return f"the container's parser has no {command!r}"
    return _parse_error(lambda: container.parse_args([command, *rest]))


@dataclass(frozen=True)
class Citations:
    """The repository paths the prose cites, and the links that leave the repository."""

    paths: tuple[str, ...]
    escaping: tuple[str, ...]


def _is_cited_path(code: str) -> bool:
    if " " in code or EXTERNAL.match(code) or code.startswith(("<", "-", "~")):
        return False
    if code.startswith(REPO_PREFIXES):
        return True
    if "/" in code or "\\" in code:
        return False  # a host path, such as inbox/cv.docx in the data directory
    suffix = Path(code).suffix
    return suffix in FILE_SUFFIXES or (code.startswith(".") and suffix == "")


def cited_paths(document: Document, page: Path = QUICKSTART) -> Citations:
    """Relative link targets, and code spans that name a file of the repository."""
    paths: list[str] = []
    escaping: list[str] = []
    for line in document.prose:
        for match in LINK.finditer(line):
            target = match.group("angled") or match.group("target") or ""
            if EXTERNAL.match(target) or target.startswith("#"):
                continue
            resolved = (page.parent / unquote(target.split("#", 1)[0])).resolve()
            if not resolved.is_relative_to(REPO_ROOT):
                escaping.append(target)
                continue
            paths.append(resolved.relative_to(REPO_ROOT).as_posix())
        for match in CODE_SPAN.finditer(line):
            code = match.group("code")
            if code in NOT_IN_REPO or Path(code).suffix in DATA_SUFFIXES:
                continue
            if _is_cited_path(code):
                paths.append(SHORT_NAMES.get(code, code))
    return Citations(paths=tuple(paths), escaping=tuple(escaping))


def table_cells(line: str) -> tuple[str, ...]:
    """A Markdown table row's cells, split on unescaped pipes."""
    return tuple(cell.strip() for cell in UNESCAPED_PIPE.split(line.strip().strip("|")))


def verified_table(text: str) -> list[tuple[str, ...]]:
    """The rows of the table under ``## Verified on``, header first, delimiter row dropped."""
    found = VERIFIED_HEADING.search(text)
    if found is None:
        return []
    rows: list[tuple[str, ...]] = []
    for line in text[found.end() :].splitlines():
        if line.startswith("## "):
            break
        if line.strip().startswith("|"):
            cells = table_cells(line)
            if not all(DELIMITER_CELL.match(cell) for cell in cells):
                rows.append(cells)
    return rows


def onboarding_copy() -> dict[str, str]:
    """The onboarding copy's string constants and object values, by name."""
    text = ONBOARDING_COPY.read_text(encoding="utf-8")
    return {match.group("name"): match.group("value") for match in TS_STRING.finditer(text)}


def local_models() -> set[str]:
    """The model of every local row in ``models.toml``."""
    rows = tomllib.loads(MODELS.read_text(encoding="utf-8"))["roles"].values()
    return {row["model"] for row in rows if row["provider"] in {"lmstudio", "ollama"}}


@pytest.fixture(scope="module")
def text() -> str:
    return QUICKSTART.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def document(text: str) -> Document:
    return split(text)


def test_the_quickstart_runs_the_companion(document: Document) -> None:
    found = companion_calls(document.code)
    assert found.unparseable == ()
    assert ("start",) in found.calls
    assert ("gate",) in found.calls


def test_every_companion_command_resolves(text: str, document: Document) -> None:
    prose_calls = companion_calls(
        tuple(match.group("code") for line in document.prose for match in CODE_SPAN.finditer(line))
    )
    found = companion_calls(document.code)
    assert [*found.unparseable, *prose_calls.unparseable] == []
    problems = [
        f"companion {' '.join(call)}: {why}"
        for call in (*found.calls, *prose_calls.calls)
        if (why := unresolved(call)) is not None
    ]
    assert problems == []


def test_every_cited_path_exists(document: Document) -> None:
    cited = cited_paths(document)
    assert cited.escaping == (), f"links that leave the repository: {cited.escaping}"
    assert cited.paths, "the Quickstart cites no repository path"
    assert [path for path in cited.paths if not (REPO_ROOT / path).exists()] == []


def test_no_code_block_runs_a_command_that_fails_by_design(document: Document) -> None:
    hits = [
        " ".join(block)
        for block in document.blocks
        for rule in FORBIDDEN
        if rule.search("\n".join(block))
    ]
    assert hits == []


def test_prose_names_compose_up_only_to_say_it_is_not_the_way_in(document: Document) -> None:
    prose = " ".join(document.prose)
    mentions = len(COMPOSE_UP.findall(prose))
    assert mentions, "the Quickstart must say why it is not `docker compose up`"
    assert len(WHY_NOT.findall(prose)) == mentions


def test_the_model_matches_models_toml(text: str, document: Document) -> None:
    models = local_models()
    assert models, "models.toml has no local row"
    assert all(model in text for model in models)
    named = {match.group("model") for line in document.code for match in LMS_MODEL.finditer(line)}
    assert named, "the Quickstart loads no model"
    assert named <= models


def test_the_url_is_the_launchers(text: str) -> None:
    assert launcher.APP_URL in text
    assert set(LOCAL_URL.findall(text)) == {launcher.APP_URL}


def test_every_setting_name_is_in_env_example(text: str) -> None:
    known = ENV_EXAMPLE.read_text(encoding="utf-8")
    assert sorted({name for name in SETTING.findall(text) if name not in known}) == []


def test_the_quoted_ui_copy_is_the_frontends(text: str) -> None:
    copy = onboarding_copy()
    missing = [name for name in QUOTED_COPY if name not in copy]
    assert missing == [], f"not in onboarding.ts: {missing}"
    flowing = " ".join(text.split())  # a quoted line may wrap in the source
    assert [copy[name] for name in QUOTED_COPY if copy[name] not in flowing] == []


def test_the_verified_on_table_lists_both_platforms(text: str) -> None:
    rows = verified_table(text)
    assert rows, "the Quickstart has no `## Verified on` table"
    assert rows[0] == VERIFIED_HEADER
    for platform in PLATFORMS:
        assert any(row[0].startswith(platform) for row in rows[1:]), platform
    assert all(len(row) == len(VERIFIED_HEADER) for row in rows)


@pytest.mark.parametrize(
    ("call", "expected"),
    [
        (("start",), None),
        (("help",), None),
        (("help", "offer", "adapt"), None),
        (("help", "key", "set"), None),
        (("key", "set", "imap"), None),
        (("key", "list"), None),
        (("offer", "adapt", "3"), None),
        (("offer", "--help"), None),
        (("criteria", "set"), None),
        (("gate",), None),
        (("start", "--no-browser"), None),
        (("start", "--now"), "unrecognized arguments: --now"),
        (("serve",), "unknown command 'serve'"),
        (("help", "offer", "fly"), "help names an unknown action"),
        (("help", "a", "b", "c"), "help takes a command"),
        (("key", "get", "imap"), "error"),
        (("key", "set"), "error"),
        (("offer",), "error"),
        (("offer", "adapt", "3", "--bogus"), "unrecognized arguments"),
    ],
)
def test_the_resolver_knows_real_commands_from_invented_ones(
    call: tuple[str, ...], expected: str | None
) -> None:
    why = unresolved(call)
    if expected is None:
        assert why is None
    else:
        assert why is not None
        assert expected in why


def test_the_splitter_and_the_rules_catch_a_bad_quickstart() -> None:
    bad = split(
        "Run it:\n\n````sh\n```\ndocker compose\nup\nuv run python -m companion \\\n"
        "  start < x | y\necho 'unclosed\nuv run python -m companion gate 'x\n````\n"
    )
    found = companion_calls(bad.code)
    assert found.calls == (("start",),)
    assert found.unparseable == ("uv run python -m companion gate 'x",)
    assert any(rule.search("\n".join(bad.blocks[0])) for rule in FORBIDDEN)
    for command in ("docker compose start", "docker compose -f x.yml create", "docker-compose up"):
        assert FORBIDDEN[0].search(command), command
    assert not FORBIDDEN[0].search("docker compose exec -T propulse ls")
    with pytest.raises(MarkdownError):
        split("```sh\nuv sync\n")


def test_the_why_not_rule_ties_the_negation_to_the_mention() -> None:
    assert WHY_NOT.search("through the companion, not `docker compose up`: the key")
    assert not WHY_NOT.search("This is not hard. Run `docker compose up`.")


def test_links_with_titles_and_escaping_links_are_read() -> None:
    page = REPO_ROOT / "docs" / "QUICKSTART.md"
    doc = Document(
        blocks=(),
        prose=(
            '[a](adr/README.md "title") [b](<adr/README.md>) [c](../../outside.md)',
            "`criteria.example.toml` `cv.docx` `host.docker.internal` `models.toml`",
        ),
    )
    cited = cited_paths(doc, page)
    assert cited.paths == (
        "docs/adr/README.md",
        "docs/adr/README.md",
        "criteria.example.toml",
        "propulse/config/models.toml",
    )
    assert cited.escaping == ("../../outside.md",)


def test_table_rows_split_on_unescaped_pipes_only() -> None:
    assert table_cells(r"| a \| b | c |") == (r"a \| b", "c")
