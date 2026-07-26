# Changelog

All notable changes to this project are documented here. The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres
to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- `NETLENS_SEARXNG_TIMEOUT` (default 8s) and a separate connect timeout for the
  SearXNG backend. It is tried first in `auto` mode, so an unreachable instance
  would otherwise stall every search: a black-holed address previously burned the
  full 30s request timeout before another engine was tried, and now fails in
  roughly three seconds with the skip reported.
- `fetcher.fetch` accepts `connect_timeout`, bounding how long an unreachable host
  may stall independently of the overall request timeout.

## [0.2.2] - 2026-07-26

### Changed
- **`web_search` reports which engine answered.** The result is now an object —
  `query`, `engine`, `results`, and `engines_skipped` when any were — rather than
  a bare array. Falling through to another engine was previously invisible, so a
  throttled or broken default backend could go unnoticed indefinitely while the
  chain quietly absorbed it. Outcomes are recorded as observations (`HTTP 202`,
  `served a full page with no parsable results`) rather than conclusions, because
  whether that is throttling, a markup change or a genuine absence of matches
  cannot be determined from the response.

### Fixed
- A search engine answering with a status other than 200 was parsed as though it
  were a results page. Only 200 delivers the resource; throttling in particular is
  commonly served as a 202 carrying a full-looking page.
- Engine exceptions were caught and the chain continued silently, which is right
  for resilience but hid genuine faults behind an innocent "no results". Failures
  are now recorded and surfaced.
- A `tools/call` missing a required argument raised a bare `KeyError`, so callers
  received `{"error": "'url'"}`. Missing arguments are invalid params and now
  return `-32602` naming the argument.

## [0.2.1] - 2026-07-26

### Fixed
- **Relative links were not resolved.** Only `//host` and `/path` forms were
  handled, so a bare reference like `item?id=42` or `../up` was emitted unchanged
  and could not be followed. Resolution now uses RFC 3986 semantics against the
  page URL, including its directory.
- **Non-HTML responses were run through the HTML parser**, so a PDF, image or
  archive URL returned pages of binary noise that looked like a result. The
  payload type is now taken from the response's `Content-Type` (falling back to
  its leading bytes) and reported plainly instead.
- `javascript:`, `data:`, `blob:` and `about:` hrefs are click handlers or inline
  payloads rather than destinations, and are now rendered as plain text. On one
  discussion thread this removed 119 unusable link targets.
- **Requests were handled one at a time**, so a single slow fetch stalled every
  other call, including pings. Requests are now dispatched concurrently, with
  only the response write serialised.
- The near-empty-page notice asserted a single cause ("rendered client-side by
  JavaScript") when a bot-verification wall, consent interstitial or login page
  produces the same signature. It now reports the measurement and lists the
  possibilities rather than diagnosing one.

### Added
- Cookies are kept across a redirect chain, so sites that bounce through a
  cookie-setting interstitial reach the real page.
- A search engine that serves a full results page yielding nothing parsable is
  now reported as a likely parser breakage rather than silently looking like a
  query with no matches. These parsers read markup nobody controls and will break
  eventually; the aim is that it is visible when they do.
- `NETLENS_USER_AGENT` overrides the request User-Agent. A User-Agent names a
  specific browser build and cannot be made self-maintaining, so the default is
  kept current and this allows overriding it without waiting for a release.

## [0.2.0] - 2026-07-26

Initial release.

### Added
- **`web_fetch`** — fetch any URL directly with browser-like headers (past
  `robots.txt` and header-based bot filters) and return the **full page** as clean
  Markdown, not a summary. Requests go straight to the target site; conversion
  happens locally with no third-party proxy or reader. Modes: `article` (main
  content region, default), `full` (whole body), `raw` (unconverted HTML), plus an
  optional `max_chars` cap.
- **Content selection rather than deletion.** The main region is the HTML5
  landmark (`<main>` / `<article>` / `[role=main]`) when present, otherwise the
  subtree holding the most prose relative to its link density. Because a winner is
  always selected, extraction cannot return an empty result for a page that has
  text, and no CSS class or id name is consulted to decide what counts as content.
- **Pruning by measurement.** Navigation rails inside the selected region are
  dropped by measured link density. Non-rendering elements, explicitly hidden
  elements, and third-party ad-network slots (identified by vendor names) are
  removed outright.
- **Visibility filtering.** Content an element hides from itself is excluded:
  `display:none`, `visibility:hidden`/`collapse`, `content-visibility:hidden`,
  `opacity:0`, `font-size:0`, clip and clip-path insets, collapsed boxes with
  clipped overflow, off-screen positioning, `[hidden]` and `aria-hidden`. Judged
  from inline declarations and geometry rather than class names, so the standard
  screen-reader-only idiom is caught without guessing at CSS naming.
  `hidden="until-found"` is kept — it marks findable content, not chrome.
- **Reported extraction failure.** When a page carries real markup but almost no
  readable text — the signature of a client-rendered shell — the result says so
  instead of returning an empty string with a success status, which an agent
  cannot distinguish from a genuinely empty page.
- **`links` option on `web_fetch`.** `inline` (default) keeps Markdown link
  targets; `none` keeps link text and drops the URLs, which removes a large share
  of the output on link-heavy pages (42% on a large encyclopedia article). Links
  pointing back into the page being read are always emitted as plain text, since
  a table of contents is navigation the reader cannot use.
- **`web_search`** — real result links (title, URL, snippet), not summaries, from
  a selectable engine registry: DuckDuckGo, Mojeek, Bing, and optional self-hosted
  SearXNG. Engines fall through on failure or empty results, so one engine being
  unreachable does not fail the search.
- GFM table rendering with colspan/rowspan support, relative links resolved to
  absolute, and response charset honored so non-UTF-8 pages are not garbled.
- Extraction statistics (`text_chars`, `page_text_chars`, `selected`) so callers
  can detect a poor extraction rather than trusting it blindly.
- Zero runtime dependencies — Python standard library only. Speaks JSON-RPC 2.0
  over stdio per the MCP specification (2025-06-18), with protocol version
  negotiation.
- Distribution via PyPI (`uvx netlens-mcp`) and npm (`npx netlens-mcp`).

### Known limitations
- JavaScript/Cloudflare challenge pages and CAPTCHAs are out of scope by design;
  the HTTP status is surfaced honestly rather than faked.
- Pages that ship no server-rendered content return only their shell.
- Share and related-link widgets inside the content region are kept. Removing them
  would require matching class names, which risks discarding real content.
