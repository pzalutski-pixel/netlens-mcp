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


def test_scripts_and_styles_dropped():
    html = "<html><body><main><script>evil()</script><style>.x{}</style><p>keep me</p></main></body></html>"
    out = convert.page_to_markdown(html, mode="article")["markdown"]
    assert "keep me" in out
    assert "evil()" not in out and ".x{}" not in out
