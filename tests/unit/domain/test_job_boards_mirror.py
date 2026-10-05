"""The frontend's job-board list mirrors the server's denylist exactly (story 9.1).

``Coller l'annonce`` refuses a lone job-board link as an apply URL in the browser, before
anything is sent; the boards it knows must be the ones the server refuses by name.
"""

import re
from pathlib import Path

from propulse.domain.job_boards import JOB_BOARD_BRANDS, JOB_BOARD_DOMAINS, MAX_SUFFIX_LABEL

MIRROR = Path(__file__).resolve().parents[3] / "frontend" / "src" / "clipboard" / "jobBoards.ts"
ARRAY = r"export const {name} = \[(?P<body>[^\]]*)\] as const;"
STRING = re.compile(r'"([^"]+)"')


def _listed(source: str, name: str) -> tuple[str, ...]:
    found = re.search(ARRAY.format(name=name), source)
    assert found is not None, f"{name} is not in {MIRROR.name}"
    return tuple(STRING.findall(found.group("body")))


def test_the_frontend_lists_the_same_boards_in_the_same_order() -> None:
    source = MIRROR.read_text(encoding="utf-8")

    assert _listed(source, "JOB_BOARD_DOMAINS") == JOB_BOARD_DOMAINS
    assert _listed(source, "JOB_BOARD_BRANDS") == JOB_BOARD_BRANDS
    assert f"const MAX_SUFFIX_LABEL = {MAX_SUFFIX_LABEL};" in source
