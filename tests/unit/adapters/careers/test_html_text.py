"""HTML as plain text and the JSON-LD a page carries (story 8.4a)."""

from propulse.adapters.careers.html_text import (
    escaped_html_to_text,
    html_to_text,
    json_ld_blocks,
    page_text,
    tidy,
)


def test_block_elements_become_line_breaks_and_whitespace_collapses() -> None:
    markup = (
        "<h2>Role</h2><p>Build\n   things&nbsp;&amp; ship</p><ul><li>A</li><li>B</li></ul>x<br>y"
    )

    assert html_to_text(markup) == "Role\n\nBuild things & ship\n\nA\nB\n\nx\ny"


def test_hidden_elements_are_dropped() -> None:
    markup = "<style>p{}</style><p>Kept</p><script>alert(1)</script><svg><text>no</text></svg>"

    assert html_to_text(markup) == "Kept"


def test_table_cells_are_spaced() -> None:
    assert html_to_text("<table><tr><td>a</td><td>b</td></tr></table>") == "a b"


def test_self_closing_tags() -> None:
    assert html_to_text("a<br/>b<hr/>c<img/>d<script/>") == "a\nb\n\ncd"


def test_escaped_markup_is_unescaped_once() -> None:
    assert html_to_text("&lt;p&gt;Tom &amp;amp; Jerry&lt;/p&gt;") == "Tom & Jerry"
    assert escaped_html_to_text("&lt;b&gt;x&lt;/b&gt; &amp;lt;tag&amp;gt;") == "x <tag>"


def test_plain_text_with_an_entity_is_not_unescaped_twice() -> None:
    assert html_to_text("<p>a &amp;lt; b</p>") == "a &lt; b"


def test_page_text_prefers_main() -> None:
    markup = "<header>H</header><nav>N</nav><main><p>Job</p></main><footer>F</footer>"

    assert page_text(markup) == "Job"


def test_page_text_without_main_drops_the_chrome() -> None:
    markup = "<html><head><title>T</title></head><body><nav>N</nav><p>Body</p></body></html>"

    assert page_text(markup) == "Body"


def test_unbalanced_end_tags_do_not_underflow() -> None:
    assert page_text("</header></main></script><p>Still here</p>") == "Still here"


def test_json_ld_blocks_are_returned_raw_in_order() -> None:
    markup = (
        '<script type="application/ld+json">{"a": 1}</script>'
        "<script>var x = 1;</script>"
        '<script type="APPLICATION/LD+JSON; charset=utf-8">[2]</script>'
        "<script type>no</script>"
    )

    assert json_ld_blocks(markup) == ('{"a": 1}', "[2]")


def test_tidy_keeps_one_blank_line() -> None:
    assert tidy("  a  \r\n\n\n\n b\t c ") == "a\n\nb c"
