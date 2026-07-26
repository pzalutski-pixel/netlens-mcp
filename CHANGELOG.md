# Changelog

All notable changes to this project are documented here. The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres
to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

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
