"""Web search via HTML search endpoints, fetched directly through our own
bot-bypassing fetcher. Returns real result links (and snippets) parsed locally —
NOT summarized. Pair with web_fetch to read the full page content.

Engines are pluggable and selectable:

* ``auto`` (default) tries each engine in DEFAULT_ORDER and returns the first
  that yields results, or a direct answer — so a rate-limit/challenge page on one falls through to
  the next.
* A specific engine can be forced by name (``duckduckgo``, ``bing``, ``mojeek``,
  ``searxng``), via the web_search ``engine`` argument or the
  ``NETLENS_SEARCH_ENGINE`` environment variable. An unknown name is an error.
* ``searxng`` targets a self-hosted/public SearXNG JSON endpoint set via
  ``NETLENS_SEARXNG_URL`` (e.g. https://searx.example.org); when configured it is
  also tried first in ``auto`` mode.

Adding an engine is a small, local change: write a ``_parse_<engine>`` and a URL
builder, then register it in ENGINES.
"""

import base64
import json
import os
import re
import urllib.parse
from html import unescape

from netlens_mcp import fetcher, guard

DDG_HTML = "https://html.duckduckgo.com/html/"
BING_HTML = "https://www.bing.com/search"
MOJEEK_HTML = "https://www.mojeek.com/search"

# Mojeek before Bing: Mojeek returns real URLs in simple markup, while Bing wraps
# every result in a base64 redirect that's more fragile to decode.
DEFAULT_ORDER = ("duckduckgo", "mojeek", "bing")

# A single fetch returns one result page (~10 results). By default we return the
# whole page rather than an arbitrary slice, so a result at position 9/10 isn't
# silently dropped; SAFETY_MAX bounds a pathologically long page. There is no deep
# pagination — the HTML endpoints don't page reliably via GET (DDG/Bing repeat
# page 1), so beyond the first page the right move is to refine the query.
SAFETY_MAX_RESULTS = 25


def _strip_tags(s: str) -> str:
    return unescape(re.sub(r"<[^>]+>", "", s)).strip()


def _describe(res: dict) -> str:
    """What a reply that held no results looked like, in measurable terms.

    The page's own title usually says what it is — "Captcha", or the query on a
    genuine results page — without this code having to guess.
    """
    html = res.get("html") or ""
    # Only the start is searched: a title sits there, and the pattern is slow on a
    # long page full of unclosed ones.
    m = re.search(r"<title[^>]*>(.*?)</title>", html[:20_000], re.I | re.S)
    title = re.sub(r"\s+", " ", _strip_tags(m.group(1)))[:100] if m else ""
    return f"HTTP {res.get('status')}, {len(html):,} characters" + (f' titled "{title}"' if title else "")


def _q(query: str) -> str:
    return urllib.parse.urlencode({"q": query})


# --- DuckDuckGo (html.duckduckgo.com/html) ---------------------------------

def _ddg_real_url(href: str) -> str:
    """DuckDuckGo wraps results as //duckduckgo.com/l/?uddg=<encoded real url>."""
    if "uddg=" in href:
        encoded = href.split("uddg=", 1)[1].split("&", 1)[0]
        return urllib.parse.unquote(encoded)
    if href.startswith("//"):
        return "https:" + href
    return href


def _parse_ddg(html: str, limit: int) -> list[dict]:
    results: list[dict] = []
    links = list(re.finditer(r'<a[^>]*class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>', html, re.S))
    ends = [m.start() for m in links[1:]] + [len(html)]
    for m, end in zip(links[:limit], ends):
        # Not every result has a snippet, so it is looked for before the next result.
        snip = re.search(r'<a[^>]*class="result__snippet"[^>]*>(.*?)</a>', html[m.end():end], re.S)
        results.append({
            "title": _strip_tags(m.group(2)),
            "url": _ddg_real_url(unescape(m.group(1))),
            "snippet": _strip_tags(snip.group(1)) if snip else "",
        })
    return results


# --- Bing (www.bing.com/search) --------------------------------------------

def _bing_real_url(href: str) -> str:
    """Bing wraps results as /ck/a?...&u=a1<base64url-of-real-url>&ntb=1."""
    m = re.search(r"[?&]u=a1([^&]+)", href)
    if not m:
        return href
    token = m.group(1)
    token += "=" * (-len(token) % 4)  # restore base64 padding
    try:
        return base64.urlsafe_b64decode(token).decode("utf-8", "replace")
    except (ValueError, TypeError):
        return href


def _parse_bing(html: str, limit: int) -> list[dict]:
    results: list[dict] = []
    for block in re.finditer(r"<li[^>]*\bb_algo\b[^>]*>(.*?)</li>", html, re.S):
        chunk = block.group(1)
        link = re.search(r'<h2[^>]*>.*?<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>', chunk, re.S)
        if not link:
            continue
        snip = re.search(r"<p[^>]*>(.*?)</p>", chunk, re.S)
        results.append({
            "title": _strip_tags(link.group(2)),
            "url": _bing_real_url(unescape(link.group(1))),
            "snippet": _strip_tags(snip.group(1)) if snip else "",
        })
        if len(results) >= limit:
            break
    return results[:limit]


# --- Mojeek (www.mojeek.com/search) ----------------------------------------

def _parse_mojeek(html: str, limit: int) -> list[dict]:
    results: list[dict] = []
    for block in re.finditer(r"<li[^>]*>(.*?)</li>", html, re.S):
        chunk = block.group(1)
        link = re.search(r'<h2[^>]*>\s*<a[^>]+href="(https?://[^"]+)"[^>]*>(.*?)</a>', chunk, re.S)
        if not link:
            continue
        snip = (re.search(r'<p[^>]*class="[^"]*\bs\b[^"]*"[^>]*>(.*?)</p>', chunk, re.S)
                or re.search(r"<p[^>]*>(.*?)</p>", chunk, re.S))
        results.append({
            "title": _strip_tags(link.group(2)),
            "url": unescape(link.group(1)),
            "snippet": _strip_tags(snip.group(1)) if snip else "",
        })
        if len(results) >= limit:
            break
    return results[:limit]


# (build_url(query) -> url, parse(html, limit) -> results)
ENGINES = {
    "duckduckgo": (lambda q: DDG_HTML + "?" + _q(q), _parse_ddg),
    "bing": (lambda q: BING_HTML + "?" + _q(q), _parse_bing),
    "mojeek": (lambda q: MOJEEK_HTML + "?" + _q(q), _parse_mojeek),
}


ENGINE_NAMES = ("auto", *ENGINES, "searxng")


def _searxng_payload(res: dict) -> dict | None:
    """The reply as SearXNG's JSON object, or None when it is something else."""
    try:
        data = json.loads(res.get("html") or "")
    except (ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def _unresponsive(data: dict) -> str:
    """The upstream engines SearXNG could not use, with the reasons it gives."""
    named = []
    for entry in data.get("unresponsive_engines") or []:
        parts = entry if isinstance(entry, (list, tuple)) else [entry]
        named.append(": ".join(str(p) for p in parts if p))
    return "; ".join(named)


def _searxng(query: str, limit: int, page: int = 1, time_range: str | None = None,
             categories: str | None = None) -> tuple[list[dict], str, dict]:
    """Query a SearXNG JSON endpoint (URL from NETLENS_SEARXNG_URL).

    Returns (results, outcome, extras). `extras` carries the direct answers,
    infoboxes and suggestions SearXNG assembles from its upstreams — material a
    scraped results page does not expose, and which often answers the question
    outright. An answer or infobox is a reply even when there are no results.

    A self-hosted instance is usually on the local network, where "unreachable"
    means the box is off rather than the internet being slow. It is tried first in
    auto mode, so it must fail fast: a long timeout here delays every search.
    Tune with NETLENS_SEARXNG_TIMEOUT (seconds).
    """
    base = os.environ.get("NETLENS_SEARXNG_URL")
    if not base:
        return [], "not configured (NETLENS_SEARXNG_URL is not set)", {}
    try:
        timeout = max(1, int(os.environ.get("NETLENS_SEARXNG_TIMEOUT", "8")))
    except ValueError:
        timeout = 8

    params = {"q": query, "format": "json"}
    if page and page > 1:
        params["pageno"] = str(page)
    if time_range:
        params["time_range"] = time_range
    if categories:
        params["categories"] = categories

    url = base.rstrip("/") + "/search?" + urllib.parse.urlencode(params)
    # The operator chose this address, and it is usually a private one.
    # An empty reply is often a moment's trouble upstream, so only one with results
    # is worth repeating from the cache.
    try:
        res = fetcher.fetch(url, timeout=timeout, connect_timeout=min(3, timeout), trusted=True,
                            cacheable=lambda r: bool((_searxng_payload(r) or {}).get("results")))
    except (fetcher.TransportError, guard.BlockedAddress, guard.UnresolvedHost) as e:
        # The full message names the address, which is the operator's business.
        return [], f"error: {e.reason}", {}
    except ValueError:
        return [], "error: NETLENS_SEARXNG_URL, or what it redirects to, is not a usable http(s) URL", {}
    if res.get("status") != 200:
        return [], f"HTTP {res.get('status')}", {}
    data = _searxng_payload(res)
    if data is None:
        return [], (f"{_describe(res)}, not JSON (SearXNG serves JSON only when "
                    f"search.formats in its settings.yml includes json)"), {}

    results = [
        {"title": r.get("title", ""), "url": r.get("url", ""), "snippet": r.get("content", "")}
        for r in (data.get("results") or [])[:limit]
    ]
    extras: dict = {}
    answers = [a.get("answer") for a in data.get("answers") or [] if isinstance(a, dict) and a.get("answer")]
    if answers:
        extras["answers"] = answers
    if data.get("infoboxes"):
        extras["infoboxes"] = [
            {"title": b.get("infobox", ""), "content": b.get("content", ""), "url": b.get("id", "")}
            for b in data["infoboxes"][:3]
        ]
    if data.get("suggestions"):
        extras["suggestions"] = data["suggestions"][:8]
    if results or "answers" in extras or "infoboxes" in extras:
        return results, "ok", extras
    down = _unresponsive(data)
    return [], "no results" + (f" (unresponsive upstreams: {down})" if down else ""), extras


def _run_engine(name: str, query: str, limit: int, page: int = 1,
                time_range: str | None = None,
                categories: str | None = None) -> tuple[list[dict], str, dict]:
    """Run one engine. Returns (results, outcome, extras).

    `outcome` records what was observed, not what it means: an HTTP status, or
    the size and title of a page that held nothing parsable. Whether that is
    throttling, a markup change or a genuine absence of matches is not knowable
    from here.
    """
    if name == "searxng":
        return _searxng(query, limit, page, time_range, categories)

    # The scraped engines expose one page of results and no filtering that can be
    # relied on. Saying so beats accepting the argument and ignoring it.
    unsupported = [n for n, v in (("page", page > 1), ("time_range", time_range),
                                  ("categories", categories)) if v]
    if unsupported:
        return [], f"does not support {', '.join(unsupported)} (SearXNG only)", {}

    build, parse = ENGINES[name]
    # A page without results may be a challenge or a throttling notice served with
    # status 200. Caching it would keep the engine silent after it has recovered.
    res = fetcher.fetch(build(query), cacheable=lambda r: bool(parse(r.get("html") or "", limit)))
    status = res.get("status")
    # Only 200 delivers the resource. A GET answered with another 2xx — 202 in
    # particular — is not the results page but the server saying something else,
    # and throttling is commonly served that way. Parsing it is pointless.
    if status is not None and status != 200:
        return [], f"HTTP {status}", {}

    results = parse(res.get("html") or "", limit)
    if results:
        return results, "ok", {}
    return [], f"{_describe(res)}, no parsable results", {}


def _resolve_order(engine: str | None) -> tuple[str, ...]:
    name = (engine or os.environ.get("NETLENS_SEARCH_ENGINE") or "auto").strip().lower()
    if name not in ENGINE_NAMES:
        source = "" if engine else " in NETLENS_SEARCH_ENGINE"
        raise ValueError(f"Unknown search engine {name!r}{source}. Valid: {', '.join(ENGINE_NAMES)}")
    if name != "auto":
        return (name,)
    # SearXNG first if configured, then the chain.
    if os.environ.get("NETLENS_SEARXNG_URL"):
        return ("searxng", *DEFAULT_ORDER)
    return DEFAULT_ORDER


def search_detailed(query: str, limit: int | None = None, engine: str | None = None,
                    page: int = 1, time_range: str | None = None,
                    categories: str | None = None) -> dict:
    """Search and report how the attempt went, not just the results.

    Returns {results, engine, attempts}. `attempts` records every engine tried and
    what happened to it, so moving to the next engine is never an invisible
    decision: a caller that got results from the third engine can see that the
    first was throttled and pin a different one if that matters to them.
    """
    cap = min(limit, SAFETY_MAX_RESULTS) if (limit and limit > 0) else SAFETY_MAX_RESULTS
    attempts: list[dict] = []

    for name in _resolve_order(engine):
        try:
            results, outcome, extras = _run_engine(name, query, cap, page, time_range, categories)
        except Exception as e:
            # A failure on one engine must not abandon the chain — that is the whole
            # point of having one. But swallowing it entirely would hide a genuine
            # bug behind an innocent-looking "no results", so it is recorded. The URL of a
            # scraped engine is no secret; SearXNG reports its own failures.
            detail = f": {e}" if name != "searxng" else ""
            attempts.append({"engine": name, "outcome": f"error: {type(e).__name__}{detail}"})
            continue
        attempts.append({"engine": name, "outcome": outcome})
        if results or outcome == "ok":     # "ok" without results is a direct answer
            return {"results": results, "engine": name, "attempts": attempts, "extras": extras}

    return {"results": [], "engine": None, "attempts": attempts, "extras": {}}


def search(query: str, limit: int | None = None, engine: str | None = None) -> list[dict]:
    """Search the web and return [{title, url, snippet}]."""
    return search_detailed(query, limit, engine)["results"]
