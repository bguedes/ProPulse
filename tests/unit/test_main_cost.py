"""``propulse.main cost``: the month's spend, cap and per-role lines; and the pricing at boot."""

from datetime import UTC, datetime
from pathlib import Path

import pytest

from propulse import main as entry
from propulse.adapters.store import StoreCostLedger, StoreSessions, build_engine, run_migrations
from propulse.config.pricing import load_pricing
from propulse.config.settings import DB_FILE_NAME
from propulse.domain.cost import CostEntry, MonthSpend, RoleSpend, format_eur, month_of
from propulse.observability import render_cost_report, write_cost_report

VALID_KEY = "0123456789abcdef" * 4
CAP = load_pricing().cap_micro_eur


@pytest.fixture
def data_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setenv("PROPULSE_DB_KEY", VALID_KEY)
    monkeypatch.setenv("PROPULSE_DATA_DIR", str(tmp_path))
    return tmp_path


def _ledger(data_dir: Path, *entries: CostEntry) -> None:
    engine = build_engine(data_dir / DB_FILE_NAME, VALID_KEY)
    try:
        run_migrations(engine)
        ledger = StoreCostLedger(StoreSessions(engine))
        for item in entries:
            ledger.record(item)
    finally:
        engine.dispose()


def _entry(
    role: str,
    month: str,
    cost: int,
    tokens: tuple[int, int] = (100, 50),
    provider: str = "anthropic",
) -> CostEntry:
    return CostEntry(
        occurred_at=datetime(2026, 9, 23, tzinfo=UTC),
        month=month,
        role=role,
        provider=provider,
        model="claude-opus-5" if provider == "anthropic" else "qwen3:14b",
        input_tokens=tokens[0],
        output_tokens=tokens[1],
        cost_micro_eur=cost,
    )


def test_the_report_names_total_cap_percentage_and_each_role(
    data_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _ledger(
        data_dir,
        _entry("JUDGE", "2026-09", 2_000_000, (7000, 4000)),
        _entry("JUDGE", "2026-09", 340_000, (1000, 500)),
        _entry("JUDGE", "2026-09", 0, (3000, 900), provider="ollama"),
        _entry("SCORER", "2026-09", 0, (120, 40), provider="ollama"),
        _entry("JUDGE", "2026-08", 9_000_000),
    )

    assert entry.main(argv=["cost", "--month", "2026-09"]) == entry.EXIT_OK

    lines = capsys.readouterr().out.splitlines()
    spent = 2_340_000
    assert lines == [
        f"month 2026-09 spent {format_eur(spent)} cap {format_eur(CAP)} {spent * 100 // CAP}%",
        f"  JUDGE cloud 2 calls 8000 in 4500 out {format_eur(spent)}",
        "  JUDGE local 1 calls 3000 in 900 out €0.00",
        "  SCORER local 1 calls 120 in 40 out €0.00",
    ]


def test_lm_studio_spend_is_labelled_local(
    data_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _ledger(data_dir, _entry("SCORER", "2026-09", 0, (120, 40), provider="lmstudio"))

    assert entry.main(argv=["cost", "--month", "2026-09"]) == entry.EXIT_OK

    lines = capsys.readouterr().out.splitlines()
    assert lines[1] == "  SCORER local 1 calls 120 in 40 out €0.00"


def test_an_empty_month_shows_zero(data_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _ledger(data_dir, _entry("JUDGE", "2026-08", 9_000_000))

    assert entry.main(argv=["cost", "--month", "2026-09"]) == entry.EXIT_OK

    assert capsys.readouterr().out == f"month 2026-09 spent €0.00 cap {format_eur(CAP)} 0%\n"


def test_the_current_utc_month_is_the_default(
    data_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _ledger(data_dir)

    assert entry.main(argv=["cost"]) == entry.EXIT_OK

    assert capsys.readouterr().out.startswith(f"month {month_of(datetime.now(UTC))} ")


def test_the_cost_command_writes_nothing_to_the_store(data_dir: Path) -> None:
    _ledger(data_dir, _entry("JUDGE", "2026-09", 1))
    before = (data_dir / DB_FILE_NAME).read_bytes()

    assert entry.main(argv=["cost", "--month", "2026-09"]) == entry.EXIT_OK

    assert (data_dir / DB_FILE_NAME).read_bytes() == before


@pytest.mark.parametrize("month", ["2026-9", "september", "2026-13"])
def test_a_bad_month_is_a_usage_error_before_any_store(
    data_dir: Path, capsys: pytest.CaptureFixture[str], month: str
) -> None:
    with pytest.raises(SystemExit) as caught:
        entry.main(argv=["cost", "--month", month])

    assert caught.value.code == 2
    assert "YYYY-MM" in capsys.readouterr().err
    assert not (data_dir / DB_FILE_NAME).exists()


def test_a_missing_store_exits_3_without_creating_one(
    data_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert entry.main(argv=["cost"]) == entry.EXIT_STORE_UNUSABLE

    assert capsys.readouterr().err == f"{entry.DATA_DIR_REMEDY}\n"
    assert not (data_dir / DB_FILE_NAME).exists()


def test_a_missing_key_exits_1(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("PROPULSE_DB_KEY", raising=False)
    monkeypatch.setenv("PROPULSE_DATA_DIR", str(tmp_path))

    assert entry.main(argv=["cost"]) == entry.EXIT_NO_KEY


def test_a_rejected_key_exits_2(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _ledger(data_dir)
    monkeypatch.setenv("PROPULSE_DB_KEY", "fedcba9876543210" * 4)

    assert entry.main(argv=["cost"]) == entry.EXIT_KEY_REJECTED
    assert capsys.readouterr().err == f"{entry.KEY_REJECTED_REMEDY}\n"


def test_an_invalid_pricing_file_exits_5(
    data_dir: Path, tmp_path_factory: pytest.TempPathFactory, capsys: pytest.CaptureFixture[str]
) -> None:
    pricing = tmp_path_factory.mktemp("pricing") / "pricing.toml"
    pricing.write_text("monthly_cap_eur = 10\n", encoding="utf-8")

    assert entry.main(argv=["cost"], pricing_path=pricing) == entry.EXIT_MODEL_CONFIG_INVALID
    assert "eur_per_usd" in capsys.readouterr().err


def test_a_failing_stdout_exits_1(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _ledger(data_dir)
    monkeypatch.setattr(entry, "run_cost", lambda spend: entry.EXIT_OUTPUT_FAILED)

    assert entry.main(argv=["cost"]) == entry.EXIT_OUTPUT_FAILED


# --------------------------------------------------------------------------- projection


def test_a_role_name_cannot_break_its_line() -> None:
    spend = MonthSpend(
        month="2026-09",
        spent_micro_eur=0,
        cap_micro_eur=CAP,
        roles=(RoleSpend(role="X\nY", calls=1, input_tokens=0, output_tokens=0, cost_micro_eur=0),),
    )

    [_, line] = render_cost_report(spend)
    assert "\n" not in line
    assert "X\\nY" in line


def test_a_broken_stream_is_reported_not_raised(capsys: pytest.CaptureFixture[str]) -> None:
    class Broken:
        def write(self, text: str) -> int:
            raise OSError("gone")

    spend = MonthSpend(month="2026-09", spent_micro_eur=0, cap_micro_eur=CAP)

    assert write_cost_report(spend, stream=Broken()) is False  # type: ignore[arg-type]
    assert "cost report" in capsys.readouterr().err


# --------------------------------------------------------------------------- boot


def _unpriced_routing(directory: Path) -> Path:
    shipped = (Path(entry.DEFAULT_MODELS_PATH)).read_text(encoding="utf-8")
    path = directory / "models.toml"
    path.write_text(
        shipped.replace('model = "claude-opus-5"', 'model = "claude-unpriced"'), "utf-8"
    )
    return path


def test_an_unpriced_cloud_model_exits_5_naming_it_before_any_store(
    data_dir: Path, tmp_path_factory: pytest.TempPathFactory, capsys: pytest.CaptureFixture[str]
) -> None:
    served: list[object] = []
    routing = _unpriced_routing(tmp_path_factory.mktemp("routing"))

    code = entry.main(served.append, probe=lambda url, paths: True, models_path=routing)

    assert code == entry.EXIT_MODEL_CONFIG_INVALID
    err = capsys.readouterr().err
    assert err.count("\n") == 1
    assert "claude-unpriced" in err
    assert served == []
    assert not (data_dir / DB_FILE_NAME).exists()


def test_boot_wires_the_store_ledger_into_the_gateway(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wired: list[dict[str, object]] = []
    real_build = entry.build_gateway

    def tracking_build(settings: object, config: object, **wiring: object) -> object:
        wired.append(wiring)
        return real_build(settings, config, **wiring)  # type: ignore[arg-type]

    monkeypatch.setattr(entry, "build_gateway", tracking_build)

    assert entry.main(lambda app: None, probe=lambda url, paths: True) == entry.EXIT_OK

    [wiring] = wired
    assert isinstance(wiring["ledger"], StoreCostLedger)
    assert wiring["pricing"] == load_pricing()


def test_cache_hits_are_labelled_and_the_total_is_the_sum_of_the_lines() -> None:
    roles = (
        RoleSpend(role="SCORER", calls=2, input_tokens=0, output_tokens=0, cost_micro_eur=0),
        RoleSpend(
            role="SCORER",
            provider="anthropic",
            calls=1,
            input_tokens=10,
            output_tokens=5,
            cost_micro_eur=10_000,
        ),
    )
    spend = MonthSpend(month="2026-09", spent_micro_eur=10_000, cap_micro_eur=CAP, roles=roles)

    assert render_cost_report(spend)[1:] == [
        "  SCORER cache 2 calls 0 in 0 out €0.00",
        "  SCORER cloud 1 calls 10 in 5 out €0.01",
    ]


def test_the_month_argument_is_ascii_only(
    data_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as caught:
        entry.main(argv=["cost", "--month", "٢٠٢٦-09"])

    assert caught.value.code == 2
