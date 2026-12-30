"""Tests for HTML -> Markdown conversion, ad/boilerplate stripping, and article isolation."""

import time

import pytest

from netlens_mcp import convert

PAGE = """
<html><head><title>  Understanding HTTP Caching  </title></head>
<body>
  <header class="site-header"><nav class="primary-nav"><a href="/">Home</a></nav></header>
  <div class="cookie-consent">We use cookies! <button>Accept</button></div>
  <aside class="sidebar"><div class="ad-slot">LIMITED TIME OFFER</div></aside>
  <div class="adsbygoogle">Sponsored: cheap hosting</div>
  <div data-ad-slot="123">tracker</div>
  <div aria-hidden="true">offscreen aria junk</div>
  <p style="display:none">hidden tracking pixel</p>
  <main>
    <h1>Cache-Control Basics</h1>
    <p>The <strong>simplest</strong> directive is <em>max-age</em>. See <a href="/docs/cache-control">details</a>.</p>
    <ul><li>Reduces latency</li><li>Lowers bandwidth</li></ul>
    <div class="social-share">Share this!</div>
    <div class="related-articles"><a href="/x">Read more junk</a></div>
    <pre><code>Cache-Control: max-age=3600</code></pre>
  </main>
  <footer class="site-footer">Copyright 2026</footer>
  <div class="newsletter-signup">Subscribe!</div>
</body></html>
"""


def test_title_and_source_header():
    out = convert.page_to_markdown(PAGE, "https://example.com/article")["markdown"]
    assert out.startswith("# Understanding HTTP Caching")
    assert "_Source: https://example.com/article_" in out


def test_article_mode_keeps_real_content():
    out = convert.page_to_markdown(PAGE, "https://example.com", mode="article")["markdown"]
    for kept in ("Cache-Control Basics", "**simplest**", "*max-age*",
                 "Reduces latency", "Cache-Control: max-age=3600"):
        assert kept in out


def test_article_mode_strips_out_of_region_boilerplate():
    """Everything outside the selected content region is excluded by selection."""
    out = convert.page_to_markdown(PAGE, "https://example.com", mode="article")["markdown"].lower()
    for junk in (
        "cookie", "limited time offer", "tracker", "aria junk", "hidden tracking",
        "copyright", "subscribe", "home",
    ):
        assert junk not in out, f"boilerplate leaked: {junk}"


def test_ad_network_markers_dropped_anywhere():
    """Vendor ad identifiers are unambiguous, so they're removed by name."""
    html = """<html><body><main>
      <p>Real article text that should survive intact.</p>
      <div class="adsbygoogle">Sponsored: cheap hosting</div>
      <div data-ad-slot="123">tracker pixel</div>
    </main></body></html>"""
    out = convert.page_to_markdown(html, mode="article")["markdown"]
    assert "Real article text" in out
    assert "cheap hosting" not in out and "tracker pixel" not in out


def test_in_region_widgets_are_kept_by_design():
    """Documented trade-off: a share/related widget inside the content region
    survives. Removing it would require matching class names like "social" or
    "related", and any such list discards real content whenever a wrapper happens
    to use one of those words. Completeness wins over tidiness."""
    out = convert.page_to_markdown(PAGE, "https://example.com", mode="article")["markdown"].lower()
    assert "share this" in out          # inside <main>, so kept
    assert "cache-control basics" in out  # and the real content is intact


def test_relative_links_resolved_to_absolute():
    out = convert.page_to_markdown(PAGE, "https://example.com/article", mode="article")["markdown"]
    assert "(https://example.com/docs/cache-control)" in out


def test_full_mode_keeps_body_but_still_strips_ads():
    # main region must be substantive (>200 HTML chars) for isolation to engage,
    # which is the realistic case; a near-empty <main> intentionally falls back.
    main_body = "Main content sentence. " * 15
    outside = "Sidebar filler outside main. " * 8
    html = f"""<html><body>
      <div class="adsbygoogle">AD JUNK</div>
      <div id="secondary"><p>{outside}</p></div>
      <main><p>{main_body}</p></main>
    </body></html>"""
    full = convert.page_to_markdown(html, mode="full")["markdown"]
    article = convert.page_to_markdown(html, mode="article")["markdown"]
    assert "Sidebar filler outside main." in full        # full keeps out-of-main content
    assert "Sidebar filler outside main." not in article  # article isolates <main>
    assert "Main content sentence." in full and "Main content sentence." in article
    assert "AD JUNK" not in full and "AD JUNK" not in article  # adsbygoogle: vendor marker


def test_extraction_never_returns_empty():
    """The core guarantee: selection always has a winner, so a page with text can
    never come back empty — even when every wrapper around the content is named
    like boilerplate."""
    html = """<html><body>
      <div class="sidebar-collapsed">
        <div class="menu-wrapper social share related popular trending">
          <p>This is the actual article body and it must survive.</p>
        </div>
      </div>
    </body></html>"""
    for mode in ("article", "full"):
        out = convert.page_to_markdown(html, mode=mode)["markdown"]
        assert "actual article body and it must survive" in out, f"lost content in {mode} mode"


def test_recall_stats_reported():
    html = "<html><body><main><p>" + ("word " * 60) + "</p></main></body></html>"
    res = convert.page_to_markdown(html, mode="article")
    assert res["page_text_chars"] > 0
    assert res["text_chars"] / res["page_text_chars"] >= convert._MIN_RECALL


def test_article_isolation_prefers_semantic_article():
    story = "Real story body here. " * 15  # >200 chars so isolation engages
    html = f"""<html><body>
      <div><p>Plain sidebar paragraph that isolation should exclude.</p></div>
      <article><h2>Story</h2><p>{story}</p></article>
    </body></html>"""
    out = convert.page_to_markdown(html, mode="article")["markdown"]
    assert "Real story body here." in out
    assert "Plain sidebar paragraph" not in out  # isolated to <article>


def test_table_colspan_rowspan_alignment():
    html = """<table>
      <tr><th>Directive</th><th>Effect</th></tr>
      <tr><td>max-age</td><td>3600</td></tr>
      <tr><td colspan="2">spans two</td></tr>
    </table>"""
    md = convert.html_to_markdown(html)
    assert "| Directive | Effect |" in md
    assert "| --- | --- |" in md
    assert "| max-age | 3600 |" in md
    assert "| spans two |  |" in md  # colspan blanks the trailing cell


def test_form_wrapped_content_preserved():
    # forms must NOT be skipped — some sites wrap real content (e.g. comment
    # bodies) inside a form, and skipping it silently drops the content.
    html = "<html><body><form><div class='comment'><p>actual comment text</p></div></form></body></html>"
    out = convert.page_to_markdown(html, mode="full")["markdown"]
    assert "actual comment text" in out


HIDDEN_MECHANISMS = [
    ("inline display:none",   '<div style="display: none">LEAK</div>'),
    ("inline visibility",     '<div style="visibility:hidden">LEAK</div>'),
    ("hidden attribute",      '<div hidden>LEAK</div>'),
    ("aria-hidden",           '<div aria-hidden="true">LEAK</div>'),
    ("opacity zero",          '<div style="opacity: 0">LEAK</div>'),
    ("clip rect",             '<div style="clip: rect(0, 0, 0, 0); position:absolute">LEAK</div>'),
    ("clip-path inset",       '<div style="clip-path: inset(50%)">LEAK</div>'),
    ("zero size + overflow",  '<div style="width:1px;height:1px;overflow:hidden">LEAK</div>'),
    ("offscreen left",        '<div style="position:absolute;left:-9999px">LEAK</div>'),
    ("text-indent offscreen", '<div style="text-indent:-9999px">LEAK</div>'),
    ("font-size zero",        '<div style="font-size:0">LEAK</div>'),
    ("content-visibility",    '<div style="content-visibility:hidden">LEAK</div>'),
]


def test_no_hidden_content_leaks():
    """Blocking test: every inline hiding mechanism must be filtered out.

    Stylesheet-driven hiding is deliberately out of scope (it needs a cascade),
    but anything an element declares about itself must be honoured.
    """
    body = "".join(html for _, html in HIDDEN_MECHANISMS)
    page = f"<html><body><main><p>{'Real content. ' * 20}</p>{body}</main></body></html>"
    for mode in ("article", "full"):
        out = convert.page_to_markdown(page, mode=mode)["markdown"]
        assert "Real content." in out, f"lost real content in {mode} mode"
        assert "LEAK" not in out, f"hidden content leaked in {mode} mode: {out[:200]}"


def test_each_hidden_mechanism_individually():
    for name, snippet in HIDDEN_MECHANISMS:
        page = f"<html><body><main><p>{'Kept. ' * 40}</p>{snippet}</main></body></html>"
        out = convert.page_to_markdown(page, mode="article")["markdown"]
        assert "LEAK" not in out, f"leaked via: {name}"


def test_hidden_until_found_is_kept():
    """hidden="until-found" is findable content, not hidden chrome."""
    page = f'<html><body><main><p>{"Body. " * 40}</p>' \
           '<div hidden="until-found">findable text</div></main></body></html>'
    out = convert.page_to_markdown(page, mode="article")["markdown"]
    assert "findable text" in out


def test_visible_geometry_is_not_mistaken_for_hidden():
    """Guard against over-filtering: normal inline styles must survive."""
    page = f"""<html><body><main>
      <p>{'Body. ' * 40}</p>
      <div style="opacity: 0.95">visible a</div>
      <div style="width:100px;height:50px;overflow:hidden">visible b</div>
      <div style="position:absolute;left:20px">visible c</div>
      <div style="font-size:14px">visible d</div>
    </main></body></html>"""
    out = convert.page_to_markdown(page, mode="article")["markdown"]
    for expected in ("visible a", "visible b", "visible c", "visible d"):
        assert expected in out, f"over-filtered: {expected}"


def test_links_none_drops_urls_keeps_text():
    page = f"""<html><body><main><p>{'Body. ' * 40}
      <a href="https://other.example/x">anchor text</a></p></main></body></html>"""
    inline = convert.page_to_markdown(page, "https://example.com/a", mode="article")["markdown"]
    none = convert.page_to_markdown(page, "https://example.com/a", mode="article", links="none")["markdown"]
    assert "[anchor text](https://other.example/x)" in inline
    assert "anchor text" in none
    assert "https://other.example/x" not in none
    assert len(none) < len(inline)


def test_self_page_anchors_emit_plain_text():
    """A link back into the page being read is navigation, never useful content."""
    page = f"""<html><body><main><p>{'Body. ' * 40}</p>
      <a href="https://example.com/article#section-2">Jump to section 2</a>
      <a href="https://elsewhere.example/page">External link</a>
    </main></body></html>"""
    out = convert.page_to_markdown(page, "https://example.com/article", mode="article")["markdown"]
    assert "Jump to section 2" in out
    assert "example.com/article#section-2" not in out          # self-link stripped
    assert "[External link](https://elsewhere.example/page)" in out  # external kept


def test_client_rendered_shell_is_reported():
    shell = "<html><body>" + ('<div class="w"></div>' * 3000) + '<div id="root"></div></body></html>'
    res = convert.page_to_markdown(shell, "https://example.com", mode="article")
    assert res["warning"], "an empty shell must not be returned as a silent success"
    assert "client-side" in res["warning"]


def test_normal_page_has_no_warning():
    page = f"<html><body><main><p>{'Real prose here. ' * 200}</p></main></body></html>"
    assert convert.page_to_markdown(page, "https://example.com", mode="article")["warning"] is None


def test_tables_are_valid_gfm():
    """Every emitted table must carry a separator row, or it is not a table."""
    html = """<table><tr><th>A</th><th>B</th></tr>
              <tr><td>1</td><td rowspan="2">2</td></tr>
              <tr><td>3</td></tr></table>"""
    md = convert.html_to_markdown(html)
    lines = [ln for ln in md.splitlines() if ln.startswith("|")]
    assert len(lines) >= 3
    assert set(lines[1].replace(" ", "").strip("|").split("|")) == {"---"}
    widths = {ln.count("|") for ln in lines}
    assert len(widths) == 1, f"ragged table columns: {lines}"


def test_relative_links_resolved_per_rfc3986():
    """Bare relative references resolve against the page's directory, not the host
    root — getting this wrong emits links the reader cannot follow."""
    page = f"""<html><body><main><p>{'Body. ' * 40}</p>
      <a href="newest">bare relative</a>
      <a href="item?id=42">query relative</a>
      <a href="../up">parent relative</a>
      <a href="/absolute">root relative</a>
      <a href="//cdn.example.com/x">protocol relative</a>
      <a href="https://other.example/full">absolute</a>
    </main></body></html>"""
    out = convert.page_to_markdown(page, "https://news.example.com/dir/page", mode="article")["markdown"]
    assert "(https://news.example.com/dir/newest)" in out
    assert "(https://news.example.com/dir/item?id=42)" in out
    assert "(https://news.example.com/up)" in out
    assert "(https://news.example.com/absolute)" in out
    assert "(https://cdn.example.com/x)" in out
    assert "(https://other.example/full)" in out


def test_non_navigable_schemes_render_as_text():
    """javascript:/data:/blob: hrefs are click handlers or payloads, not destinations."""
    page = f"""<html><body><main><p>{'Body. ' * 40}</p>
      <a href="javascript:void(0)">toggle</a>
      <a href="data:text/plain;base64,QUJD">payload</a>
      <a href="mailto:a@b.com">email me</a>
      <a href="https://ok.example/p">real link</a>
    </main></body></html>"""
    out = convert.page_to_markdown(page, "https://example.com/p", mode="article")["markdown"]
    assert "toggle" in out and "javascript:" not in out
    assert "payload" in out and "base64" not in out
    assert "[email me](mailto:a@b.com)" in out          # mailto is a real destination
    assert "[real link](https://ok.example/p)" in out


def test_warning_does_not_assert_a_cause():
    """A near-empty page has several possible causes; naming one would be a guess."""
    shell = "<html><body>" + ('<div class="w"></div>' * 3000) + "</body></html>"
    w = convert.page_to_markdown(shell, "https://example.com", mode="article")["warning"]
    assert w and "probably not in the response" in w
    for cause in ("bot-verification", "JavaScript", "login wall"):
        assert cause in w, f"should present {cause} as one possibility among several"


SECTIONED = """# Title

Intro prose.

## Install

Install steps.

### Windows

Windows detail.

## Usage

Usage prose.
"""


def test_outline_lists_headings_with_sizes():
    out = convert.outline(SECTIONED)
    assert "Install" in out and "Usage" in out and "chars" in out
    # nesting is shown by indentation
    assert any(ln.startswith("    - Windows") or ln.startswith("  - Windows") for ln in out.splitlines())


def test_select_section_includes_nested_subsections():
    body = convert.select_section(SECTIONED, "Install")
    assert "Install steps." in body
    assert "Windows detail." in body     # nested under it
    assert "Usage prose." not in body    # sibling section excluded


def test_select_section_matches_case_insensitive_substring():
    assert convert.select_section(SECTIONED, "usage") is not None
    assert convert.select_section(SECTIONED, "INSTALL") is not None
    assert convert.select_section(SECTIONED, "nothing here") is None


def test_split_sections_keeps_text_before_first_heading():
    md = "Leading text.\n\n# First\n\nBody."
    parts = convert.split_sections(md)
    assert parts[0]["level"] == 0 and "Leading text." in parts[0]["body"]


def test_layout_tables_render_inline_not_as_grids():
    """A table containing a table is page scaffolding; nesting grids is unreadable."""
    html = ("<table><tr><td><table><tr><td>Inner A</td><td>Inner B</td></tr>"
            "<tr><td>row2a</td><td>row2b</td></tr></table></td></tr></table>")
    md = convert.html_to_markdown(html)
    assert "\\|" not in md, "escaped pipes mean a table was nested inside a cell"
    assert "Inner A" in md and "row2b" in md
    assert "| Inner A | Inner B |" in md   # the real 2x2 table still renders


def test_item_list_in_a_table_is_not_rendered_as_a_grid():
    """No header cells plus many blank cells means a list laid out in a table.

    Measured on real pages: data tables carried header cells and no empty cells;
    item lists had neither headers nor full rows.
    """
    html = """<table>
      <tr><td>1.</td><td></td><td>First story title</td></tr>
      <tr><td></td><td></td><td>120 points by alice</td></tr>
      <tr><td>2.</td><td></td><td>Second story title</td></tr>
      <tr><td></td><td></td><td>98 points by bob</td></tr>
    </table>"""
    md = convert.html_to_markdown(html)
    assert "| --- |" not in md, "an item list should not render as a grid"
    assert "First story title" in md and "98 points by bob" in md


def test_data_table_without_headers_is_still_a_table():
    """Only the combination disqualifies: full rows survive without <th>."""
    html = """<table>
      <tr><td>alpha</td><td>1</td></tr>
      <tr><td>beta</td><td>2</td></tr>
      <tr><td>gamma</td><td>3</td></tr>
    </table>"""
    md = convert.html_to_markdown(html)
    assert "| --- | --- |" in md and "| beta | 2 |" in md


def test_single_row_table_is_not_rendered_as_a_grid():
    md = convert.html_to_markdown("<table><tr><td>just</td><td>a layout row</td></tr></table>")
    assert "| --- |" not in md
    assert "just" in md and "a layout row" in md


def test_scripts_and_styles_dropped():
    html = "<html><body><main><script>evil()</script><style>.x{}</style><p>keep me</p></main></body></html>"
    out = convert.page_to_markdown(html, mode="article")["markdown"]
    assert "keep me" in out
    assert "evil()" not in out and ".x{}" not in out


# --- reading markup the way a browser does -----------------------------------


def _body(html, **kwargs):
    """Converted body without the source line."""
    return convert.page_to_markdown(html, "https://e.example/dir/page", **kwargs)["markdown"].split("_\n\n", 1)[1]


@pytest.mark.parametrize("dropped", [
    "<div hidden><p>x</div>",
    "<div aria-hidden='true'><p>x<p>y</div>",
    "<ul style='display:none'><li>x<li>y</ul>",
    "<div class='adsbygoogle'><span>x</div>",
    "<div hidden><embed src=x><track></div>",
    "<noscript><div>x</noscript>",
    "<svg><g><path d='M0'></svg>",
    "<table hidden><tr><td>x<td>y<tr><td>z</table>",
])
def test_unclosed_tags_in_a_dropped_element_do_not_take_the_page_with_them(dropped):
    out = _body(f"<body><p>Before.</p>{dropped}<p>The rest of the page.</p></body>")
    assert out == "Before.\n\nThe rest of the page."


def test_hidden_content_with_unclosed_tags_stays_hidden():
    out = _body("<body><div hidden><p>LEAK<div>LEAK</div>LEAK<ul><li>LEAK</ul>LEAK</div><p>Shown.</p></body>")
    assert out == "Shown."


@pytest.mark.parametrize("page", [
    "<!doctype html><title>T</title><p>Text.",
    "<html><head><title>T</title><meta charset=utf-8><p>Text.",
    "<html><head><title>T</title><body><p>Text.",
    "<head><title>T</title>Text.",
])
def test_omitted_head_and_body_tags(page):
    assert convert.page_to_markdown(page)["markdown"] == "# T\n\nText."


def test_optional_end_tags_are_implied():
    out = _body("<body><ul><li>one<li>two<ul><li>nested</ul><li>three</ul><p>first<p>second"
                "<dl><dt>term<dd>meaning<dt>other</dl><h2>Next</h2>")
    assert "\n    - nested" in out and "\n- three" in out, "a sibling item must not nest"
    assert "first\n\nsecond" in out
    assert out.endswith("## Next")


def test_table_without_optional_end_tags():
    out = _body("<table><thead><tr><th>Key<th>Value<tbody><tr><td>a<td>1<tr><td>b<td>2</table><p>After</p>")
    assert "| Key | Value |\n| --- | --- |\n| a | 1 |\n| b | 2 |" in out
    assert out.endswith("After")


def test_stray_end_tag_in_a_cell_does_not_close_the_table():
    out = _body("<div><table><tr><th>A</div><th>B<tr><td>1<td>2</table></div>")
    assert "| A | B |" in out and "| 1 | 2 |" in out


@pytest.mark.parametrize("tag", ["p", "div", "li", "b", "a href=x", "h2", "blockquote", "table", "td",
                                 "table><tr><td", "ul><li", "pre", "span", "section", "dl><dd"])
def test_no_nesting_depth_breaks_conversion(tag):
    """Unclosed or hostile markup can nest without limit; the text still comes out."""
    html = "<body>" + f"<{tag}>word " * 5000 + "<p>The end.</p></body>"
    for mode in ("article", "full"):
        out = convert.page_to_markdown(html, mode=mode)["markdown"]
        assert out.count("word") == 5000 and "The end." in out


def test_deeply_nested_but_closed_markup_keeps_its_order():
    n = 2000
    html = "<body><p>start</p>" + "<div>" * n + "<p>middle</p>" + "</div>" * n + "<p>end</p></body>"
    out = _body(html)
    assert out.index("start") < out.index("middle") < out.index("end")


@pytest.mark.parametrize("html, title", [
    ("<title>\n A &amp; B\n C </title><p>x", "A & B C"),
    ("<title>The <b> tag</b> and &lt;i&gt;</title><p>x", "The <b> tag</b> and <i>"),
    ("<title></title><title>Second</title><p>x", "Second"),
    ("<svg><title>Icon</title></svg><title>Page</title><p>x", "Page"),
    ("<title>Page</title><p>x<svg><title>Icon</title></svg>", "Page"),
])
def test_page_title(html, title):
    page = convert.page_to_markdown(html)
    assert (page["title"], page["markdown"]) == (title, f"# {title}\n\nx")


@pytest.mark.parametrize("end, text", [
    ("AT&T", "AT&T"), ("&lt;b&gt", "<b>"), ("a & b", "a & b"), ("x<br", "x"), ("x<!-- y", "x"),
])
def test_the_very_end_of_a_page(end, text):
    assert _body(f"<p>Seen {end}") == f"Seen {text}"


# --- hostile sizes --------------------------------------------------------------

# n -> a page about n tags long, in shapes where work per tag could grow with the page.
GROWING = {
    "p in button": lambda n: "<body><p><button>" + "<div>a" * n,
    "li": lambda n: "<ul><li>" + "<div>a<li>b" * n,
    "li beyond a list": lambda n: "<li><ul>" + "<div>a<li>b</ul>" * n,
    "dt": lambda n: "<dl><dt>" + "<section>a<dt>b" * n,
    "td": lambda n: "<table><tr><td>" + "<div>a" * n + "<td>b" * n,
    "tr": lambda n: "<table><tr><td><table>" + "<i>" * n + "<tr>" * n,
    "end tag out of scope": lambda n: "<p><object>" + "<i>" * n + "</p>" * n,
    "end tag far out": lambda n: "<b>" + "<div>" * n + "</b><b>" * n,
    "stray end tags": lambda n: "<div>" * n + "</i>" * n,
    "title": lambda n: "<title>" * n,
    "body": lambda n: "<body>" * n,
    "base": lambda n: "<base " * n,
    "open quote": lambda n: "<p title='" * n,
    "comment": lambda n: "<!--" * n,
    "declaration": lambda n: "<!x" * n,
    "less-than signs": lambda n: "<" * n * 5,
    "ampersands": lambda n: "&" * n * 5,
    "unfinished script": lambda n: "<script></scrip" * n,
    "digits in a style": lambda n: "<p style='font-size:" + "1" * n * 5 + "x'>a",
    "colspan": lambda n: f"<table><tr><th>a<th>b<tr><td colspan={n * 200}>a<td>b</table>",
    "rowspan": lambda n: f"<table><tr><th>a<th>b<tr><td rowspan={n * 200}>a<td>b</table>",
    "wide and tall table": lambda n: "<table><tr>" + "<th>a" * (n // 4) + "<tr><td>b" * (n // 4) + "</table>",
}


@pytest.mark.parametrize("shape", GROWING)
def test_time_grows_with_the_page_not_its_square(shape):
    """Conversion cannot be interrupted, so a small hostile page must not be able to
    occupy a worker. Four times the page may take about four times as long; sixteen
    times would be quadratic. The allowance absorbs a busy machine."""
    def seconds(n):
        html = GROWING[shape](n)
        start = time.perf_counter()
        convert.page_to_markdown(html, "https://e.example/")
        return time.perf_counter() - start

    small = min(seconds(4000) for _ in range(3))
    assert seconds(16000) < 8 * small + 0.5


def test_output_stays_in_proportion_to_the_page():
    lists = "<ul>" * 250 + "<li>x" * 1000
    assert len(_body(lists)) < 100 * len(lists)
    table = "<table><tr>" + "<th>a" * 2000 + "<tr><td>b" * 2000 + "</table>"
    out = _body(table)
    assert len(out) < 2 * len(table) and out.count("a") == out.count("b") == 2000


def test_spans_within_reason_are_still_drawn():
    out = _body("<table><tr><th>A<th>B<th>C<tr><td rowspan=99>r<td colspan=2>c<tr><td>x<td>y</table>")
    assert "| r | c |  |\n| r | x | y |" in out


# --- code blocks --------------------------------------------------------------


def test_code_keeps_its_whitespace():
    code = "a:\n  b: 1\n\n\n\n  c:\n   - d\n\tif x:   \n    e"
    assert _body(f"<pre>\n{code}\n</pre>") == f"```\n{code}\n```"


def test_code_gets_no_markdown_added():
    out = _body('<pre><code><b>def</b> <a href="/x">f</a>(*<i>args</i>):<br>  <em>pass</em></code></pre>')
    assert out == "```\ndef f(*args):\n  pass\n```"


def test_code_lines_in_their_own_elements():
    assert _body("<pre><div>one</div><div>  two</div></pre>") == "```\none\n  two\n```"
    assert _body("<pre><span>one</span>\n<span>two</span>\n</pre>") == "```\none\ntwo\n```"


def test_fence_is_longer_than_any_backticks_in_the_code():
    out = _body("<pre>````md\n```\nx\n```\n````</pre>")
    assert out.startswith("`````\n````md") and out.endswith("````\n`````")


def test_code_in_a_table_cell_stays_on_one_line():
    out = _body("<table><tr><th>A</th><th>B</th></tr><tr><td><pre>x = 1\n  y</pre></td><td>2</td></tr></table>")
    assert "| `x = 1 y` | 2 |" in out


def test_empty_code_and_empty_headings_leave_nothing_behind():
    assert _body("<p>a</p><pre>\n</pre><h2><img src=x></h2><p>b</p>") == "a\n\nb"


# --- sections -----------------------------------------------------------------

COMMENTED = """# Tool

## Install

```sh
# download it
get tool
## not a heading either
```

After the code.

~~~~
# still code
```
# and this
~~~~

## Usage

Run it.
"""


def test_comments_in_code_are_not_headings():
    assert [s["title"] for s in convert.split_sections(COMMENTED)] == ["Tool", "Install", "Usage"]
    install = convert.select_section(COMMENTED, "install")
    assert "After the code." in install and "# and this" in install and "Run it." not in install


def test_an_unclosed_fence_does_not_hide_headings():
    assert "Next" in convert.outline("# Top\n\n```\n\nstray\n\n## Next\n\ntext")


def test_html_comments_in_code_do_not_split_the_section():
    page = "<h2>Install</h2><pre># comment\nrun</pre><p>Then this.</p><h2>Use</h2><p>x</p>"
    md = convert.page_to_markdown(page)["markdown"]
    assert convert.outline(md).count("\n") == 1
    assert "Then this." in convert.select_section(md, "Install")


def test_exact_heading_wins_over_an_earlier_partial_match():
    md = "# History of X - Wiki\n\nintro\n\n# History of X\n\n## Prehistory\n\np\n\n## History\n\nh"
    assert convert.select_section(md, "history") == "## History\n\nh"


def test_the_page_title_is_matched_last():
    md = "# Installing Foo - Docs\n\nintro\n\n# Installing Foo\n\n## Overview\n\no\n\n## Install steps\n\ns"
    assert convert.select_section(md, "install") == "## Install steps\n\ns"
    assert "intro" in convert.select_section(md, "foo - docs")      # still reachable by name


def test_headings_match_without_their_markup():
    md = "# T\n\n## Install guide\n\na\n\n## [Install](https://e.com/#i)[\u00b6](https://e.com/#i)\n\nb"
    assert convert.select_section(md, "install").endswith("b")
    assert convert.select_section(md, "  ") is None


def test_an_empty_heading_does_not_swallow_the_next_line():
    assert convert.outline("##\n\nA paragraph.\n\n## Real\n\nx").count("chars") == 1


# --- links --------------------------------------------------------------------


@pytest.mark.parametrize("base, expected", [
    ("https://cdn.example/docs/", "https://cdn.example/docs/next"),
    ("/v2/", "https://e.example/v2/next"),
    ("javascript:alert(1)", "https://e.example/dir/next"),
    ("https://cdn.example/" + "x" * 3000 + "/", "https://e.example/dir/next"),
])
def test_base_href_is_what_links_resolve_against(base, expected):
    page = f'<html><head><base target="_top" href="{base}"></head><body><p><a href="next">go</a></p></body></html>'
    assert f"[go]({expected})" in _body(page)
