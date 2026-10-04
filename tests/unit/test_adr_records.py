"""Every decision record keeps its shape and states a cost, and the index lists it honestly.

Each ``docs/adr/NNNN-*.md`` has a ``Status`` line and the four sections Context, Decision,
Alternatives considered and Consequences; its Consequences carry at least one labelled cost or
risk paragraph in the house style; every appended ``## Amendment — date`` section is named on
its ``Status`` line; every ``Amends:`` link is answered by an "Amended by" on the target's
``Status`` line; a superseded record links its successor; and the index lists each record once,
in order, with a one-line summary whose amendment and supersession notes match the record's.
"""

import re
from dataclasses import dataclass
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
ADR_DIR = REPO_ROOT / "docs" / "adr"
INDEX = ADR_DIR / "README.md"
RECORD_GLOB = "[0-9][0-9][0-9][0-9]-*.md"

REQUIRED_SECTIONS = ("Context", "Decision", "Alternatives considered", "Consequences")
# The labels the records use for what a decision costs or risks. A bare "cost" in prose does
# not count: "it costs nothing" is not a cost.
COST_LABEL = re.compile(
    r"^\*\*(?:Cost|Fragile|A live risk|A sharp edge|A dependency on|A currency exposure"
    r"|A new exposure|The weakest link|Known limitation)[^*\n]*\*\*",
    re.MULTILINE,
)
DASH = r"[-–—]"
STATUS_LINE = re.compile(r"^- \*\*Status:\*\*(?P<status>.+)$", re.MULTILINE | re.IGNORECASE)
AMENDS_LINE = re.compile(r"^- \*\*Amends:\*\*(?P<amends>.+)$", re.MULTILINE | re.IGNORECASE)
SECTION_HEADING = re.compile(r"^##\s+(?P<title>.+?)\s*$", re.MULTILINE)
CONSEQUENCES_HEADING = re.compile(r"^##\s+Consequences\s*$", re.MULTILINE | re.IGNORECASE)
AMENDMENT_SECTION = re.compile(
    rf"^##\s+Amendment\s*{DASH}\s*(?P<date>\d{{4}}-\d{{2}}-\d{{2}})", re.MULTILINE | re.IGNORECASE
)
RECORD_LINK = re.compile(r"\]\((?P<target>\d{4}-[A-Za-z0-9-]+\.md)\)")
ADR_LINK = re.compile(r"\[ADR-(?P<number>\d{4})\]\((?P<target>[^)\s]+\.md)\)")
AMENDED_BY = re.compile(r"amended by\s*\[?(?:ADR-)?(?P<number>\d{4})", re.IGNORECASE)
AMENDED_ON = re.compile(r"amended\s+(?:on\s+)?(?P<date>\d{4}-\d{2}-\d{2})", re.IGNORECASE)
SUPERSEDED = re.compile(r"\bsuperseded\b", re.IGNORECASE)
SUPERSEDED_BY = re.compile(r"superseded by\s*\[?(?:ADR-)?(?P<number>\d{4})", re.IGNORECASE)
UNESCAPED_PIPE = re.compile(r"(?<!\\)\|")


@dataclass(frozen=True)
class IndexRow:
    """One row of the index table: the linked file and its one-line summary."""

    target: str
    summary: str


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8").replace("\r\n", "\n")


def _records() -> list[Path]:
    return sorted(ADR_DIR.glob(RECORD_GLOB))


def _number(name: str) -> str:
    return name[:4]


def _plain(text: str) -> str:
    """The text without bold markers, so notes read the same however they are emphasised."""
    return text.replace("**", "")


def status_of(text: str) -> str | None:
    """The record's ``Status`` line, without its label, or ``None`` when it has none."""
    match = STATUS_LINE.search(text)
    return match.group("status").strip() if match else None


def consequences_span(text: str) -> tuple[int, int] | None:
    """Where the ``## Consequences`` body starts and ends, up to the next ``##`` heading."""
    heading = CONSEQUENCES_HEADING.search(text)
    if heading is None:
        return None
    following = SECTION_HEADING.search(text, heading.end())
    return heading.end(), following.start() if following else len(text)


def missing_sections(text: str) -> list[str]:
    """The required section titles the record does not carry as ``##`` headings."""
    titles = {match.group("title").lower() for match in SECTION_HEADING.finditer(text)}
    return [title for title in REQUIRED_SECTIONS if title.lower() not in titles]


def states_a_cost(text: str) -> bool:
    """Whether the record's Consequences carry at least one labelled cost or risk paragraph."""
    span = consequences_span(text)
    return span is not None and COST_LABEL.search(text, span[0], span[1]) is not None


def amendment_notes(text: str) -> frozenset[str]:
    """The amendments a line notes: ``by NNNN`` for another record, the date for a section."""
    plain = _plain(text)
    by_record = {f"by {match.group('number')}" for match in AMENDED_BY.finditer(plain)}
    on_date = {match.group("date") for match in AMENDED_ON.finditer(plain)}
    return frozenset(by_record | on_date)


def successor_of(text: str) -> str | None:
    """The record number a line names as the successor, or ``None`` when it names none."""
    match = SUPERSEDED_BY.search(_plain(text))
    return match.group("number") if match else None


def unnamed_amendments(text: str) -> list[str]:
    """The dates of appended ``## Amendment — date`` sections the Status line does not name."""
    noted = amendment_notes(status_of(text) or "")
    return [
        match.group("date")
        for match in AMENDMENT_SECTION.finditer(text)
        if match.group("date") not in noted
    ]


def _existing(number: str, target: str) -> bool:
    return target.startswith(f"{number}-") and (ADR_DIR / target).is_file()


def successor_problems(name: str, status: str) -> list[str]:
    """What is wrong with a superseded record's successor link, if anything."""
    if not SUPERSEDED.search(status):
        return []
    successor = successor_of(status)
    if successor is None:
        return [f"{name}: superseded, but its Status line names no successor"]
    targets = [match.group("target") for match in RECORD_LINK.finditer(status)]
    if not any(_existing(successor, target) for target in targets):
        return [f"{name}: superseded, but its Status line links no existing {successor} file"]
    return []


def record_problems(name: str, text: str) -> list[str]:
    """Everything wrong with one record on its own: shape, cost, amendments, supersession."""
    problems = [f"{name}: no '## {title}' section" for title in missing_sections(text)]
    status = status_of(text)
    if status is None:
        problems.append(f"{name}: no '- **Status:**' line")
    if not states_a_cost(text):
        problems.append(f"{name}: its Consequences carry no labelled cost")
    problems.extend(
        f"{name}: its Amendment of {date} is not named on its Status line"
        for date in unnamed_amendments(text)
    )
    problems.extend(successor_problems(name, status or ""))
    return problems


def amends_problems(name: str, text: str, statuses: dict[str, str]) -> list[str]:
    """Each ``Amends:`` link must exist and be answered on the target's Status line."""
    problems: list[str] = []
    for line in AMENDS_LINE.finditer(text):
        for link in ADR_LINK.finditer(line.group("amends")):
            number, target = link.group("number"), link.group("target")
            if not _existing(number, target):
                problems.append(f"{name}: amends {number}, but links no existing {number} file")
            elif f"by {_number(name)}" not in amendment_notes(statuses.get(target, "")):
                problems.append(f"{name}: amends {number}, whose Status line does not say so")
    return problems


def index_rows(index_text: str) -> list[IndexRow]:
    """The index table's record rows, in the order they appear."""
    rows: list[IndexRow] = []
    for line in index_text.splitlines():
        stripped = line.strip()
        if not stripped.startswith("|"):
            continue
        cells = [cell.strip() for cell in UNESCAPED_PIPE.split(stripped.strip("|"))]
        link = RECORD_LINK.search(cells[0]) if len(cells) >= 3 else None
        if link is None:
            continue
        rows.append(IndexRow(target=link.group("target"), summary=" | ".join(cells[2:])))
    return rows


def index_problems(name: str, text: str, rows: dict[str, IndexRow]) -> list[str]:
    """Everything wrong with the way the index lists one record."""
    row = rows.get(name)
    if row is None:
        return [f"{name}: not linked from the index"]
    problems: list[str] = []
    if not row.summary:
        problems.append(f"{name}: its index row has no one-line summary")
    status = status_of(text) or ""
    if amendment_notes(status) != amendment_notes(row.summary):
        problems.append(
            f"{name}: Status notes amendments {sorted(amendment_notes(status))}, "
            f"the index row {sorted(amendment_notes(row.summary))}"
        )
    if successor_of(status) != successor_of(row.summary):
        problems.append(f"{name}: Status and index row disagree on its successor")
    return problems


def _index_by_target() -> dict[str, IndexRow]:
    return {row.target: row for row in index_rows(_read(INDEX))}


# --- the real records ---------------------------------------------------------------------


def test_the_adr_folder_holds_records_with_unique_numbers() -> None:
    numbers = [_number(record.name) for record in _records()]
    assert numbers, f"no decision record found in {ADR_DIR}"
    assert len(numbers) == len(set(numbers)), f"duplicate record numbers: {numbers}"


@pytest.mark.parametrize("record", _records(), ids=lambda path: path.name[:4])
def test_each_record_keeps_its_shape_and_states_a_cost(record: Path) -> None:
    assert record_problems(record.name, _read(record)) == []


@pytest.mark.parametrize("record", _records(), ids=lambda path: path.name[:4])
def test_each_amends_link_is_answered_by_its_target(record: Path) -> None:
    statuses = {other.name: status_of(_read(other)) or "" for other in _records()}
    assert amends_problems(record.name, _read(record), statuses) == []


@pytest.mark.parametrize("record", _records(), ids=lambda path: path.name[:4])
def test_the_index_lists_each_record_honestly(record: Path) -> None:
    assert index_problems(record.name, _read(record), _index_by_target()) == []


def test_the_index_lists_each_existing_record_once_in_numeric_order() -> None:
    targets = [row.target for row in index_rows(_read(INDEX))]
    assert targets == sorted({record.name for record in _records()})


# --- the checks themselves ------------------------------------------------------------------


def _with_consequences(text: str, body: str) -> str:
    """The record with its Consequences body replaced, spliced by position."""
    span = consequences_span(text)
    assert span is not None
    start, end = span
    return text[:start] + body + text[end:]


UNLABELLED_COST_WORDING = (
    "\n\n**Good.** It costs nothing.\n\n**Good.** There is no cost, and the cost cap holds.\n\n",
    "\n\nThe cost is low; it costs nothing to run.\n\n",
)


@pytest.mark.parametrize("body", UNLABELLED_COST_WORDING)
@pytest.mark.parametrize("record", _records(), ids=lambda path: path.name[:4])
def test_consequences_that_only_mention_cost_fail(record: Path, body: str) -> None:
    broken = _with_consequences(_read(record), body)
    assert f"{record.name}: its Consequences carry no labelled cost" in record_problems(
        record.name, broken
    )


def test_a_missing_section_fails_the_record() -> None:
    text = _read(ADR_DIR / "0001-agents-live-in-exactly-one-place.md")
    broken = text.replace("## Alternatives considered", "## Options", 1)
    assert "x: no '## Alternatives considered' section" in record_problems("x", broken)


def test_crlf_and_heading_case_are_tolerated(tmp_path: Path) -> None:
    text = _read(ADR_DIR / "0001-agents-live-in-exactly-one-place.md")
    variant = tmp_path / "0001-variant.md"
    variant.write_bytes(
        text.replace("## Consequences", "## consequences").replace("\n", "\r\n").encode("utf-8")
    )
    assert record_problems("x", _read(variant)) == []


def test_a_superseded_record_without_a_successor_fails() -> None:
    text = "- **Status:** superseded on 2026-09-22\n"
    assert "x: superseded, but its Status line names no successor" in record_problems("x", text)


def test_a_successor_link_to_the_wrong_file_fails() -> None:
    text = (
        "- **Status:** Superseded by [ADR-0008](0002-ports-and-adapters-with-one-llm-gateway.md)\n"
    )
    assert "x: superseded, but its Status line links no existing 0008 file" in record_problems(
        "x", text
    )


@pytest.mark.parametrize(
    "heading",
    [
        "## Amendment — 2026-10-03 (story 4.2)",
        "## amendment - 2026-10-03",
        "## AMENDMENT – 2026-10-03",
    ],
)
def test_an_amendment_section_missing_from_the_status_line_fails(heading: str) -> None:
    text = f"- **Status:** Accepted\n\n{heading}\n\nA change.\n"
    assert "x: its Amendment of 2026-10-03 is not named on its Status line" in record_problems(
        "x", text
    )


@pytest.mark.parametrize(
    "status", ["Accepted · **Amended 2026-10-03**", "Accepted, amended on 2026-10-03"]
)
def test_an_amendment_section_named_on_the_status_line_passes(status: str) -> None:
    text = f"- **Status:** {status}\n\n## Amendment — 2026-10-03\n\nA change.\n"
    assert unnamed_amendments(text) == []


def test_an_amends_link_unanswered_by_its_target_fails() -> None:
    target = "0006-local-first-inference-with-a-metered-cloud-fallback.md"
    text = f"- **Amends:** [ADR-0006]({target})\n"
    assert amends_problems("0099-x.md", text, {target: "Accepted"}) == [
        "0099-x.md: amends 0006, whose Status line does not say so"
    ]
    assert amends_problems("0099-x.md", text, {target: "Accepted · amended by ADR-0099"}) == []


def test_an_amends_link_to_a_missing_file_fails() -> None:
    text = "- **Amends:** [ADR-0006](0006-no-such-record.md)\n"
    assert amends_problems("0099-x.md", text, {}) == [
        "0099-x.md: amends 0006, but links no existing 0006 file"
    ]


def test_an_amendment_missing_from_the_index_row_fails() -> None:
    text = "- **Status:** Accepted · **Amended 2026-10-03** ([amendment](#a))\n"
    rows = {"x": IndexRow(target="x", summary="A one-line summary")}
    assert index_problems("x", text, rows) == [
        "x: Status notes amendments ['2026-10-03'], the index row []"
    ]


def test_a_record_missing_from_the_index_fails() -> None:
    assert index_problems("x", "- **Status:** Accepted\n", {}) == ["x: not linked from the index"]


def test_an_escaped_pipe_stays_inside_the_summary() -> None:
    index = "| [0001](0001-a.md) | Title | One \\| two | three |\n"
    assert index_rows(index) == [IndexRow(target="0001-a.md", summary="One \\| two | three")]
