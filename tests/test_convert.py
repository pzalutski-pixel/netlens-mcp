"""Tests for HTML -> Markdown conversion, ad/boilerplate stripping, and article isolation."""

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
