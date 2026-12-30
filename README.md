# NetLens

[![npm](https://img.shields.io/npm/v/netlens-mcp.svg)](https://www.npmjs.com/package/netlens-mcp)
[![PyPI](https://img.shields.io/pypi/v/netlens-mcp.svg)](https://pypi.org/project/netlens-mcp/)
[![CI](https://github.com/pzalutski-pixel/netlens-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/pzalutski-pixel/netlens-mcp/actions/workflows/ci.yml)
[![License: Apache 2.0](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10+-blue.svg)](https://www.python.org/downloads/)

An MCP server for **unobstructed web reading**. It fetches any public URL directly
with browser-like headers — past `robots.txt` and naive bot blocks — and returns the
**full page** as clean, ad-stripped Markdown, not a summary. Plus web search that
returns real links. Zero dependencies: pure Python standard library.

## Built for AI Agents

AI agents constantly hit pages their built-in tools can't read. NetLens fixes the
three usual reasons a fetch comes back empty or useless:

| Native web tools | NetLens |
|---|---|
| Honor `robots.txt`, so crawler-disallowed pages return nothing | Reads like the browser you'd open yourself — doesn't consult `robots.txt` |
| Blocked by header/User-Agent bot filters (`403`/`202` to non-browser clients) | Sends real browser headers via the system `curl`; commonly turns `403 → 200` |
| Return a **summary** of the page | Returns the **full** page content as Markdown |
| Leave ads, cookie banners, nav, and related-links chrome in the output | Strips boilerplate locally so only the content reaches your context |

It does **not** try to defeat JavaScript/Cloudflare challenge pages or CAPTCHAs —
that's out of scope by design. When a page is a hard block, the HTTP status is
surfaced honestly rather than faked.

## Installation

**npm (via npx):**

```json
{
  "mcpServers": {
    "netlens": {
      "command": "npx",
      "args": ["-y", "netlens-mcp"]
    }
  }
}
```

**PyPI (via uvx):**

```json
{
  "mcpServers": {
    "netlens": {
      "command": "uvx",
      "args": ["netlens-mcp"]
    }
  }
}
```

Add either to your MCP client config (e.g. `.mcp.json` for Claude Code), then
restart the session so the tools load.

## Tools

### `web_search`

Search the web and return real result links (title, URL, snippet), parsed locally —
**links, not summaries**. Follow up with `web_fetch` to read a result.

| Argument | Type | Description |
|---|---|---|
| `query` | string (required) | The search query |
| `limit` | integer | Optional cap; default returns the full first page (~10) |
| `engine` | string | `auto` (default), `duckduckgo`, `bing`, `mojeek`, `searxng` |
| `page` | integer | Result page, 1-based. SearXNG only |
| `time_range` | string | `day`, `week`, `month`, `year`. SearXNG only |
| `categories` | string | e.g. `it`, `science`, `news`. SearXNG only |

The result reports which engine answered and what happened to any that were
skipped, so falling through to a different backend is visible rather than silent:

```json
{
  "query": "…",
  "engine": "mojeek",
  "results": [ … ],
  "engines_skipped": [ { "engine": "duckduckgo", "outcome": "HTTP 202" } ]
}
```

Outcomes are observations, not conclusions. `HTTP 202`, or
`HTTP 200, 5,396 characters titled "Captcha", no parsable results`, is what the
server sent; whether that is throttling, changed markup or genuinely no matches
cannot be determined from the response. An engine that could not be asked is listed with
the reason, such as a timeout. SearXNG names the upstream engines it could not reach,
and those are passed on. With SearXNG configured, direct `answers`, `infoboxes` and
`suggestions` appear alongside the results; an answer or infobox without any results
counts as a reply.

A search fetches a **single result page** (~10 results), returned in full by default so
nothing at position 9/10 is dropped. There's no deep pagination — if the answer isn't in
the first page, refine the query.

### `web_fetch`

Fetch any public page and return its full content as clean Markdown. Plain text,
Markdown, JSON, XML (feeds and sitemaps included) and similar files are returned
exactly as they are.

| Argument | Type | Description |
|---|---|---|
| `url` | string (required) | URL to fetch (scheme optional; `https` assumed) |
| `mode` | string | `article` (main content only, default), `full` (whole body, every block of links included), `raw` (unconverted HTML), `outline` (heading structure) |
| `section` | string | Return only this heading's content, plus anything nested under it. An exact heading wins over one that merely contains the text |
| `links` | string | `inline` (default) keeps link targets; `none` keeps link text but drops URLs |
| `max_chars` | integer | Optional cap on returned characters (truncates with a note) |

### Reading part of a long page

A large article can be tens of thousands of characters when you want one part of
it. `mode="outline"` returns its shape, and `section` returns just that piece —
on a large encyclopedia article that is 153,000 characters full, 1,000 as an
outline, and 7,400 for the section actually wanted.

```
web_fetch(url=…, mode="outline")      → headings with each section's size
web_fetch(url=…, section="Gameplay")  → that section and its subsections
```

On link-heavy pages the URLs themselves are a large share of the output — around 40%
of a big encyclopedia article — so `links="none"` roughly halves it when you only need
the prose. Links pointing back into the same page are always rendered as plain text.

If a page has no text, or next to none for its size, `web_fetch` says so rather than
returning an empty result as a success:

> _(note: Only 10 characters of readable text were found in 6,856 characters of HTML,
> so the content you asked for is probably not in the response the server sent…)_

It also says so when:

- the server answered with any status other than 200;
- a page was cut at the size limit (`NETLENS_MAX_BYTES`);
- a `<meta http-equiv="refresh">` sends browsers on to another address, which is named
  but not followed;
- `article` mode left out a sizeable amount of text in other articles or in blocks of
  links, which `mode="full"` returns.

**Workflow:** `web_search` to find pages, then `web_fetch` to read them.

## Search engines

Search is a pluggable, selectable registry. In `auto` mode NetLens tries engines in
order and returns the first with results, so a rate-limit/challenge page on one
falls through to the next.

| Engine | Notes |
|---|---|
| `duckduckgo` | Default; `html.duckduckgo.com` endpoint |
| `bing` | Automatic fallback |
| `mojeek` | Independent index; automatic fallback |
| `searxng` | Self-hosted/public SearXNG JSON API — set `NETLENS_SEARXNG_URL` |

Pick per call with the `engine` argument, or set a default with
`NETLENS_SEARCH_ENGINE`.

## Configuration

| Environment Variable | Default | Description |
|---|---|---|
| `NETLENS_ALLOW_PRIVATE_HOSTS` | — | Private addresses that may be fetched; see [below](#private-addresses) |
| `NETLENS_SEARCH_ENGINE` | `auto` | Default search backend |
| `NETLENS_SEARXNG_URL` | — | SearXNG base URL, e.g. `http://192.168.1.10:8888` |
| `NETLENS_SEARXNG_TIMEOUT` | `8` | Seconds before an unreachable SearXNG is skipped |
| `NETLENS_USER_AGENT` | Chrome UA | Override the request User-Agent |
| `NETLENS_MAX_BYTES` | `10485760` | Cap on a single response; the download stops there. `0` removes the cap |
| `NETLENS_CACHE_TTL` | `300` | Seconds to reuse a fetched page; `0` disables caching |
| `NETLENS_HOST_DELAY` | `0.5` | Minimum seconds between requests to the same host |
| `NETLENS_REQUEST_TIMEOUT` | `120` | Ceiling on a single tool call |

The standard `http_proxy`, `https_proxy`, `all_proxy` and `no_proxy` variables are
honoured.

### Private addresses

NetLens fetches public internet addresses only. A URL can come from a page the agent
has just read, and without this rule that page could send it to your router, a
development server or a cloud metadata endpoint. Loopback, private, link-local and
other special-purpose addresses are refused, for the URL itself and for every
redirect, and the connection goes only to the addresses that were checked.

To let it read something local, list it in `NETLENS_ALLOW_PRIVATE_HOSTS`, separated
by commas:

```json
{
  "mcpServers": {
    "netlens": {
      "command": "uvx",
      "args": ["netlens-mcp"],
      "env": { "NETLENS_ALLOW_PRIVATE_HOSTS": "localhost:3000, 192.168.1.20" }
    }
  }
}
```

| Entry | Allows |
|---|---|
| `localhost:3000` | That host name, on that port |
| `wiki.lan` | That exact host name, on any port |
| `192.168.1.20`, `192.168.1.20:8080`, `[::1]:8080` | That address, however it is named |
| `10.0.0.0/8` | Every address in the range |
| `*` | Everything, which turns the protection off |

An entry that is not understood allows nothing, and the refusal message names it.

The rule has two exceptions:

- **SearXNG.** The host in `NETLENS_SEARXNG_URL` may be private without being listed,
  for searches only. `web_fetch` cannot reach it unless it is listed.
- **Proxies.** When a proxy is configured for a URL, the proxy resolves the name and
  connects. Names that resolve to a private address here are still refused, but what
  the proxy itself can reach is up to the proxy.

### Self-hosted SearXNG

Point `NETLENS_SEARXNG_URL` at an instance with the JSON API enabled (`search.formats`
must include `json` in its `settings.yml`). It is then tried **first** in `auto` mode,
which removes the HTML scraping — and the rate limiting that comes with it — from the
common path.

Because it is tried first, it must fail fast when the box is off: the connect timeout
is bounded separately so an unreachable instance is skipped in a few seconds rather
than stalling every search, and the skip is reported in the result.

## How it works

- **Direct fetch.** Requests go straight to the target site via the system `curl`
  (better TLS/HTTP-2/compression, so it looks like a real browser), falling back to
  `urllib`. No third-party proxy or reader is involved.
- **Checked destinations.** Each URL and each redirect is resolved once, checked, and
  connected to at the checked address.
- **Local conversion.** HTML → Markdown happens in-process with a hand-rolled
  `html.parser` converter — headings, lists, quotes, links (relative URLs resolved
  against the final address or `<base href>`), code blocks with their whitespace intact,
  and GFM tables with colspan/rowspan. End tags that HTML lets authors omit are implied,
  as in a browser.
- **Exponents and formulas stay readable.** `10<sup>6</sup>` becomes `10^6`, not `106`.
  A MathML formula comes back as its TeX source when the page carries it, and otherwise
  on one line, as in `x=(−b±√(b^2−4ac))/(2a)`.
- **Content selection, not deletion.** In `article` mode NetLens picks the page's main
  content region: the HTML5 landmark (`<main>` / `<article>` / `[role=main]`) when one
  exists. Several articles that belong together, such as the posts of a thread, are
  returned together. A page without a landmark is returned whole, except for its
  page-level `<header>`, `<nav>`, `<aside>` and `<footer>`, which stay when they hold
  most of the text; when it is mostly links, the part with the most prose is preferred.
  Because it *selects* a winner rather than deleting anything that matches a name
  pattern, extraction cannot silently return an empty page. Nothing inspects CSS class
  or id names to decide what is content.
- **Pruning by measurement.** Within that region, blocks that are overwhelmingly
  link anchors (navboxes, tag clouds, "more from this site" grids) are dropped
  based on their link density. `full` mode keeps them.
- **Never returned.** Non-rendering elements (`<script>`, `<style>`, …), explicitly
  hidden elements, and third-party ad-network slots (identified by vendor names like
  `adsbygoogle`, which cannot collide with real prose) are removed in every mode but
  `raw`.
- **Response charset** is honored, from a byte order mark, `Content-Type`, `<meta>` or
  the XML declaration, and labels mean what they mean to browsers, so non-UTF-8 pages
  don't come back garbled.
- **Nothing runs from the current folder.** MCP clients start servers in the project
  folder. `curl` is taken only from absolute folders on `PATH`, and the npm launcher finds
  Python the same way, so files lying in a project are not run in their place.

## Usage from the CLI

The server is also a plain script — handy for testing before a client loads it:

```sh
python -m netlens_mcp.server search "http caching best practices"
python -m netlens_mcp.server fetch  https://example.com/article
python -m netlens_mcp.server full   https://example.com   # whole body, all links
python -m netlens_mcp.server raw    https://example.com   # unconverted HTML
python -m netlens_mcp.server outline https://example.com  # headings and sizes
```

`python -m netlens_mcp` runs the stdio MCP server; `python -m netlens_mcp.server
<cmd>` runs the CLI.

## Development

```sh
pip install -e ".[dev]"
python -m pytest           # run the test suite (no internet needed)
python tests/smoke_mcp.py  # drive the server over stdio, as a client does
ruff check .               # lint
```

## Requirements

- Python 3.10+ (and the system `curl`, which ships with modern Windows/macOS/Linux;
  falls back to `urllib` if absent)

## License

Apache License 2.0 — see [LICENSE](LICENSE) and [NOTICE](NOTICE).

<!-- mcp-name: io.github.pzalutski-pixel/netlens -->

