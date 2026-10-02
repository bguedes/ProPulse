"""``employers.toml``: the example loads, an absent file is empty, every bad entry is named."""

import shutil
from pathlib import Path

import pytest

from propulse.config.employers import (
    DEFAULT_EMPLOYERS_PATH,
    EmployersConfigError,
    load_employers,
)
from propulse.config.models import ModelConfigError
from propulse.domain.employers import ATS_API_HOSTS, EMPTY_REGISTRY, AtsKind, EmployerRegistry

REPO_ROOT = Path(__file__).resolve().parents[3]
EXAMPLE = REPO_ROOT / "config" / "employers.example.toml"
EXAMPLE_HOSTS = frozenset(
    {
        "careers.capgemini.com",
        "accenture.wd103.myworkdayjobs.com",
        "careers.bcg.com",
        "careers.thalesgroup.com",
    }
)
PHENOM = 'name = "Thales"\naliases = ["Thales"]\nkind = "phenom"\n'
THALES_SITEMAP = 'sitemaps = ["https://careers.thalesgroup.com/global/en/sitemap_index.xml"]\n'


def _write(tmp_path: Path, text: str) -> Path:
    folder = tmp_path / "config"
    folder.mkdir(exist_ok=True)
    path = folder / "employers.toml"
    path.write_text(text, encoding="utf-8")
    return path


def _entry(body: str) -> str:
    return f"[[employer]]\n{body}"


def _load(tmp_path: Path, text: str) -> EmployerRegistry:
    return load_employers(_write(tmp_path, text))


def _fails(tmp_path: Path, text: str, *names: str) -> str:
    with pytest.raises(EmployersConfigError) as caught:
        _load(tmp_path, text)
    message = str(caught.value)
    assert isinstance(caught.value, ModelConfigError)  # boot exits 5 on it
    assert "\n" not in message
    assert message.startswith("config/employers.toml: ")
    assert str(tmp_path) not in message  # never a host path
    for name in names:
        assert name in message
    return message


def test_the_default_path_is_config_employers_toml_at_the_project_root() -> None:
    assert DEFAULT_EMPLOYERS_PATH == REPO_ROOT / "config" / "employers.toml"


def test_the_shipped_example_loads_the_five_measured_employers(tmp_path: Path) -> None:
    path = tmp_path / "config" / "employers.toml"
    path.parent.mkdir()
    shutil.copyfile(EXAMPLE, path)

    registry = load_employers(path)

    assert [e.name for e in registry.employers] == [
        "Capgemini",
        "Accenture",
        "Avanade",
        "BCG",
        "Thales",
    ]
    assert registry.permitted_hosts == EXAMPLE_HOSTS | ATS_API_HOSTS
    accenture = registry.employers[1]
    assert accenture.kind is AtsKind.WORKDAY
    assert accenture.tenant == "accenture"
    assert accenture.aliases == ("Accenture", "Accenture France")  # the digests' spelling
    assert accenture.sites == ("AccentureCareers", "AccentureLeadershipCareers")
    assert registry.employers[4].sitemaps == (
        "https://careers.thalesgroup.com/fr/fr/sitemap_index.xml",
        "https://careers.thalesgroup.com/global/en/sitemap_index.xml",
    )


def test_an_absent_file_is_an_empty_registry(tmp_path: Path) -> None:
    assert load_employers(tmp_path / "config" / "employers.toml") is EMPTY_REGISTRY


def test_an_empty_file_is_an_empty_registry(tmp_path: Path) -> None:
    assert _load(tmp_path, "").employers == ()


@pytest.mark.parametrize("kind", ["greenhouse", "lever", "ashby"])
def test_a_board_entry_adds_no_registry_host(tmp_path: Path, kind: str) -> None:
    registry = _load(
        tmp_path, _entry(f'name = "Acme"\naliases = ["Acme"]\nkind = "{kind}"\nboard = "acme"\n')
    )

    assert registry.employers[0].board == "acme"
    assert registry.permitted_hosts == ATS_API_HOSTS


@pytest.mark.parametrize("kind", ["phenom", "successfactors", "generic"])
def test_a_sitemap_kind_needs_sitemaps(tmp_path: Path, kind: str) -> None:
    text = _entry(f'name = "Thales"\naliases = ["Thales"]\nkind = "{kind}"\n')

    _fails(tmp_path, text, "entry 'Thales'", kind, "'sitemaps'", "add it")


@pytest.mark.parametrize("missing", ["host", "tenant", "sites"])
def test_a_workday_entry_needs_its_host_tenant_and_sites(tmp_path: Path, missing: str) -> None:
    keys = {
        "host": '"accenture.wd103.myworkdayjobs.com"',
        "tenant": '"accenture"',
        "sites": '["AccentureCareers"]',
    }
    body = "".join(f"{key} = {value}\n" for key, value in keys.items() if key != missing)
    text = _entry(f'name = "Accenture"\naliases = ["Accenture"]\nkind = "workday"\n{body}')

    _fails(tmp_path, text, "entry 'Accenture'", "workday", f"{missing!r}")


def test_an_identifier_of_another_kind_is_refused(tmp_path: Path) -> None:
    text = _entry(PHENOM + THALES_SITEMAP + 'board = "thales"\n')

    _fails(tmp_path, text, "entry 'Thales'", "'board'", "does not apply", "phenom", "remove it")


@pytest.mark.parametrize(
    ("host", "board"),
    [("www.linkedin.com", "linkedin.com"), ("fr.indeed.com", "indeed.com")],
)
def test_a_sitemap_on_a_job_board_is_refused(tmp_path: Path, host: str, board: str) -> None:
    text = _entry(
        f'name = "X"\naliases = ["X"]\nkind = "generic"\n'
        f'sitemaps = ["https://{host}/sitemap.xml"]\n'
    )

    message = _fails(tmp_path, text)

    assert message == (
        f"config/employers.toml: entry 'X' points at {board}, a job board ProPulse never "
        "reads: remove it"
    )


def _workday(host: str) -> str:
    return _entry(
        f'name = "X"\naliases = ["X"]\nkind = "workday"\nhost = "{host}"\n'
        'tenant = "x"\nsites = ["X"]\n'
    )


@pytest.mark.parametrize("host", ["jobs.linkedin.com", "careers.example.com"])
def test_a_workday_host_off_myworkdayjobs_is_refused(tmp_path: Path, host: str) -> None:
    _fails(tmp_path, _workday(host), "entry 'X'", "'host'", "must be on myworkdayjobs.com")


@pytest.mark.parametrize("host", ["127.0.0.1", "169.254.169.254", "10.0.0.1"])
def test_a_workday_host_written_as_an_ip_is_refused(tmp_path: Path, host: str) -> None:
    _fails(tmp_path, _workday(host), "entry 'X'", "'host'", "not an IP address")


@pytest.mark.parametrize(
    "url", ["https://127.0.0.1/sitemap.xml", "https://169.254.169.254/latest/meta-data"]
)
def test_a_sitemap_on_an_ip_address_is_refused(tmp_path: Path, url: str) -> None:
    text = _entry(PHENOM + f'sitemaps = ["{url}"]\n')

    _fails(tmp_path, text, "entry 'Thales'", "a host name, not an IP address", "fix it")


def test_a_long_sitemap_url_is_accepted(tmp_path: Path) -> None:
    url = "https://careers.thalesgroup.com/" + "a" * 1000 + ".xml"

    registry = _load(tmp_path, _entry(PHENOM + f'sitemaps = ["{url}"]\n'))

    assert registry.employers[0].sitemaps == (url,)


def test_an_alias_repeated_inside_one_entry_has_its_own_message(tmp_path: Path) -> None:
    text = _entry('name = "BCG"\naliases = ["BCG", "bcg"]\nkind = "lever"\nboard = "b"\n')

    message = _fails(tmp_path, text)

    assert message == "config/employers.toml: entry 'BCG' lists the alias 'bcg' twice: keep one"


def test_a_folder_that_cannot_be_listed_is_refused_not_raised(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "config" / "employers.toml"

    def denied(self: Path, *args: object, **kwargs: object) -> bool:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(Path, "exists", denied)

    with pytest.raises(EmployersConfigError) as caught:
        load_employers(path)
    assert str(caught.value) == (
        "config/employers.toml: could not be read (PermissionError): restore the file"
    )


@pytest.mark.parametrize(
    ("url", "problem"),
    [
        ("http://careers.thalesgroup.com/sitemap.xml", "https://"),
        ("careers.thalesgroup.com/sitemap.xml", "https://"),
        ("https://user:pw@careers.thalesgroup.com/sitemap.xml", "credentials"),
        ("https:///sitemap.xml", "host"),
        ("https://careers.thalesgroup.com/sitemap.xml#top", "fragment"),
        ("https://careers.thalesgroup.com:99999/sitemap.xml", "not a URL"),
    ],
)
def test_a_sitemap_that_is_not_a_plain_https_url_is_refused(
    tmp_path: Path, url: str, problem: str
) -> None:
    text = _entry(PHENOM + f'sitemaps = ["{url}"]\n')

    _fails(tmp_path, text, "entry 'Thales'", "sitemap", problem, "fix it")


def test_a_workday_host_with_a_scheme_is_refused(tmp_path: Path) -> None:
    text = _entry(
        'name = "A"\naliases = ["A"]\nkind = "workday"\n'
        'host = "https://accenture.wd103.myworkdayjobs.com"\ntenant = "a"\nsites = ["A"]\n'
    )

    _fails(tmp_path, text, "entry 'A'", "'host'", "no scheme")


def test_an_unknown_kind_is_refused(tmp_path: Path) -> None:
    text = _entry('name = "Thales"\naliases = ["Thales"]\nkind = "taleo"\n')

    _fails(tmp_path, text, "entry 'Thales'", "'kind'", "is not valid")


def test_an_unknown_key_is_refused(tmp_path: Path) -> None:
    text = _entry(PHENOM + THALES_SITEMAP + 'hosts = ["careers.thalesgroup.com"]\n')

    _fails(tmp_path, text, "entry 'Thales'", "unknown key 'hosts'", "remove it")


def test_an_unknown_top_level_key_is_refused(tmp_path: Path) -> None:
    _fails(tmp_path, "[[employers]]\nname = 'X'\n", "unknown top-level key 'employers'")


def test_employer_must_be_an_array_of_tables(tmp_path: Path) -> None:
    _fails(tmp_path, "[employer]\nname = 'X'\n", "[[employer]]", "array of tables")


def test_an_entry_without_a_name_is_named_by_its_position(tmp_path: Path) -> None:
    text = _entry(PHENOM + THALES_SITEMAP) + _entry('aliases = ["Acme"]\nkind = "lever"\n')

    _fails(tmp_path, text, "entry #2", "'name'", "is required")


@pytest.mark.parametrize("aliases", ["[]", '[""]', '["  "]', '"Thales"'])
def test_aliases_must_be_a_non_empty_list_of_names(tmp_path: Path, aliases: str) -> None:
    text = _entry(f'name = "Thales"\naliases = {aliases}\nkind = "phenom"\n' + THALES_SITEMAP)

    _fails(tmp_path, text, "entry 'Thales'", "'aliases'", "is not valid")


def test_an_alias_shared_by_two_entries_is_refused_case_insensitively(tmp_path: Path) -> None:
    text = _entry(PHENOM + THALES_SITEMAP) + _entry(
        'name = "Other"\naliases = ["Acme", "  THALES "]\nkind = "lever"\nboard = "o"\n'
    )

    message = _fails(tmp_path, text, "entry 'Other'", "'  THALES '", "entry 'Thales'")

    assert message.endswith("keep it in one entry")


def test_a_name_declared_twice_is_refused(tmp_path: Path) -> None:
    text = _entry(PHENOM + THALES_SITEMAP) + _entry(
        'name = "thales"\naliases = ["Thales DIS"]\nkind = "lever"\nboard = "t"\n'
    )

    _fails(tmp_path, text, "entry 'thales'", "declared twice")


def test_an_entry_that_is_not_a_table_is_refused(tmp_path: Path) -> None:
    _fails(tmp_path, "employer = [1]\n", "entry #1", "table of keys")


def test_bad_toml_is_refused(tmp_path: Path) -> None:
    _fails(tmp_path, "[[employer]\n", "is not valid TOML", "fix its syntax")


def test_a_file_that_is_not_utf8_is_refused(tmp_path: Path) -> None:
    path = _write(tmp_path, "")
    path.write_bytes(b'[[employer]]\nname = "\xff"\n')

    with pytest.raises(EmployersConfigError, match="config/employers.toml: is not"):
        load_employers(path)


def test_an_unreadable_path_is_refused(tmp_path: Path) -> None:
    folder = tmp_path / "config" / "employers.toml"
    folder.mkdir(parents=True)

    with pytest.raises(EmployersConfigError, match="could not be read"):
        load_employers(folder)
