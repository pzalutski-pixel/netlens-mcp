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
    "<svg><g><path d='M0'>",
    "<svg><foreignObject><div>x<p>y</foreignObject></svg>",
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
    "superscripts": lambda n: "<p>10" + "<sup>6</sup>1<sub>2</sub>" * (n // 4),
    "nested superscripts": lambda n: "<p>" + ("<sup>" * 200 + "a" + "</sup>" * 200) * (n // 200),
    "empty superscripts": lambda n: "<sup>" * 200 + "<b></b>" * n + "1",
    "formulas": lambda n: "<math><msup><mi>x</mi><mfrac><mn>1</mn><mi>b</mi></mfrac></msup></math>" * (n // 4),
    "one long formula": lambda n: "<math>" + "<msup><mi>x</mi><mn>2</mn></msup>" * (n // 4) + "</math>",
    "nested formula": lambda n: "<math>" + "<msqrt><mrow>" * 100 + "<mi>x</mi>" * n + "</math>",
    "unclosed formulas": lambda n: "<math><msup>" * n + "<mi>x",
    "quotes": lambda n: "<blockquote>a" * n,
    "lines in nested quotes": lambda n: "<blockquote>" * 200 + "a<br>" * n,
    "code in nested quotes": lambda n: "<blockquote>" * 200 + "<pre>a\nb</pre>" * (n // 4),
    "definitions": lambda n: "<dl>" + "<dt>a<dd>b" * (n // 4) + "<dt></dt>" * (n // 4),
    "empty items": lambda n: "<ul>" + "<li><div> </div>" * (n // 4),
    "captions": lambda n: "<table><caption>a</caption><tr><th>a<th>b<tr><td>a<td>b</table>" * (n // 4),
    "articles": lambda n: "<div>" * 200 + "<article>text</article>" * n,
    "articles far apart": lambda n: ("<div>" * 200 + "<article>text</article>" + "</div>" * 200) * (n // 200),
    "headings in articles": lambda n: "<article><h2><a>text</a></h2></article>" * (n // 4),
    "navs": lambda n: "<p>" + "text " * n * 5 + "</p>" + "<nav>a</nav><div><footer>b</footer></div>" * (n // 4),
    "refreshes": lambda n: ("<meta http-equiv=refresh content='" + "0" * 100 + "'>") * n,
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
    quotes = "<blockquote>" * 250 + "x<br>" * 1000
    assert len(_body(quotes)) < 100 * len(quotes)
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


# --- superscripts and subscripts ------------------------------------------------


@pytest.mark.parametrize("html, text", [
    ("10<sup>6</sup> cells", "10^6 cells"),
    ("10<sup>-9</sup> m and 10<sup>\u22129</sup> m", "10^-9 m and 10^\u22129 m"),
    ("2<sup>32</sup>\u20131", "2^32\u20131"),
    ("x<sup>n</sup>", "x^n"),
    ("x<sup><i>n</i></sup>", "x^n"),
    ("x<sup>n+1</sup>", "x^(n+1)"),
    ("x<sup>(n+1)</sup>", "x^(n+1)"),
    ("x<sup>1/2</sup>", "x^(1/2)"),
    ("e<sup>-kt</sup> e<sup>i\u03c0</sup> e<sup>ax+b</sup>", "e^(-kt) e^(i\u03c0) e^(ax+b)"),
    ("2<sup>2<sup>n</sup></sup>", "2^(2^n)"),
    ("Ca<sup>2+</sup> and Cl<sup>\u2212</sup>", "Ca^2+ and Cl^\u2212"),
    ("the <sup>14</sup>C date", "the ^14C date"),
    ("10<sup> 6 </sup>cells", "10^6 cells"),
    ("10<sup>6</sup>5", "10^(6)5"),
    ("<code>2<sup>32</sup></code>", "`2^32`"),
    ("<a href='https://o.example/'>Up to 10<sup>6</sup> users</a>", "[Up to 10^6 users](https://o.example/)"),
])
def test_exponents_are_marked(html, text):
    """On the line, 10<sup>6</sup> would read 106."""
    assert _body(f"<p>{html}</p>") == text


@pytest.mark.parametrize("html, text", [
    ("1<sup>st</sup>, 2<sup>nd</sup> and 1<sup>er</sup>", "1st, 2nd and 1er"),
    ("Foo<sup>TM</sup> Bar<sup>\u00ae</sup> 20<sup>\u00b0</sup>C", "FooTM Bar\u00ae 20\u00b0C"),
    ("said<sup>[1]</sup> so<sup>(2)</sup> page<sup>: 3</sup>", "said[1] so(2) page: 3"),
    ("said<sup>[<a href='/n#1'>1</a>]</sup>", "said[[1](https://e.example/n#1)]"),
    ("said<sup><a href='/n'>1</a></sup>", "said[1](https://e.example/n)"),
    ("said<a href='/n'><sup>1</sup></a>", "said[1](https://e.example/n)"),
    ("5<sup>*</sup>", "5*"),
    ("<sup>Small print about the well-known offer</sup>", "Small print about the well-known offer"),
    ("<sup>and/or</sup>", "and/or"),
    ("a<sup></sup>b", "ab"),
])
def test_other_superscripts_stay_as_they_are(html, text):
    assert _body(f"<p>{html}</p>") == text


@pytest.mark.parametrize("html, text", [
    ("H<sub>2</sub>O, C<sub>6</sub>H<sub>12</sub>, x<sub>i</sub>", "H2O, C6H12, xi"),
    ("1010<sub>2</sub>", "1010_2"),
    ("log<sub>2</sub>8 and log<sub>10</sub> 5", "log_(2)8 and log10 5"),
    ("<sup>14</sup><sub>6</sub>C", "^14_6C"),
    ("x<sub>1</sub><sup>2</sup>", "x1^2"),
])
def test_subscripts_are_marked_only_where_digits_would_join(html, text):
    assert _body(f"<p>{html}</p>") == text


@pytest.mark.parametrize("html, text", [
    ("1<sup>1</sup>/<sub>2</sub> cups", "1 1/2 cups"),
    ("<sup>3</sup>\u2044<sub>4</sub> inch", "3/4 inch"),
    ("x<sup>2</sup>/2", "x^2/2"),
])
def test_fractions_set_with_a_superscript_and_a_subscript(html, text):
    assert _body(f"<p>{html}</p>") == text


def test_exponents_in_preformatted_text():
    assert _body("<pre>2<sup>32</sup> 1<sup>st</sup> 10<sub>2</sub></pre>") == "```\n2^32 1st 10_2\n```"


# --- formulas -------------------------------------------------------------------


def _math(inside, attrs=""):
    return _body(f"<p>so <math {attrs}>{inside}</math>.</p>").removeprefix("so ").removesuffix(".")


QUADRATIC = """<mi>x</mi><mo>=</mo> <mfrac><mrow><mo>\u2212</mo><mi>b</mi><mo>\u00b1</mo>
  <msqrt><msup><mi>b</mi><mn>2</mn></msup><mo>\u2212</mo><mn>4</mn><mi>a</mi><mi>c</mi></msqrt></mrow>
  <mrow><mn>2</mn><mi>a</mi></mrow></mfrac>"""


@pytest.mark.parametrize("mathml, text", [
    (QUADRATIC, "x=(\u2212b\u00b1\u221a(b^2\u22124ac))/(2a)"),
    ("<msup><mi>x</mi><mrow><mi>n</mi><mo>+</mo><mn>1</mn></mrow></msup>", "x^(n+1)"),
    ("<msup><mfrac><mi>a</mi><mi>b</mi></mfrac><mn>2</mn></msup>", "(a/b)^2"),
    ("<msup><mrow><mo>(</mo><mi>a</mi><mo>+</mo><mi>b</mi><mo>)</mo></mrow><mn>2</mn></msup>", "(a+b)^2"),
    ("<msub><mi>x</mi><mn>1</mn></msub>", "x_1"),
    ("<msubsup><mi>x</mi><mi>i</mi><mrow><mi>a</mi><mi>b</mi></mrow></msubsup>", "x_i^(ab)"),
    ("<mroot><mi>x</mi><mn>3</mn></mroot>", "x^(1/3)"),
    ("<mn>2</mn><mfrac><mn>1</mn><mn>2</mn></mfrac><mi>x</mi>", "2 1/2 x"),
    ("<msub><mi>log</mi><mn>2</mn></msub><mn>8</mn>", "log_2 8"),
    ("<munderover><mo>\u2211</mo><mrow><mi>i</mi><mo>=</mo><mn>1</mn></mrow><mi>n</mi></munderover><mi>i</mi>",
     "\u2211_(i=1)^n i"),
    ("<mi>sin</mi><mo>\u2061</mo><mi>x</mi>", "sin x"),
    ("<msup><mi>f</mi><mo>\u2032</mo></msup><mo>(</mo><mi>x</mi><mo>)</mo>", "f\u2032(x)"),
    ("<mover><mi>x</mi><mo>\u00af</mo></mover>", "x\u00af"),
    ("<mo>[</mo><mtable><mtr><mtd><mn>1</mn></mtd><mtd><mn>0</mn></mtd></mtr>"
     "<mtr><mtd><mn>0</mn></mtd><mtd><mn>1</mn></mtd></mtr></mtable><mo>]</mo>", "[1 0; 0 1]"),
    ("<mo>(</mo><mfrac linethickness=0><mi>n</mi><mi>k</mi></mfrac><mo>)</mo>", "(n choose k)"),
    ("<mi>f</mi><mfenced><mi>x</mi><mi>y</mi></mfenced>", "f(x,y)"),
    ("<mi>x</mi><mtext> if </mtext><mi>y</mi>", "x if y"),
])
def test_formulas_are_written_on_one_line(mathml, text):
    assert _math(mathml) == text


def test_the_tex_source_of_a_formula_is_preferred():
    tex = r'<annotation encoding="application/x-tex">\frac{a}{b}</annotation>'
    assert _math(f"<semantics><mrow><mi>a</mi></mrow>{tex}</semantics>") == r"$\frac{a}{b}$"
    assert _math("<mi>a</mi>", r'alttext="\alpha^{2}"') == r"$\alpha^{2}$"
    assert _math("<mi>x</mi><mo>+</mo><mn>1</mn>", 'alttext="x+1"') == "x+1"
    other = '<annotation encoding="application/x-maple">junk</annotation>'
    assert _math(f"<semantics><mrow><mi>a</mi></mrow>{other}</semantics>") == "a"


def test_an_unclosed_formula_ends_where_the_page_goes_on():
    out = _body("<p>so <math><msup><mi>x</mi><mn>2</mn><p>Then</p><h2>Next</h2><p>See <a href='/a'>this</a>.")
    assert out == "so x^2\n\nThen\n\n## Next\n\nSee [this](https://e.example/a)."


def test_a_displayed_formula_has_its_own_line():
    assert _body("<p>so<math display=block><mi>x</mi></math>holds</p>") == "so\nx\nholds"


# --- quotes, captions and lists ---------------------------------------------------


def test_every_line_of_a_quote_is_marked():
    """Otherwise the quoted words read as the author's own."""
    out = _body("<p>Alice wrote:</p><blockquote><p>It is safe.</p><p>Use it.</p></blockquote><p>I disagree.</p>")
    assert out == "Alice wrote:\n\n> It is safe.\n>\n> Use it.\n\nI disagree."


def test_blocks_inside_a_quote_are_marked_too():
    out = _body("<blockquote><h3>Head</h3><ul><li>a<li>b</ul><pre>if x:\n\n  y</pre>"
                "<table><tr><th>A<th>B<tr><td>1<td>2</table><blockquote>older<pre>z\nw</pre></blockquote>"
                "</blockquote><p>after</p>")
    quote, after = out.rsplit("\n\n", 1)
    assert after == "after"
    assert quote.split("\n") == [
        "> ### Head", ">", "> - a", "> - b", ">", "> ```", "> if x:", ">", ">   y", "> ```", ">",
        "> | A | B |", "> | --- | --- |", "> | 1 | 2 |", ">",
        "> > older", "> >", "> > ```", "> > z", "> > w", "> > ```"]


def test_a_quote_in_a_list_or_a_cell():
    assert _body("<ul><li>x<blockquote>q</blockquote><li>y</ul>") == "- x\n\n> q\n\n- y"
    assert "| q | 2 |" in _body("<table><tr><th>A<th>B<tr><td><blockquote>q</blockquote><td>2</table>")


def test_a_table_caption_appears_above_the_table():
    out = _body("<table><caption>Revenue, <b>in millions</b></caption><tr><th>Y<th>R<tr><td>1<td>5</table>")
    assert out == "Revenue, **in millions**\n\n| Y | R |\n| --- | --- |\n| 1 | 5 |"


def test_terms_and_definitions_have_their_own_lines():
    out = _body("<dl><dt>timeout</dt><dd>Seconds to wait</dd><dt>retries</dt><dd>How many</dd></dl>")
    assert out == "timeout\nSeconds to wait\nretries\nHow many"


def test_block_elements_do_not_run_together():
    out = _body("<figure><figcaption>Fig 1</figcaption></figure><details><summary>More</summary>Body</details>"
                "<address>Addr</address><select><option>A</option><option>B</option></select>")
    assert out.split() == ["Fig", "1", "More", "Body", "Addr", "A", "B"]


def test_list_text_stays_on_the_line_of_its_marker():
    out = _body("<ul><li><p>One</p></li><li> <div><p>Two</p></div><ul><li><p>Nested</p></li></ul></li></ul>"
                "<ol><li><p>S1</p></li></ol>")
    assert [line for line in out.split("\n") if line] == ["- One", "- Two", "    - Nested", "1. S1"]


@pytest.mark.parametrize("inside, text", [
    ("<h3>T</h3>x", "-\n\n### T\n\nx"),
    ("<pre>c</pre>", "-\n\n```\nc\n```"),
    ("<ul><li>n</ul>", "-\n    - n"),
    ("", "-\nafter"),
])
def test_list_items_that_start_with_a_block(inside, text):
    out = _body(f"<ul><li>{inside}</li></ul>after")
    assert out.startswith(text) and out.endswith("after")


def test_list_numbers_are_the_ones_shown():
    assert _body("<ol start=4><li>a<li>b<li value=9>c<li>d</ol>") == "4. a\n5. b\n9. c\n10. d"
    assert _body("<ol start=x><li>a<li value=''>b</ol><ol start=0><li>c</ol>") == "1. a\n2. b\n\n0. c"


# --- which part of the page --------------------------------------------------------


def _post(name, words, heading="h2"):
    return f"<article><{heading}>{name}</{heading}><p>{(name + ' says so. ') * words}</p></article>"


def _card(name):
    return f"<article><h3><a href='/{name}'>{name}</a></h3><p>{(name + ' in short. ') * 12}</p></article>"


def test_every_post_of_a_thread_is_returned():
    posts = _post("Ann", 60) + _post("Bob", 20) + _post("Cy", 25)
    page = (f"<body><header>SITE HEADER</header><div id=wrap><h1>Thread</h1><div>{posts}</div></div>"
            "<aside>SIDEBAR</aside></body>")
    out = _body(page)
    assert all(f"{name} says so." in out for name in ("Ann", "Bob", "Cy"))
    assert "SITE" not in out and "SIDEBAR" not in out


def test_posts_in_wrappers_of_their_own_are_all_returned():
    page = "<body><p>Stray.</p><div>" + "".join(
        f"<div><div>{_post(name, 20)}</div></div>" for name in ("Ann", "Bob", "Cy")) + "</div></body>"
    out = _body(page)
    assert all(f"{name} says so." in out for name in ("Ann", "Bob", "Cy")) and "Stray" not in out


def test_the_entries_of_a_blog_are_all_returned():
    out = _body("<body>" + "".join(_card(name) for name in ("One", "Two", "Three")) + "</body>")
    assert all(f"{name} in short." in out for name in ("One", "Two", "Three"))


def test_teasers_next_to_an_article_do_not_pull_in_the_page():
    teasers = "".join(_card(f"Teaser{i}") for i in range(12))
    out = _body(f"<body><p>{'PAGE TEXT ' * 40}</p>{_post('Story', 60, 'h1')}<div>{teasers}</div></body>")
    assert "Story says so." in out and "PAGE TEXT" not in out and "Teaser" not in out


def test_cards_as_long_as_the_longest_article_are_not_teasers():
    promo = "<article><h3>Promo</h3><p>" + "Promo text. " * 24 + "</p></article>"
    out = _body(f"<body>{promo}{''.join(_card(name) for name in ('One', 'Two', 'Three'))}</body>")
    assert "Promo text." in out and "Three in short." in out


def test_an_article_that_dominates_is_returned_alone_with_a_note():
    page = f"<body>{_post('Story', 300)}<div>{_post('Reply', 40)}</div></body>"
    res = convert.page_to_markdown(page)
    assert "Reply" not in res["markdown"]
    assert res["left_out"].startswith("604 characters of text in other articles on this page were left out")
    assert "mode='full' keeps them" in res["left_out"]
    full = convert.page_to_markdown(page, mode="full")
    assert "Reply says so." in full["markdown"] and full["left_out"] is None


def test_main_is_preferred_to_the_articles_in_it():
    out = _body(f"<body><main><p>Intro text.</p>{_post('Ann', 30)}{_post('Bob', 5)}</main></body>")
    assert "Intro text." in out and "Bob says so." in out


PROSE = "A sentence of the actual content. " * 20


def test_page_level_header_aside_and_footer_are_left_out_without_a_landmark():
    page = (f"<body><header>HEADER {PROSE[:200]}</header><nav>NAV</nav><div><section><header>Part one</header>"
            f"<p>{PROSE}</p><aside>A remark.</aside></section></div><div><aside>ASIDE {PROSE[:200]}</aside></div>"
            "<footer>FOOTER</footer></body>")
    out = _body(page)
    assert "actual content" in out and "Part one" in out and "A remark." in out
    assert not any(word in out for word in ("HEADER", "NAV", "ASIDE", "FOOTER"))
    full = _body(page, mode="full")
    assert all(word in full for word in ("HEADER", "NAV", "ASIDE", "FOOTER"))


@pytest.mark.parametrize("tag", ["header", "nav", "aside", "footer"])
def test_content_that_sits_in_page_chrome_is_kept(tag):
    assert "actual content" in _body(f"<body><{tag}><p>{PROSE}</p></{tag}><div><p>Short.</p></div></body>")
    assert "actual content" in _body(f"<body><{tag}><p>{PROSE}")
    assert _body(f"<body><{tag}><a href='/x'>Only link</a></{tag}></body>") == "[Only link](https://e.example/x)"


READING = "<h2>Reading</h2><ul>" + "".join(
    f"<li><a href='https://o.example/{i}'>A recommended title, number {i}</a></li>" for i in range(12)) + "</ul>"


def test_blocks_of_links_are_left_out_of_an_article_with_a_note():
    res = convert.page_to_markdown(f"<body><main><p>{PROSE * 3}</p>{READING}</main></body>")
    assert "recommended title" not in res["markdown"]
    assert res["left_out"] == ("350 characters of text in blocks of links on this page were left out; "
                               "mode='full' keeps them")


def test_full_mode_keeps_blocks_of_links():
    page = (f"<body><nav>{READING}</nav><main><p>{PROSE * 3}</p>{READING}<div hidden>HIDDEN</div>"
            "<div class=adsbygoogle>ADVERT</div></main></body>")
    res = convert.page_to_markdown(page, mode="full")
    assert res["markdown"].count("recommended title, number 11") == 2 and res["left_out"] is None
    assert "HIDDEN" not in res["markdown"] and "ADVERT" not in res["markdown"]


def test_trivial_amounts_left_out_get_no_note():
    menu = "<ul>" + "<li><a href='/x'>Menu entry</a></li>" * 25 + "</ul>"
    res = convert.page_to_markdown(f"<body><main><p>{PROSE * 20}</p>{menu}</main></body>")
    assert "Menu entry" not in res["markdown"] and res["left_out"] is None
    res = convert.page_to_markdown(f"<body>{_post('Story', 60)}<article>Tiny.</article></body>")
    assert "Tiny." not in res["markdown"] and res["left_out"] is None


# --- pages without text ---------------------------------------------------------------


@pytest.mark.parametrize("html", ["", "<html><head><script src=a.js></script></head><body><div id=root></div>",
                                  "<title>App</title><img src=x>"])
def test_a_page_without_text_says_so(html):
    warning = convert.page_to_markdown(html)["warning"]
    assert warning.startswith(f"No readable text was found in {len(html)} characters of HTML")


@pytest.mark.parametrize("content, target", [
    ("0; url=/en/latest/", "https://e.example/en/latest/"),
    ("0;URL='next page.html'", "https://e.example/dir/next%20page.html"),
    (" 5 , https://o.example/", "https://o.example/"),
    ("0 /plain", "https://e.example/plain"),
    ("300", ""), ("0; url=", ""), ("0; url=page#top", ""), ("0; url=javascript:alert(1)", ""), ("x", ""),
])
def test_where_a_refresh_leads(content, target):
    html = f'<head><meta http-equiv="Refresh" content="{content}"></head>'
    assert convert.page_to_markdown(html, "https://e.example/dir/page")["refresh"] == target


def test_a_refresh_for_browsers_without_scripts_is_not_reported():
    html = "<head><noscript><meta http-equiv=refresh content='0; url=/nojs'></noscript></head><p>Text."
    assert convert.page_to_markdown(html, "https://e.example/")["refresh"] == ""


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
