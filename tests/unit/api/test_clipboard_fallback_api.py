"""Story 6.6: the clipboard path stays whole after every driver outcome.

For each status of :data:`~propulse.domain.driver.CLIPBOARD_FALLBACK`, and for an ``ok`` fill
that left fields empty, a pre-fill outcome is recorded through the fake driver, then Copy Package
answers the very block the same snapshot gave with no pre-fill: every field label, every value
the snapshot froze, and the version's ``.docx`` as the CV path.
"""

from collections.abc import Iterator
from typing import Any

import pytest

from propulse.domain.driver import CLIPBOARD_FALLBACK, FALLBACK_BANNERS, DriverStatus
from tests.fixtures.adaptation import adapted_document
from tests.fixtures.observed import LEVER_APPLY, REAL_QUESTION, REAL_SHORT_QUESTION
from tests.fixtures.package_rig import Rig

ANSWER = "I took a retrieval platform to production."
SHORT = "Because the team ships to production."
PACKAGE = "/api/offers/1/package"
PREFILL = "/api/offers/1/form/prefill"


@pytest.fixture
def rig() -> Iterator[Rig]:
    built = Rig()
    with built.client:
        yield built


def _ready(rig: Rig) -> None:
    rig.add(apply_url=LEVER_APPLY)
    rig.gateway.script(adapted_document())
    rig.client.post("/api/offers/1/adapt")
    rig.client.post("/api/offers/1/form/read")
    rig.answers.edit(1, REAL_QUESTION, ANSWER)
    rig.answers.edit(1, REAL_SHORT_QUESTION, SHORT)  # every question answered: the press fills


def _copy(rig: Rig) -> dict[str, Any]:
    response = rig.client.post(PACKAGE)
    assert response.status_code == 200, response.json()
    data: dict[str, Any] = response.json()["data"]
    return data


def _assert_whole(rig: Rig, copied: dict[str, Any]) -> None:
    snapshot = rig.snapshots.rows[-1]
    block = copied["block"]
    for field in snapshot.field_list.fields:
        assert f"--- {field.label} ---" in block
        if field.value:
            assert field.value in block
    assert ANSWER in block
    assert copied["host_path"] == snapshot.docx_host_path
    assert block.rstrip().endswith(snapshot.docx_host_path)


@pytest.mark.parametrize("status", sorted(CLIPBOARD_FALLBACK))
def test_copy_package_answers_the_same_block_after_every_driver_failure(
    rig: Rig, status: DriverStatus
) -> None:
    _ready(rig)
    before = _copy(rig)
    rig.driver.fill_status = status

    pressed = rig.client.post(PREFILL).json()
    after = _copy(rig)

    assert pressed["ok"] is True and pressed["data"]["result"] == "filled"
    prefilled = {"data": pressed["data"]["prefill"]}
    assert prefilled["data"]["status"] == status.value
    expected_banner = FALLBACK_BANNERS[status].model_dump(mode="json")
    if status is DriverStatus.FAILED:  # nothing reported typed: no retry
        expected_banner = {**expected_banner, "retry": False}
    assert prefilled["data"]["banner"] == expected_banner
    # Story 9.5: the press read the unchanged form again; the same read in content reuses v1.
    assert after == {**before, "created": after["created"]}
    assert after["package_version"] == before["package_version"] == 1
    assert prefilled["data"]["package_version"] == 1
    _assert_whole(rig, after)


def test_copy_package_answers_the_same_block_after_a_partial_ok_fill(rig: Rig) -> None:
    _ready(rig)
    before = _copy(rig)
    rig.driver.fill_status = DriverStatus.OK
    rig.driver.decline = frozenset({"input|id|email"})

    prefilled = rig.client.post(PREFILL).json()["data"]["prefill"]
    after = _copy(rig)

    assert prefilled["status"] == "ok" and prefilled["banner"] is None
    assert prefilled["empty_count"] > 0
    assert [item["reference"] for item in prefilled["declined"]] == ["input|id|email"]
    assert after == {**before, "created": after["created"]}
    assert after["package_version"] == prefilled["package_version"] == 1
    _assert_whole(rig, after)


def test_a_failure_before_any_copy_freezes_the_block_copy_package_then_answers(rig: Rig) -> None:
    _ready(rig)
    rig.driver.fill_status = DriverStatus.WINDOW_CLOSED

    prefilled = rig.client.post(PREFILL).json()["data"]["prefill"]
    after = _copy(rig)

    assert prefilled["package_version"] == after["package_version"] == 1
    assert after["block"] == rig.snapshots.rows[-1].block
    _assert_whole(rig, after)
