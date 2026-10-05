"""Story 8.2: ``robots.txt`` per RFC 9309, matched in-house: longest rule, ``*`` and ``$``."""

import pytest

from propulse.adapters.careers.robots import (
    ALLOW_ALL,
    MAX_ROBOTS_BYTES,
    UNAVAILABLE,
    RobotsState,
    normalise,
    parse_robots,
    policy_for,
)

SITE = "https://careers.example.com"


def _allows(robots: str, path: str) -> bool:
    return parse_robots(robots.encode("utf-8")).allows(SITE + path)


# --------------------------------------------------------------------------- what an answer means


def test_a_2xx_body_is_parsed() -> None:
    policy = policy_for(200, b"User-agent: *\nDisallow: /jobs\n")

    assert policy.state is RobotsState.PARSED
    assert policy.available
    assert not policy.allows(f"{SITE}/jobs/42")
    assert policy.allows(f"{SITE}/sitemap.xml")


def test_an_empty_2xx_body_allows_everything() -> None:
    policy = policy_for(204, None)

    assert policy.state is RobotsState.PARSED
    assert policy.allows(f"{SITE}/jobs/42")


@pytest.mark.parametrize("status", [400, 401, 403, 404, 410, 451])
def test_a_4xx_allows_everything(status: int) -> None:
    assert policy_for(status, None) is ALLOW_ALL
    assert ALLOW_ALL.allows(f"{SITE}/jobs/42")
    assert ALLOW_ALL.crawl_delay is None


@pytest.mark.parametrize("status", [None, 300, 302, 429, 500, 503, 599])
def test_a_5xx_a_429_a_3xx_or_no_answer_disallows_everything(status: int | None) -> None:
    policy = policy_for(status, b"User-agent: *\nAllow: /\n")

    assert policy is UNAVAILABLE
    assert not policy.available
    assert not policy.allows(f"{SITE}/")


# --------------------------------------------------------------------------- the longest rule


def test_a_longer_disallow_after_a_shorter_allow_wins() -> None:
    robots = "User-agent: *\nAllow: /\nDisallow: /private\n"

    assert not _allows(robots, "/private/1")
    assert _allows(robots, "/public")


def test_a_longer_allow_carves_out_of_a_disallow() -> None:
    robots = "User-agent: *\nDisallow: /jobs\nAllow: /jobs/public\n"

    assert _allows(robots, "/jobs/public/1")
    assert not _allows(robots, "/jobs/secret")


def test_allow_wins_a_tie() -> None:
    assert _allows("User-agent: *\nDisallow: /page\nAllow: /page\n", "/page")
    assert _allows("User-agent: *\nAllow: /page\nDisallow: /page\n", "/page")


def test_no_matching_rule_allows_and_an_empty_disallow_is_no_rule() -> None:
    assert _allows("User-agent: *\nDisallow: /a\n", "/b")
    assert _allows("User-agent: *\nDisallow:\n", "/anything")


def test_robots_txt_itself_is_always_allowed() -> None:
    assert _allows("User-agent: *\nDisallow: /\n", "/robots.txt")


# --------------------------------------------------------------------------- * and $


def test_a_star_matches_any_sequence() -> None:
    robots = "User-agent: *\nDisallow: /*?q=\n"

    assert not _allows(robots, "/search?q=data")
    assert not _allows(robots, "/a/b/c?q=2")
    assert _allows(robots, "/search?page=2")


def test_a_dollar_anchors_the_end() -> None:
    robots = "User-agent: *\nDisallow: /*.pdf$\n"

    assert not _allows(robots, "/files/cv.pdf")
    assert _allows(robots, "/files/cv.pdf?download=1")
    assert _allows(robots, "/files/cv.pdfx")


def test_without_a_dollar_a_pattern_is_a_prefix() -> None:
    assert not _allows("User-agent: *\nDisallow: /fish\n", "/fish.html")


def test_the_query_is_part_of_the_path_matched() -> None:
    assert not _allows("User-agent: *\nDisallow: /jobs?sort\n", "/jobs?sort=new")


# --------------------------------------------------------------------------- groups


def test_the_propulse_group_is_chosen_over_the_star_group() -> None:
    robots = "User-agent: *\nDisallow: /\n\nUser-agent: ProPulse\nAllow: /\nDisallow: /admin\n"

    assert _allows(robots, "/jobs")
    assert not _allows(robots, "/admin")


def test_the_star_group_applies_when_no_group_names_propulse() -> None:
    robots = "User-agent: googlebot\nDisallow: /\n\nUser-agent: *\nDisallow: /jobs\n"

    assert _allows(robots, "/sitemap.xml")
    assert not _allows(robots, "/jobs")


def test_the_product_token_is_matched_case_insensitively_without_its_version() -> None:
    assert not _allows("User-agent: PROPULSE/2.0\nDisallow: /\n", "/jobs")


def test_another_bots_group_does_not_apply() -> None:
    assert _allows("User-agent: propulsebot\nDisallow: /\n", "/jobs")


def test_consecutive_user_agent_lines_share_one_group() -> None:
    robots = "User-agent: googlebot\nUser-agent: propulse\nDisallow: /jobs\n"

    assert not _allows(robots, "/jobs")


def test_groups_for_one_token_are_merged() -> None:
    robots = "User-agent: propulse\nDisallow: /a\n\nUser-agent: propulse\nDisallow: /b\n"

    assert not _allows(robots, "/a")
    assert not _allows(robots, "/b")


def test_a_user_agent_after_rules_starts_a_new_group() -> None:
    robots = "User-agent: *\nDisallow: /a\nUser-agent: propulse\nDisallow: /b\n"

    assert _allows(robots, "/a")
    assert not _allows(robots, "/b")


def test_rules_before_any_group_comments_and_unknown_lines_are_ignored() -> None:
    robots = (
        "Disallow: /early\n"
        "Sitemap: https://careers.example.com/sitemap.xml\n"
        "User-agent: * # everyone\n"
        "Disallow: /jobs # not the postings\n"
        "a line without a colon\n"
    )

    assert _allows(robots, "/early")
    assert not _allows(robots, "/jobs")


# --------------------------------------------------------------------------- percent-encoding


def test_an_encoded_unreserved_character_matches_its_plain_form() -> None:
    assert not _allows("User-agent: *\nDisallow: /%7Ejoe\n", "/~joe/page")
    assert not _allows("User-agent: *\nDisallow: /~joe\n", "/%7ejoe/page")


def test_an_encoded_reserved_character_stays_encoded() -> None:
    robots = "User-agent: *\nDisallow: /a%2Fb\n"

    assert not _allows(robots, "/a%2fb")
    assert _allows(robots, "/a/b")


def test_non_ascii_is_compared_utf8_encoded() -> None:
    assert not _allows("User-agent: *\nDisallow: /emploi/ingénieur\n", "/emploi/ing%C3%A9nieur")
    assert normalise("/é") == "/%C3%A9"


# --------------------------------------------------------------------------- Crawl-delay


def test_a_fractional_crawl_delay_is_read() -> None:
    policy = parse_robots(b"User-agent: *\nCrawl-delay: 2.5\n")

    assert policy.crawl_delay == 2.5
    assert policy.available


def test_an_unreadable_or_negative_crawl_delay_is_ignored() -> None:
    assert parse_robots(b"User-agent: *\nCrawl-delay: soon\n").crawl_delay is None
    assert parse_robots(b"User-agent: *\nCrawl-delay: -3\n").crawl_delay is None


def test_the_crawl_delay_is_the_chosen_groups() -> None:
    robots = b"User-agent: *\nCrawl-delay: 30\n\nUser-agent: propulse\nCrawl-delay: 4\n"

    assert parse_robots(robots).crawl_delay == 4.0


def test_a_crawl_delay_of_60_seconds_is_honoured() -> None:
    assert parse_robots(b"User-agent: *\nCrawl-delay: 60\n").available


@pytest.mark.parametrize("delay", ["61", "86400", "inf"])
def test_a_crawl_delay_above_60_seconds_closes_the_host(delay: str) -> None:
    policy = parse_robots(f"User-agent: *\nCrawl-delay: {delay}\n".encode())

    assert policy.state is RobotsState.CRAWL_DELAY_TOO_LONG
    assert not policy.available
    assert not policy.allows(f"{SITE}/jobs")


# --------------------------------------------------------------------------- robustness


def test_undecodable_bytes_are_replaced_not_fatal() -> None:
    policy = parse_robots(b"User-agent: *\nDisallow: /jobs\n\xff\xfe\n")

    assert not policy.allows(f"{SITE}/jobs/42")


def test_only_the_first_500_kib_are_read() -> None:
    padding = b"#" * MAX_ROBOTS_BYTES + b"\n"
    policy = parse_robots(b"User-agent: *\n" + padding + b"Disallow: /\n")

    assert policy.allows(f"{SITE}/jobs")


# ------------------------------------------------------------------- sitemap lines (story 8.6b)


def test_sitemap_lines_are_kept_in_order_whatever_the_group() -> None:
    policy = parse_robots(
        b"Sitemap: https://careers.example.com/sitemap.xml\n"
        b"User-agent: *\nDisallow: /private\n"
        b"sitemap:   https://careers.example.com/jobs.xml  # the jobs\n"
        b"SITEMAP: https://careers.example.com/sitemap.xml\n"
        b"User-agent: other\nDisallow: /\nSitemap: https://cdn.example.net/s.xml\n"
    )

    assert policy.sitemaps == (
        "https://careers.example.com/sitemap.xml",
        "https://careers.example.com/jobs.xml",
        "https://cdn.example.net/s.xml",
    )
    assert not policy.allows(f"{SITE}/private/x")  # the rules are unchanged


def test_a_robots_without_sitemap_lists_none() -> None:
    assert parse_robots(b"User-agent: *\nAllow: /\n").sitemaps == ()
    assert ALLOW_ALL.sitemaps == ()
