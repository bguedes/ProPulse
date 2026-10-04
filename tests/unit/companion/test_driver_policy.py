"""The production floor: https on a public DNS name, whatever the host policy says."""

import pytest

from companion.driver._policy import REFUSE_ALL, Origin, origin_of, production_floor


@pytest.mark.parametrize(
    ("url", "origin"),
    [
        ("https://Boards.Greenhouse.io/x", Origin("https", "boards.greenhouse.io", None)),
        ("https://jobs.lever.co:8443/a?b=c#d", Origin("https", "jobs.lever.co", 8443)),
        ("https://bücher.example/apply", Origin("https", "xn--bcher-kva.example", None)),
        ("https://careers.example.com./x", Origin("https", "careers.example.com", None)),
    ],
)
def test_urls_parse_into_a_normalised_origin(url: str, origin: Origin) -> None:
    assert origin_of(url) == origin


@pytest.mark.parametrize(
    "url",
    [
        "https://user:pw@jobs.example.com/",  # pragma: allowlist secret
        "https://jobs.example.com:99999/",
        "https://jobs_example.com/",
        "https://jobs example.com/",
        "https://[not-an-ip/",
        "https:///nohost",
        "https://xn--/",
    ],
)
def test_odd_urls_do_not_parse(url: str) -> None:
    assert origin_of(url) is None


@pytest.mark.parametrize(
    "url",
    [
        "https://boards.greenhouse.io/acme",
        "https://jobs.lever.co/acme",
        "https://acme.wd103.myworkdayjobs.com/x",
    ],
)
def test_the_floor_admits_https_on_public_names(url: str) -> None:
    origin = origin_of(url)
    assert origin is not None and production_floor(origin)


@pytest.mark.parametrize(
    "url",
    [
        "http://boards.greenhouse.io/acme",
        "https://localhost/x",
        "https://app.localhost/x",
        "https://host.docker.internal/x",
        "https://gateway.docker.internal/x",
        "https://printer.local/x",
        "https://router.home.arpa/x",
        "https://intranet/x",
        "https://127.0.0.1/x",
        "https://10.1.2.3/x",
        "https://192.168.1.1/x",
        "https://169.254.169.254/latest",
        "https://[::1]/x",
        "https://[fe80::1]/x",
        "https://2130706433/x",
        "https://1.2.3.4.5/x",
    ],
)
def test_the_floor_refuses_plain_http_ip_literals_and_private_names(url: str) -> None:
    origin = origin_of(url)
    assert origin is None or not production_floor(origin)


def test_refuse_all_refuses_even_what_the_floor_admits() -> None:
    origin = origin_of("https://boards.greenhouse.io/acme")
    assert origin is not None and production_floor(origin)
    assert REFUSE_ALL(origin.scheme, origin.host, origin.port) is False
