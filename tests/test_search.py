"""Tests for search-result parsing, engine selection, and fallback."""

import base64
import json

import pytest

from netlens_mcp import search


def _bing_href(real_url: str) -> str:
    token = base64.urlsafe_b64encode(real_url.encode()).decode().rstrip("=")
    return f"https://www.bing.com/ck/a?!&amp;&amp;p=abc&amp;u=a1{token}&amp;ntb=1"

DDG_HTML = """
<div class="result">
  <a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fa&rut=x">First <b>Result</b></a>
  <a class="result__snippet" href="#">Snippet one.</a>
</div>
<div class="result">
  <a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fb">Second Result</a>
  <a class="result__snippet" href="#">Snippet two.</a>
</div>
"""

# Real Bing markup: multi-class b_algo, <h2> with attributes, base64 redirect href.
BING_HTML = (
    '<li class="b_algo"><h2 class="b_topTitle">'
    f'<a href="{_bing_href("https://example.com/a")}">Bing A</a></h2>'
    '<p class="b_lineclamp2">Bing snippet A.</p></li>'
    '<li class="b_algo b_algoBigWiki">'
    f'<h2><a href="{_bing_href("https://example.com/b")}">Bing B</a></h2>'
    '<p>Bing snippet B.</p></li>'
)

# Real Mojeek markup: <li class="rN"> with <h2><a href="REAL_URL">.
MOJEEK_HTML = """
<ul class="results-standard">
  <li class="r1"><h2><a href="https://example.com/a">Mojeek A</a></h2><p class="s">Mojeek snippet A.</p></li>
  <li class="r2"><h2><a href="https://example.com/b">Mojeek B</a></h2><p class="s">Mojeek snippet B.</p></li>
</ul>
"""


def test_parse_ddg_decodes_wrapped_urls_and_snippets():
    r = search._parse_ddg(DDG_HTML, 8)
    assert r[0]["url"] == "https://example.com/a"
    assert r[0]["title"] == "First Result"
    assert r[0]["snippet"] == "Snippet one."
    assert r[1]["url"] == "https://example.com/b"


def test_a_ddg_result_without_a_snippet_does_not_take_the_next_one():
    html = DDG_HTML.replace('<a class="result__snippet" href="#">Snippet one.</a>', "")
    assert [x["snippet"] for x in search._parse_ddg(html, 8)] == ["", "Snippet two."]
    assert [x["snippet"] for x in search._parse_ddg(html, 1)] == [""]


def test_entities_in_result_urls_are_decoded():
    url = "https://example.com/x?a=1&amp;b=2"
    mojeek = search._parse_mojeek(MOJEEK_HTML.replace("https://example.com/a", url), 8)
    ddg = search._parse_ddg(f'<a class="result__a" href="{url}">T</a>', 8)
    assert mojeek[0]["url"] == ddg[0]["url"] == "https://example.com/x?a=1&b=2"


def test_parse_ddg_respects_limit():
    assert len(search._parse_ddg(DDG_HTML, 1)) == 1


def test_parse_bing_decodes_redirect_urls():
    r = search._parse_bing(BING_HTML, 8)
    assert [x["url"] for x in r] == ["https://example.com/a", "https://example.com/b"]
    assert r[0]["title"] == "Bing A"
    assert r[0]["snippet"] == "Bing snippet A."


def test_bing_real_url_passthrough_when_not_redirect():
    assert search._bing_real_url("https://plain.example.com/x") == "https://plain.example.com/x"


def test_parse_mojeek():
    r = search._parse_mojeek(MOJEEK_HTML, 8)
    assert r[0]["title"] == "Mojeek A"
    assert r[0]["url"] == "https://example.com/a"
    assert r[0]["snippet"] == "Mojeek snippet A."


def test_resolve_order_defaults_to_chain(monkeypatch):
    monkeypatch.delenv("NETLENS_SEARCH_ENGINE", raising=False)
    monkeypatch.delenv("NETLENS_SEARXNG_URL", raising=False)
    assert search._resolve_order(None) == search.DEFAULT_ORDER


def test_resolve_order_specific_engine():
    assert search._resolve_order("bing") == ("bing",)


def test_resolve_order_env_default(monkeypatch):
    monkeypatch.setenv("NETLENS_SEARCH_ENGINE", "mojeek")
    assert search._resolve_order(None) == ("mojeek",)


def test_resolve_order_prefers_searxng_when_configured(monkeypatch):
    monkeypatch.delenv("NETLENS_SEARCH_ENGINE", raising=False)
    monkeypatch.setenv("NETLENS_SEARXNG_URL", "https://searx.example.org")
    assert search._resolve_order("auto") == ("searxng", *search.DEFAULT_ORDER)


def test_search_falls_through_to_next_engine(monkeypatch):
    calls = []

    def fake_run(name, query, limit, *a, **k):
        calls.append(name)
        if name == "duckduckgo":
            return [], "no results", {}
        return [{"title": "hit", "url": "u", "snippet": ""}], "ok", {}

    monkeypatch.setattr(search, "_run_engine", fake_run)
    monkeypatch.delenv("NETLENS_SEARXNG_URL", raising=False)
    monkeypatch.delenv("NETLENS_SEARCH_ENGINE", raising=False)
    out = search.search("q")
    assert out and out[0]["title"] == "hit"
    assert calls == ["duckduckgo", "mojeek"]  # order is ddg -> mojeek -> bing; stops at mojeek


def test_every_engine_attempt_is_recorded(monkeypatch):
    """Falling through to another engine must never be an invisible decision."""
    monkeypatch.setattr(search, "_run_engine", lambda name, q, limit, *a, **k:
                        ([], "HTTP 200, 5,000 characters, no parsable results", {}))
    monkeypatch.delenv("NETLENS_SEARXNG_URL", raising=False)
    monkeypatch.delenv("NETLENS_SEARCH_ENGINE", raising=False)
    out = search.search_detailed("q")
    assert out["results"] == [] and out["engine"] is None
    assert [a["engine"] for a in out["attempts"]] == list(search.DEFAULT_ORDER)
    assert all("no parsable results" in a["outcome"] for a in out["attempts"])


def test_successful_search_reports_which_engine_answered(monkeypatch):
    def fake(name, query, limit, *a, **k):
        if name == "duckduckgo":
            return [], "HTTP 202", {}
        return [{"title": "t", "url": "u", "snippet": ""}], "ok", {}

    monkeypatch.setattr(search, "_run_engine", fake)
    monkeypatch.delenv("NETLENS_SEARXNG_URL", raising=False)
    monkeypatch.delenv("NETLENS_SEARCH_ENGINE", raising=False)
    out = search.search_detailed("q")
    assert out["engine"] == "mojeek"
    # the throttled first engine is still visible to the caller
    assert out["attempts"][0] == {"engine": "duckduckgo", "outcome": "HTTP 202"}


def test_non_200_is_not_parsed(monkeypatch):
    """A 202 is the server saying something other than 'here is your page'."""
    monkeypatch.setattr(search.fetcher, "fetch",
                        lambda url, **k: {"status": 202, "html": "x" * 50_000})
    assert search._run_engine("duckduckgo", "q", 8) == ([], "HTTP 202", {})


def test_a_page_without_results_is_described_not_interpreted(monkeypatch):
    """A challenge page can arrive with status 200. Its size and its own title let
    the caller see what came back."""
    page = "<html><head><title>\n Captcha &amp; more </title></head><body>prove it</body></html>"
    monkeypatch.setattr(search.fetcher, "fetch", lambda url, **k: {"status": 200, "html": page})
    for engine in search.ENGINES:
        results, outcome, _ = search._run_engine(engine, "q", 8)
        assert results == []
        assert outcome == f'HTTP 200, {len(page)} characters titled "Captcha & more", no parsable results'


def test_unknown_engine_is_an_error_that_names_the_valid_ones(monkeypatch):
    with pytest.raises(ValueError, match="'gogle'. Valid: auto, duckduckgo, bing, mojeek, searxng"):
        search.search("q", engine="gogle")
    monkeypatch.setenv("NETLENS_SEARCH_ENGINE", "gogle")
    with pytest.raises(ValueError, match="in NETLENS_SEARCH_ENGINE"):
        search.search("q")


# --- SearXNG outcomes and caching, against a local server ---------------------


@pytest.fixture
def searxng(internal, monkeypatch):
    monkeypatch.setenv("NETLENS_SEARXNG_URL", internal.url)
    monkeypatch.setenv("NETLENS_CACHE_TTL", "300")
    return internal


def _reply(**fields):
    return 200, {"Content-Type": "application/json"}, json.dumps(fields).encode()


HIT = {"title": "T", "url": "https://e.com", "content": "c"}


def _outcome(query="q"):
    return search.search_detailed(query, engine="searxng")["attempts"][0]["outcome"]


def test_searxng_not_configured_is_reported():
    assert _outcome() == "not configured (NETLENS_SEARXNG_URL is not set)"


def test_searxng_status_is_reported(searxng):
    searxng.pages["/search"] = (403, {}, b"Forbidden")
    assert _outcome() == "HTTP 403"


@pytest.mark.parametrize("body", [b"<html><title>SearXNG</title></html>", b"[1, 2]", b""])
def test_searxng_reply_that_is_not_its_json_is_reported(searxng, body):
    searxng.pages["/search"] = (200, {}, body)
    assert f"HTTP 200, {len(body)} characters" in _outcome() and "not JSON" in _outcome()


def test_searxng_unresponsive_upstreams_are_reported(searxng):
    searxng.pages["/search"] = _reply(results=[], unresponsive_engines=[
        ["brave", "Suspended: too many requests"], ["duckduckgo", "CAPTCHA"]])
    assert _outcome() == ("no results (unresponsive upstreams: brave: Suspended: too many requests; "
                          "duckduckgo: CAPTCHA)")
    searxng.pages["/search"] = _reply(results=[], unresponsive_engines=[])
    assert _outcome("other") == "no results"


def test_an_empty_searxng_reply_is_not_cached(searxng):
    """The instance recovers in seconds; a cached empty reply would hide that."""
    searxng.pages["/search"] = _reply(results=[])
    assert search.search("q", engine="searxng") == []
    searxng.pages["/search"] = _reply(results=[HIT])
    assert search.search("q", engine="searxng")[0]["title"] == "T"
    assert search.search("q", engine="searxng")[0]["title"] == "T"
    assert len(searxng.requests) == 2, "a reply with results is served from the cache"


@pytest.mark.parametrize("fields, extra", [
    ({"answers": [{"answer": "4"}]}, {"answers": ["4"]}),
    ({"infoboxes": [{"infobox": "Box", "content": "c", "id": "u"}]},
     {"infoboxes": [{"title": "Box", "content": "c", "url": "u"}]}),
])
def test_an_answer_without_results_is_a_reply(searxng, fields, extra):
    """It ends the search, but only results are worth keeping for a repeat."""
    searxng.pages["/search"] = _reply(results=[], **fields)
    for _ in range(2):
        found = search.search_detailed("q")
        assert found == {"results": [], "engine": "searxng", "extras": extra,
                         "attempts": [{"engine": "searxng", "outcome": "ok"}]}
    assert len(searxng.requests) == 2


def test_suggestions_alone_are_not_a_reply(searxng):
    searxng.pages["/search"] = _reply(results=[], suggestions=["other"])
    assert _outcome() == "no results"


@pytest.mark.parametrize("url, reason", [
    ("http://user:hunter2@127.0.0.1:{closed}", "could not connect"),
    ("http://user:hunter2@searx.lan", "the host name did not resolve"),
    ("http://user:hunter2@searx.lan:http", "not a usable http(s) URL"),
    ("ftp://user:hunter2@searx.lan", "not a usable http(s) URL"),
    ("http://user:hunter2@127.0.0.1:{to_private}", "an address that is not public"),
])
def test_searxng_failures_give_the_reason_but_not_the_address(transport, internal, monkeypatch, url, reason):
    import socket
    with socket.socket() as s:                 # a port with nothing behind it
        s.bind(("127.0.0.1", 0))
        closed = s.getsockname()[1]
        internal.redirect("/search", "http://10.11.12.13/")
        monkeypatch.setenv("NETLENS_SEARXNG_URL", url.format(closed=closed, to_private=internal.port))
        monkeypatch.setenv("NETLENS_SEARXNG_TIMEOUT", "3")
        outcome = _outcome()
    assert outcome.startswith("error: ")
    assert reason in outcome or closed and "timed out" in outcome and "{closed}" in url
    for secret in ("127.0.0.1", "10.11.12.13", "searx.lan", "hunter2", "user", str(closed), str(internal.port)):
        assert secret not in outcome


def test_scraped_engine_failures_give_the_reason(transport, site, monkeypatch):
    site.close()
    monkeypatch.setitem(search.ENGINES, "mojeek", (lambda q: site.url + "/m?q=" + q, search._parse_mojeek))
    outcome = search.search_detailed("q", engine="mojeek")["attempts"][0]["outcome"]
    assert outcome.startswith("error: TransportError: ") and len(outcome) > 40


def test_an_empty_scraped_page_is_not_cached(site, monkeypatch):
    monkeypatch.setenv("NETLENS_CACHE_TTL", "300")
    monkeypatch.setitem(search.ENGINES, "mojeek", (lambda q: site.url + "/m?q=" + q, search._parse_mojeek))
    site.pages["/m"] = (200, {}, b"<title>Captcha</title>")
    assert search.search("q", engine="mojeek") == []
    site.pages["/m"] = (200, {}, MOJEEK_HTML.encode())
    assert len(search.search("q", engine="mojeek")) == 2
    assert len(search.search("q", engine="mojeek")) == 2
    assert len(site.requests) == 2


def test_scraped_engines_report_unsupported_arguments(monkeypatch):
    """Accepting page/time_range and ignoring them would be a silent lie."""
    results, outcome, _ = search._run_engine("duckduckgo", "q", 8, page=2)
    assert results == [] and "does not support page" in outcome
    _, outcome, _ = search._run_engine("bing", "q", 8, time_range="week")
    assert "time_range" in outcome


def test_searxng_passes_filters_and_surfaces_extras(monkeypatch):
    monkeypatch.setenv("NETLENS_SEARXNG_URL", "https://searx.example.org")
    seen = {}
    payload = {
        "results": [{"title": "T", "url": "https://e.com", "content": "snip"}],
        "answers": [{"answer": "42", "url": "https://e.com/a"}],
        "infoboxes": [{"infobox": "Box", "content": "about", "id": "https://e.com/i"}],
        "suggestions": ["other query"],
    }

    def fake_fetch(url, **k):
        seen["url"] = url
        return {"status": 200, "html": json.dumps(payload)}

    monkeypatch.setattr(search.fetcher, "fetch", fake_fetch)
    results, _, extras = search._searxng("q", 5, page=3, time_range="week", categories="it")
    assert "pageno=3" in seen["url"] and "time_range=week" in seen["url"] and "categories=it" in seen["url"]
    assert results[0]["snippet"] == "snip"
    assert extras["answers"] == ["42"]
    assert extras["infoboxes"][0]["title"] == "Box"
    assert extras["suggestions"] == ["other query"]


def test_engine_exception_falls_through_to_next(monkeypatch):
    """A transport error on one engine must not kill the whole chain."""
    calls = []

    def fake_run(name, query, limit, *a, **k):
        calls.append(name)
        if name == "duckduckgo":
            raise RuntimeError("curl error (6): Could not resolve host")
        return [{"title": "hit", "url": "u", "snippet": ""}], "ok", {}

    monkeypatch.setattr(search, "_run_engine", fake_run)
    monkeypatch.delenv("NETLENS_SEARXNG_URL", raising=False)
    monkeypatch.delenv("NETLENS_SEARCH_ENGINE", raising=False)
    out = search.search("q")
    assert out and out[0]["title"] == "hit"
    assert calls == ["duckduckgo", "mojeek"]


def test_all_engines_failing_returns_empty_not_raise(monkeypatch):
    def boom(name, query, limit, *a, **k):
        raise RuntimeError("network down")

    monkeypatch.setattr(search, "_run_engine", boom)
    monkeypatch.delenv("NETLENS_SEARXNG_URL", raising=False)
    monkeypatch.delenv("NETLENS_SEARCH_ENGINE", raising=False)
    assert search.search("q") == []


def test_engine_errors_are_recorded_not_swallowed(monkeypatch):
    """Resilience must not hide bugs: a raising engine is reported, not silent."""
    def boom(name, query, limit, *a, **k):
        raise ValueError("contract mismatch")

    monkeypatch.setattr(search, "_run_engine", boom)
    monkeypatch.delenv("NETLENS_SEARXNG_URL", raising=False)
    monkeypatch.delenv("NETLENS_SEARCH_ENGINE", raising=False)
    out = search.search_detailed("q")
    assert out["results"] == []
    assert len(out["attempts"]) == len(search.DEFAULT_ORDER)
    assert all("ValueError" in a["outcome"] for a in out["attempts"])


def test_searxng_parses_json(monkeypatch):
    monkeypatch.setenv("NETLENS_SEARXNG_URL", "https://searx.example.org")
    payload = {"results": [{"title": "SX", "url": "https://ex.com", "content": "sx snippet"}]}
    monkeypatch.setattr(search.fetcher, "fetch", lambda url, **k: {"status": 200, "html": json.dumps(payload)})
    results, outcome, extras = search._searxng("q", 8)
    assert outcome == "ok"
    assert results == [{"title": "SX", "url": "https://ex.com", "snippet": "sx snippet"}]
    assert extras == {}          # no answers/infoboxes in this payload


def test_engine_error_status_yields_no_results(monkeypatch):
    monkeypatch.setattr(search.fetcher, "fetch", lambda url, **k: {"status": 503, "html": "nope"})
    assert search._run_engine("duckduckgo", "q", 8) == ([], "HTTP 503", {})


def _capture_cap(monkeypatch):
    captured = {}

    def fake(name, query, limit, *a, **k):
        captured["cap"] = limit
        return [{"title": "t", "url": "u", "snippet": ""}], "ok", {}

    monkeypatch.setattr(search, "_run_engine", fake)
    monkeypatch.delenv("NETLENS_SEARCH_ENGINE", raising=False)
    monkeypatch.delenv("NETLENS_SEARXNG_URL", raising=False)
    return captured


def test_default_returns_full_page(monkeypatch):
    captured = _capture_cap(monkeypatch)
    search.search("q")  # no limit
    # a search fetches one page of results; return all of it rather than a slice
    assert captured["cap"] == search.SAFETY_MAX_RESULTS >= 10


def test_explicit_limit_is_capped_to_safety_max(monkeypatch):
    captured = _capture_cap(monkeypatch)
    search.search("q", limit=1000)
    assert captured["cap"] == search.SAFETY_MAX_RESULTS


def test_explicit_small_limit_is_respected(monkeypatch):
    captured = _capture_cap(monkeypatch)
    search.search("q", limit=3)
    assert captured["cap"] == 3
