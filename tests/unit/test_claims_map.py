"""Every claim the repository makes points at a proof that exists (story 7.5).

``docs/claims.md`` holds one table, Claim | Proof | Kind | What it checks. Every link in it must
resolve to a file in the repository, and a ``#anchor`` to a heading of that file (or of the page
itself). A ``CI gate`` row's proof is a test file, ``pyproject.toml`` or the CI workflow, and a
row citing the workflow or ``pyproject.toml`` names a step the workflow really runs, and so does a
row citing a test the main ``pytest`` step deselects (the ``browser`` witness); an ``ADR``
row's proof is a decision record under ``docs/adr/``. Every claim has at least one ``CI gate``
row, except those allowed below with a reason. When ``README.md`` exists, every bullet under its
``## What this repository claims`` heading must be a claim of the table, and it must link
``docs/claims.md``; until story 7.1 writes the README, that half is skipped.
"""

import re
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from urllib.parse import unquote

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
CLAIMS = REPO_ROOT / "docs" / "claims.md"
README = REPO_ROOT / "README.md"
WORKFLOW = Path(".github/workflows/ci.yml")
PYPROJECT = Path("pyproject.toml")
README_HEADING = "What this repository claims"
HEADER = ("Claim", "Proof", "Kind", "What it checks")
CI_GATE = "CI gate"
ADR = "ADR"
KINDS = frozenset({CI_GATE, ADR})
CI_GATE_FILES = frozenset({PYPROJECT, WORKFLOW})
ADR_DIR = Path("docs/adr")
ADR_NAME = re.compile(r"^\d{4}-[a-z0-9-]+\.md$")
TEST_NAME = re.compile(r"^test_\w+\.py$")

# A link target may hold balanced parentheses: [text](path_(1).md).
LINK = re.compile(r"\[(?P<text>[^\]]*)\]\((?P<target>(?:[^()\s]|\([^()\s]*\))+)\)")
UNESCAPED_PIPE = re.compile(r"(?<!\\)\|")
DELIMITER_CELL = re.compile(r"^:?-{3,}:?$")
# A closing run of ``#`` is stripped only after a space, so "C#" keeps its sign.
HEADING = re.compile(r"^ {0,3}(?P<level>#{1,6})[ \t]+(?P<title>.+?)(?:[ \t]+#+)?[ \t]*$")
FENCE = re.compile(r"^ {0,3}(?P<mark>`{3,}|~{3,})")
BULLET = re.compile(r"^(?P<indent> *)[-*+][ \t]+(?P<text>.*)$")
INLINE_HTML = re.compile(r"<[^>]+>")
SECTION_LEVEL = 2
"""The README's claims section is a level-2 heading; it ends at the next of level 1 or 2."""
EXTERNAL = re.compile(r"^[a-z][a-z0-9+.-]*:", re.IGNORECASE)


class Claim(StrEnum):
    """The load-bearing claims the map must hold, each as the table words it."""

    AGENTS_IN_ENSEMBLE = "Agents live in exactly one place, the Ensemble"
    NEVER_SUBMITS = "ProPulse has no operation that submits an application"
    LOCAL_FIRST = (
        "Inference is local first; a role runs on a hosted model only when the user chooses one,"
        " and the shipped `models.toml` gives the Judge a hosted fallback that a stored Anthropic"
        " key switches on"
    )
    ENCRYPTED_AT_REST = (
        "The store is encrypted at rest; its key is never written to disk, and the container"
        " cannot reach the keychain"
    )
    TRACES_LOCAL = "Traces stay on the user's machine"
    CLOSED_EGRESS = "Outbound traffic goes only to declared destinations"
    REPOSITORY_CLEAN = "No secrets are in the repository"
    ENSEMBLE_MEASURED = (
        "The Ensemble's measurement against a single prompt has a harness and a CI gate"
    )
    COVERAGE = "The backend coverage figure is the one CI measures"


ADR_ONLY_ALLOWED: dict[Claim, str] = {}
"""Claims that may stand on a decision record alone, each with the reason."""

WORKFLOW_STEPS: dict[Claim, str] = {
    Claim.ENCRYPTED_AT_REST: "and encrypts the store",
    Claim.REPOSITORY_CLEAN: "- name: secret-scan",
    Claim.ENSEMBLE_MEASURED: "run: uv run --locked python scripts/eval_gate.py",
    Claim.COVERAGE: "run: uv run --locked python scripts/coverage_badge.py --check",
}
"""For each claim citing the workflow, the step it relies on, as the workflow writes it."""
TEST_STEPS: dict[Path, str] = {
    Path("tests/integration/test_form_driver_browser.py"): (
        "- name: form driver on a real browser (the zero-/submitted witness)"
    ),
}
"""Test files deselected from the main ``pytest`` step, and the workflow step that runs them."""
PYPROJECT_STEP = "run: uv run --locked lint-imports"
"""``pyproject.toml`` proves a claim through its import-linter contracts, run by this step."""


@dataclass(frozen=True)
class ClaimRow:
    """One row of the claims table."""

    claim: str
    proof: str
    kind: str
    checks: str


# --------------------------------------------------------------------------- Markdown reading


def without_fences(text: str) -> list[str]:
    """The lines of ``text``, each line inside a fenced code block replaced by an empty one."""
    lines = []
    fence: str | None = None
    for line in text.splitlines():
        match = FENCE.match(line)
        if fence is None and match is not None:
            fence = match["mark"]
            lines.append("")
        elif fence is not None:
            if (
                match is not None
                and match["mark"][0] == fence[0]
                and len(match["mark"]) >= len(fence)
            ):
                fence = None
            lines.append("")
        else:
            lines.append(line)
    return lines


def slug(heading: str) -> str:
    """The anchor GitHub gives a Markdown ``heading``, before any duplicate suffix."""
    text = LINK.sub(lambda match: match["text"], heading)
    text = INLINE_HTML.sub("", text).strip().lower()
    text = re.sub(r"[^\w\- ]", "", text)
    return text.replace(" ", "-")


def anchors(text: str) -> set[str]:
    """Every heading anchor of ``text``: duplicates take ``-1``, ``-2``, as GitHub numbers them."""
    seen: dict[str, int] = {}
    found = set()
    for line in without_fences(text):
        match = HEADING.match(line)
        if match is None:
            continue
        base = slug(match["title"])
        count = seen.get(base, 0)
        seen[base] = count + 1
        found.add(base if count == 0 else f"{base}-{count}")
    return found


def _split_target(target: str) -> tuple[str, str]:
    path_part, _, anchor = target.partition("#")
    return unquote(path_part), unquote(anchor)


# --------------------------------------------------------------------------- the table


def _cells(line: str) -> list[str]:
    body = line.strip()
    body = body.removeprefix("|")
    if body.endswith("|") and not body.endswith("\\|"):
        body = body[:-1]
    return [cell.strip().replace("\\|", "|") for cell in UNESCAPED_PIPE.split(body)]


def parse_rows(text: str) -> list[ClaimRow]:
    """The rows of the one table whose header is :data:`HEADER`.

    Raises:
        ValueError: There is no such table, or a row does not have four cells.
    """
    lines = without_fences(text)
    starts = [
        index
        for index, line in enumerate(lines)
        if line.lstrip().startswith("|") and tuple(_cells(line)) == HEADER
    ]
    if not starts:
        raise ValueError(f"no table with the header {' | '.join(HEADER)}")
    body = lines[starts[0] + 1 :]
    if not body or not all(DELIMITER_CELL.match(cell) for cell in _cells(body[0])):
        raise ValueError("the claims table has no delimiter row")
    rows = []
    for line in body[1:]:
        if not line.lstrip().startswith("|"):
            break
        cells = _cells(line)
        if len(cells) != len(HEADER):
            raise ValueError(f"a row has {len(cells)} cells, not {len(HEADER)}: {line}")
        rows.append(ClaimRow(*cells))
    return rows


def link_problems(text: str, source: Path, root: Path) -> list[str]:
    """Each local link in ``text`` (the file ``source``) that does not resolve under ``root``."""
    problems = []
    for match in LINK.finditer("\n".join(without_fences(text))):
        target = match["target"]
        if EXTERNAL.match(target):
            problems.append(f"{target}: proofs are files in the repository, not external links")
            continue
        path_part, anchor = _split_target(target)
        resolved = (source.parent / path_part).resolve() if path_part else source.resolve()
        if not resolved.is_relative_to(root.resolve()):
            problems.append(f"{target}: outside the repository")
        elif not resolved.is_file():
            problems.append(f"{target}: no such file")
        elif anchor and anchor not in anchors(resolved.read_text(encoding="utf-8")):
            problems.append(f"{target}: no heading with the anchor #{anchor}")
    return problems


def proof_path(row: ClaimRow, source: Path, root: Path) -> Path | None:
    """The repository-relative file ``row``'s single proof link names, if it names one."""
    links = list(LINK.finditer(row.proof))
    if len(links) != 1:
        return None
    path_part, _ = _split_target(links[0]["target"])
    path = (source.parent / path_part).resolve() if path_part else source.resolve()
    if not path.is_relative_to(root.resolve()):
        return None
    return path.relative_to(root.resolve())


def kind_problem(row: ClaimRow, source: Path, root: Path) -> str | None:
    """Why ``row``'s proof is not of its ``Kind``, or ``None`` when it is."""
    count = len(LINK.findall(row.proof))
    if count != 1:
        return f"{row.claim}: the proof must be exactly one link, not {count}"
    relative = proof_path(row, source, root)
    if relative is None:
        return f"{row.claim}: the proof is outside the repository"
    if row.kind not in KINDS:
        return f"{row.claim}: {row.kind!r} is not a kind ({', '.join(sorted(KINDS))})"
    if row.kind == CI_GATE:
        is_test = relative.parts[:1] == ("tests",) and TEST_NAME.match(relative.name) is not None
        if not (is_test or relative in CI_GATE_FILES):
            return f"{row.claim}: a CI gate's proof is a test file, pyproject.toml or the workflow"
    elif relative.parent != ADR_DIR or not ADR_NAME.match(relative.name):
        return f"{row.claim}: an ADR row's proof is a record under docs/adr/"
    return None


def step_problems(rows: list[ClaimRow], source: Path, root: Path, workflow: str) -> list[str]:
    """Each row citing the workflow or ``pyproject.toml`` whose step the workflow does not run."""
    problems = []
    for row in rows:
        relative = proof_path(row, source, root)
        if relative == PYPROJECT and PYPROJECT_STEP not in workflow:
            problems.append(f"{row.claim}: the workflow runs no `{PYPROJECT_STEP}` step")
        elif relative == WORKFLOW:
            step = WORKFLOW_STEPS.get(Claim(row.claim)) if row.claim in set(Claim) else None
            if step is None:
                problems.append(f"{row.claim}: cites the workflow, but names no step to check")
            elif step not in workflow:
                problems.append(f"{row.claim}: the workflow has no step `{step}`")
        elif relative in TEST_STEPS and TEST_STEPS[relative] not in workflow:
            problems.append(f"{row.claim}: the workflow has no step `{TEST_STEPS[relative]}`")
    return problems


def gateless_claims(rows: list[ClaimRow]) -> set[str]:
    """The claims with no ``CI gate`` row."""
    return {row.claim for row in rows} - {row.claim for row in rows if row.kind == CI_GATE}


# --------------------------------------------------------------------------- the README


def normalise(text: str) -> str:
    """``text`` without Markdown emphasis, code marks, link targets or a final full stop."""
    text = LINK.sub(lambda match: match["text"], text)
    text = re.sub(r"[*_`]", "", text)
    return " ".join(text.split()).rstrip(".").casefold()


def readme_claims(readme: str) -> list[str]:
    """The top-level bullets under :data:`README_HEADING`, up to the next heading of level 1 or 2.

    A bullet's wrapped lines are joined to it; nested bullets and fenced code are ignored.

    Raises:
        ValueError: The README has no such heading.
    """
    lines = without_fences(readme)
    starts = [
        index
        for index, line in enumerate(lines)
        if (match := HEADING.match(line)) is not None
        and len(match["level"]) == SECTION_LEVEL
        and match["title"].strip() == README_HEADING
    ]
    if not starts:
        raise ValueError(f"the README has no '## {README_HEADING}' heading")
    claims: list[str] = []
    wrapping = False
    for line in lines[starts[0] + 1 :]:
        heading = HEADING.match(line)
        if heading is not None and len(heading["level"]) <= SECTION_LEVEL:
            break
        bullet = BULLET.match(line)
        if bullet is not None and len(bullet["indent"]) <= 1:
            claims.append(bullet["text"].strip())
            wrapping = True
        elif bullet is not None or heading is not None or not line.strip():
            wrapping = False  # a nested bullet, a deeper heading or a blank line ends the wrap
        elif wrapping and line.startswith((" ", "\t")):
            claims[-1] = f"{claims[-1]} {line.strip()}"
        else:
            wrapping = False
    return claims


def readme_problems(readme: str, rows: list[ClaimRow]) -> list[str]:
    """Why the README's claims section and ``rows`` disagree; empty when they agree."""
    try:
        bullets = readme_claims(readme)
    except ValueError as err:
        return [str(err)]
    known = {normalise(row.claim) for row in rows}
    problems = [
        f"the README claims {bullet!r}, which docs/claims.md does not prove"
        for bullet in bullets
        if normalise(bullet) not in known
    ]
    if not bullets:
        problems.append(f"the README's '{README_HEADING}' section lists no claim")
    linked = {
        _split_target(match["target"])[0]
        for match in LINK.finditer("\n".join(without_fences(readme)))
    }
    if not linked & {"docs/claims.md", "./docs/claims.md"}:
        problems.append("the README does not link docs/claims.md")
    return problems


# --------------------------------------------------------------------------- the real files


def _rows() -> list[ClaimRow]:
    return parse_rows(CLAIMS.read_text(encoding="utf-8"))


def test_the_claims_table_parses_with_every_load_bearing_claim() -> None:
    claims = {row.claim for row in _rows()}

    assert {str(claim) for claim in Claim} <= claims


def test_every_link_on_the_claims_page_resolves() -> None:
    text = CLAIMS.read_text(encoding="utf-8")

    assert link_problems(text, CLAIMS, REPO_ROOT) == []


def test_every_row_has_one_proof_of_its_kind_and_says_what_it_checks() -> None:
    rows = _rows()

    assert [kind_problem(row, CLAIMS, REPO_ROOT) for row in rows] == [None] * len(rows)
    assert all(row.claim and row.checks for row in rows)


def test_every_workflow_citation_names_a_step_the_workflow_runs() -> None:
    workflow = (REPO_ROOT / WORKFLOW).read_text(encoding="utf-8")

    assert step_problems(_rows(), CLAIMS, REPO_ROOT, workflow) == []


def test_every_claim_has_a_ci_gate_unless_allowed_with_a_reason() -> None:
    assert gateless_claims(_rows()) <= {str(claim) for claim in ADR_ONLY_ALLOWED}
    assert all(reason.strip() for reason in ADR_ONLY_ALLOWED.values())


def test_the_readme_claims_only_what_the_map_proves() -> None:
    if not README.is_file():
        pytest.skip("README.md is written in story 7.1; the claims coupling applies from then")

    assert readme_problems(README.read_text(encoding="utf-8"), _rows()) == []


# --------------------------------------------------------------------------- the checks themselves

SAMPLE_TABLE = """\
| Claim | Proof | Kind | What it checks |
|---|---|---|---|
| A claim | [record](adr/0001-a-record.md#decision) | ADR | it |
| A claim | [test](../tests/unit/test_thing.py) | CI gate | it |
"""


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A miniature repository the sample table's links resolve in."""
    (tmp_path / "docs" / "adr").mkdir(parents=True)
    (tmp_path / "docs" / "adr" / "0001-a-record.md").write_text(
        "# ADR-0001\n\n## Decision\n\n```md\n## Fenced\n```\n\n## Notes\n\n## Notes\n\n"
        "## Use C#\n\n## The <code>store</code>\n",
        encoding="utf-8",
    )
    (tmp_path / "tests" / "unit").mkdir(parents=True)
    (tmp_path / "tests" / "unit" / "test_thing.py").write_text("", encoding="utf-8")
    (tmp_path / "tests" / "unit" / "test_a b(1).py").write_text("", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text("", encoding="utf-8")
    return tmp_path


def _source(repo: Path) -> Path:
    return repo / "docs" / "claims.md"


def test_a_sample_table_passes(repo: Path) -> None:
    rows = parse_rows(SAMPLE_TABLE)

    assert len(rows) == 2
    assert link_problems(SAMPLE_TABLE, _source(repo), repo) == []
    assert [kind_problem(row, _source(repo), repo) for row in rows] == [None, None]


def test_a_proof_pointing_at_a_missing_file_fails(repo: Path) -> None:
    table = SAMPLE_TABLE.replace("test_thing.py", "test_gone.py")

    assert link_problems(table, _source(repo), repo) == ["../tests/unit/test_gone.py: no such file"]


def test_an_anchor_to_a_missing_heading_fails(repo: Path) -> None:
    table = SAMPLE_TABLE.replace("#decision", "#consequences")

    assert link_problems(table, _source(repo), repo) == [
        "adr/0001-a-record.md#consequences: no heading with the anchor #consequences"
    ]


@pytest.mark.parametrize(
    ("anchor", "found"),
    [
        ("notes", True),
        ("notes-1", True),
        ("notes-2", False),
        ("fenced", False),
        ("use-c", True),
        ("the-store", True),
    ],
)
def test_anchors_follow_github_numbering_fences_and_inline_html(
    repo: Path, anchor: str, found: bool
) -> None:
    table = SAMPLE_TABLE.replace("#decision", f"#{anchor}")

    assert (link_problems(table, _source(repo), repo) == []) is found


def test_a_heading_keeps_a_hash_that_follows_no_space() -> None:
    assert anchors("## Use C#\n## Closed ##\n") == {"use-c", "closed"}
    match = HEADING.match("## Use C#")
    assert match is not None and match["title"] == "Use C#"


def test_a_same_page_anchor_resolves_against_the_page_itself(tmp_path: Path) -> None:
    page = tmp_path / "claims.md"
    page.write_text("# Claims\n\n## Proofs\n\nSee [the proofs](#proofs).\n", encoding="utf-8")

    assert link_problems(page.read_text(encoding="utf-8"), page, tmp_path) == []
    assert link_problems("See [x](#nowhere).", page, tmp_path) == [
        "#nowhere: no heading with the anchor #nowhere"
    ]


def test_percent_encoded_paths_and_parentheses_in_targets_resolve(repo: Path) -> None:
    text = "[t](../tests/unit/test_a%20b(1).py)"

    assert link_problems(text, _source(repo), repo) == []


def test_links_inside_a_fence_are_not_checked(repo: Path) -> None:
    text = "```\n[gone](../missing.py)\n```\n"

    assert link_problems(text, _source(repo), repo) == []


@pytest.mark.parametrize(
    "target", ["https://example.org/proof", "../../outside.md", "../tests/unit/test_thing.py#x"]
)
def test_external_outside_or_unanchored_links_fail(repo: Path, target: str) -> None:
    table = SAMPLE_TABLE.replace("../tests/unit/test_thing.py", target)

    assert len(link_problems(table, _source(repo), repo)) == 1


@pytest.mark.parametrize(
    ("proof", "kind", "reason"),
    [
        ("[t](../tests/unit/test_thing.py)", "Test", "is not a kind"),
        ("[r](adr/0001-a-record.md)", "CI gate", "a CI gate's proof"),
        ("[p](../pyproject.toml)", "ADR", "an ADR row's proof"),
        ("[t](../tests/unit/test_thing.py)", "ADR", "an ADR row's proof"),
        ("no link", "ADR", "exactly one link"),
        ("[a](../pyproject.toml) [b](../pyproject.toml)", "CI gate", "exactly one link"),
    ],
)
def test_a_proof_not_of_its_kind_fails(repo: Path, proof: str, kind: str, reason: str) -> None:
    problem = kind_problem(ClaimRow("A claim", proof, kind, "it"), _source(repo), repo)

    assert problem is not None and reason in problem


def test_pyproject_is_a_ci_gate_proof(repo: Path) -> None:
    row = ClaimRow("A claim", "[p](../pyproject.toml)", "CI gate", "it")

    assert kind_problem(row, _source(repo), repo) is None


def test_a_workflow_citation_needs_its_step_in_the_workflow(repo: Path) -> None:
    rows = [
        ClaimRow(Claim.REPOSITORY_CLEAN, "[w](../.github/workflows/ci.yml)", CI_GATE, "it"),
        ClaimRow("Unknown", "[w](../.github/workflows/ci.yml)", CI_GATE, "it"),
        ClaimRow(Claim.AGENTS_IN_ENSEMBLE, "[p](../pyproject.toml)", CI_GATE, "it"),
    ]

    assert step_problems(rows, _source(repo), repo, "steps: []") == [
        f"{Claim.REPOSITORY_CLEAN}: the workflow has no step `- name: secret-scan`",
        "Unknown: cites the workflow, but names no step to check",
        f"{Claim.AGENTS_IN_ENSEMBLE}: the workflow runs no `{PYPROJECT_STEP}` step",
    ]
    workflow = f"      - name: secret-scan\n        {PYPROJECT_STEP}\n"
    assert step_problems([rows[0], rows[2]], _source(repo), repo, workflow) == []


def test_a_claim_on_adrs_alone_is_gateless() -> None:
    rows = [
        ClaimRow("Only ADR", "[r](adr/0001-a-record.md)", ADR, "it"),
        ClaimRow("Gated", "[t](../tests/unit/test_thing.py)", CI_GATE, "it"),
        ClaimRow("Gated", "[r](adr/0001-a-record.md)", ADR, "it"),
    ]

    assert gateless_claims(rows) == {"Only ADR"}


def test_a_missing_or_malformed_table_is_refused() -> None:
    with pytest.raises(ValueError, match="no table"):
        parse_rows("| Claim | Proof |\n|---|---|\n")
    with pytest.raises(ValueError, match="no delimiter row"):
        parse_rows("| Claim | Proof | Kind | What it checks |\n| a | b | c | d |\n")
    with pytest.raises(ValueError, match="3 cells"):
        parse_rows("| Claim | Proof | Kind | What it checks |\n|---|---|---|---|\n| a | b | c |\n")


def test_escaped_pipes_stay_in_their_cell_even_at_the_end() -> None:
    table = (
        "| Claim | Proof | Kind | What it checks |\n|---|---|---|---|\n"
        "| a \\| b | [p](x.md) | ADR | ends with \\|\n"
    )

    assert parse_rows(table) == [ClaimRow("a | b", "[p](x.md)", "ADR", "ends with |")]


def test_the_slug_matches_githubs_anchors() -> None:
    assert slug("Alternatives considered") == "alternatives-considered"
    assert slug("Amendment — 2026-10-03 (story 4.2)") == "amendment--2026-10-03-story-42"
    assert slug("1. Build the corpus") == "1-build-the-corpus"
    assert slug("The <em>store</em> key") == "the-store-key"


README_SAMPLE = """\
# ProPulse

## What this repository claims

- **A claim**, see [the proof](docs/claims.md).
- A claim

Every claim is proved in [the claims map](docs/claims.md).

## Quickstart

- not a claim
"""


def test_a_readme_whose_claims_are_mapped_passes() -> None:
    rows = parse_rows(SAMPLE_TABLE)

    assert readme_claims(README_SAMPLE) == [
        "**A claim**, see [the proof](docs/claims.md).",
        "A claim",
    ]
    readme = README_SAMPLE.replace(", see [the proof](docs/claims.md)", "")
    assert readme_problems(readme, rows) == []


def test_readme_bullets_join_wraps_skip_nesting_fences_and_deeper_headings() -> None:
    readme = (
        "## What this repository claims\n\n"
        "- A wrapped\n  claim\n"
        "  - a nested detail\n    still nested\n"
        "```\n# not a heading\n- not a claim\n```\n"
        "### A sub-heading\n\n"
        "- Another claim\n"
        "## Next\n\n- outside\n"
    )

    assert readme_claims(readme) == ["A wrapped claim", "Another claim"]


def test_a_readme_claim_missing_from_the_map_fails() -> None:
    readme = README_SAMPLE.replace("- A claim\n", "- An unproved claim\n")

    assert readme_problems(readme, parse_rows(SAMPLE_TABLE)) == [
        "the README claims '**A claim**, see [the proof](docs/claims.md).', "
        "which docs/claims.md does not prove",
        "the README claims 'An unproved claim', which docs/claims.md does not prove",
    ]


def test_a_readme_without_the_section_or_the_link_fails() -> None:
    rows = parse_rows(SAMPLE_TABLE)

    assert readme_problems("# ProPulse\n", rows) == [
        f"the README has no '## {README_HEADING}' heading"
    ]
    fenced = f"```\n## {README_HEADING}\n- A claim\n```\n[map](docs/claims.md)\n"
    assert readme_problems(fenced, rows) == [f"the README has no '## {README_HEADING}' heading"]
    unlinked = "## What this repository claims\n\n- A claim\n"
    assert readme_problems(unlinked, rows) == ["the README does not link docs/claims.md"]
    empty = "## What this repository claims\n\nSee [the map](docs/claims.md).\n"
    assert readme_problems(empty, rows) == [
        f"the README's '{README_HEADING}' section lists no claim"
    ]


def test_a_deselected_test_needs_the_step_that_runs_it(tmp_path: Path) -> None:
    witness = tmp_path / "tests" / "integration" / "test_form_driver_browser.py"
    witness.parent.mkdir(parents=True)
    witness.write_text("", encoding="utf-8")
    source = tmp_path / "docs" / "claims.md"
    source.parent.mkdir()
    rows = [
        ClaimRow(
            str(Claim.NEVER_SUBMITS),
            "[t](../tests/integration/test_form_driver_browser.py)",
            CI_GATE,
            "it",
        )
    ]
    step = TEST_STEPS[Path("tests/integration/test_form_driver_browser.py")]

    assert step_problems(rows, source, tmp_path, "steps: []") == [
        f"{Claim.NEVER_SUBMITS}: the workflow has no step `{step}`"
    ]
    assert step_problems(rows, source, tmp_path, f"      {step}\n") == []
