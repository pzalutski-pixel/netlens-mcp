# Changelog

All notable changes to this project are documented here. The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres
to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.3.1] - 2026-12-30

### Security
- **Files in the folder the server was started from could run.** MCP clients start
  servers in the project folder. The npm launcher ran a `json.py` found there in place of
  Python's own module, and on Windows a `python3.cmd`; on Windows a `curl.cmd` or
  `curl.exe` there could also run on the first fetch. Opening an untrusted project was
  enough. An innocent file with such a name, a `queue.py` for example, kept the server
  from starting. Python and `curl` are now taken only from absolute folders on `PATH`,
  and nothing is imported from the current folder. All earlier versions are affected, on
  npm; with `uvx` or `pip` only the `curl` part applies.

### Changed
- **`mode="full"` returns the whole page.** It used to drop blocks of links, although it
  was described as keeping everything. Only hidden elements and ad slots are left out.
- **Article mode says what it left out.** A short note gives the size of other articles
  and blocks of links that were not returned, when there was a good deal of them.
- Every status other than 200 is reported. A `202`, which bot challenges are often served
  with, used to go unmentioned.
- Feeds, sitemaps and other XML are returned as they are. The HTML converter dropped the
  title of every feed item and all CDATA text.
- Stopping the npm launcher with a signal stops the server too.

### Fixed
- **Exponents were joined to the number before them.** `10<sup>6</sup>` came back as
  `106`, and formulas lost their fractions and roots. They now read `10^6` and
  `x=(−b±√(b^2−4ac))/(2a)`, or as TeX when the page carries the source.
- **Only one post of a thread was returned** when each was an `<article>` of its own.
- **Quoted text read as the author's.** Only the first line of a quote was marked, and
  that line was usually empty. Every line is marked now.
- Pages without any text looked like a success when they were small: an app shell, a
  challenge page, an empty response. They say so now, and a `<meta refresh>` page names
  where it leads.
- On pages without `<main>` or `<article>`, the site's header, sidebar and footer were
  returned with the content.
- Table captions were lost, with the units they often give. Terms and definitions ran
  together, list text was separated from its bullet, and numbered lists ignored `start`
  and `value`.
- **Pages in older character sets were garbled.** Curly quotes and euro signs were lost
  on pages labelled `iso-8859-1`, and some characters on `gb2312`, `shift_jis` and
  `euc-kr` pages. Labels now mean what they mean to browsers, a byte order mark wins over
  a label, and an XML declaration is read.
- A DuckDuckGo result without a snippet was given the snippet of the next one.
- Mojeek links with several parameters contained `&amp;` and did not work.
- A direct answer from SearXNG was thrown away when there were no results with it.
- A search engine that could not be asked is listed with the reason, not just
  `TransportError`.
- The password of a proxy could appear in an error message.

## [0.3.0] - 2026-12-30

### Security
- **`web_fetch` could be used to reach private addresses.** It requested any URL it
  was given and followed redirects anywhere, so text on a hostile page could steer an
  agent into reading a router, a local development server or a cloud metadata
  endpoint. Loopback, private, link-local and other special-purpose addresses are now
  refused, for the URL and for every redirect, and connections go only to the
  addresses that were checked. All earlier versions are affected, on npm and PyPI.

### Changed
- **Private and local addresses are blocked by default.** If you use `web_fetch` on
  something like `localhost:3000` or a machine on your network, list it in the new
  `NETLENS_ALLOW_PRIVATE_HOSTS` setting: host names, addresses and ranges, with an
  optional port. The SearXNG instance in `NETLENS_SEARXNG_URL` keeps working for
  searches without being listed.
- An unknown `engine`, `mode` or other choice is reported as invalid. An unknown
  engine used to fall back to `auto` and an unknown mode to `full`, without a word.
- Search outcomes for a page without results give its status, size and own title,
  such as `HTTP 200, 5,396 characters titled "Captcha", no parsable results`.
- Requests that time out are not retried. The retry list named them in a form that
  never matched, and a retry would double how long a dead host stalls the caller.
- The user's `.curlrc` is not read, because it could turn redirect following back on.
- The command line runs the same code as the tools, and gains `outline`.

### Fixed
- **Empty search replies were cached for five minutes**, so an engine that had
  recovered kept returning nothing. Only replies with results are cached now. (#1)
- **"No results" hid the reason.** A SearXNG error status, a reply that was not JSON,
  a missing `NETLENS_SEARXNG_URL` and unresponsive upstream engines are each reported
  as what they are. (#1)
- **A malformed message ended the server.** Anything that is not a proper request is
  answered with the matching JSON-RPC error, and batches are accepted, which protocol
  revision 2025-03-26 requires.
- **Part of a page could vanish.** A hidden element containing an unclosed `<p>` or
  `<li>`, which HTML allows, took the rest of the page with it.
- Pages with around a thousand unclosed tags failed with a recursion error.
- **A small hostile page could tie up the server or exhaust its memory**, for example
  with an enormous `colspan` or a long run of unclosed `<title>` tags. Conversion time
  and output now stay in proportion to the page.
- Text at the very end of a page was lost if it contained an `&`, as in "AT&T".
- **Code lost its indentation** when it was less than four spaces, and had links and
  emphasis written into it. Code blocks are now returned exactly as written.
- Plain text, JSON, CSV and similar files had their lines joined and anything in angle
  brackets removed. They are returned as they are.
- Comments in code blocks were listed as headings and cut sections short, and asking
  for a section whose name appears in the page title returned the whole page.
- Relative links resolved against the address before a redirect, and ignored
  `<base href>`.
- `[]` and `{}` in a URL were expanded by `curl` into several requests.
- **`NETLENS_MAX_BYTES` did not limit memory.** The whole response was read before it
  was trimmed. The download now stops at the limit, and the result says the page was
  cut, which was never reported before.
- Enough slow fetches at once kept the server from reading further messages, pings and
  cancellations included.
- Without `curl`, a 4xx or 5xx response raised an error instead of returning the page
  with a warning.
- Browser cache files committed by accident are gone from the repository and the PyPI
  source package.

## [0.2.3] - 2026-07-26

### Added
- **Read part of a long page.** `mode="outline"` returns a page's heading
  structure with each section's size, and `section` returns one heading's content
  plus anything nested under it. A large encyclopedia article is 153,000
  characters in full, 1,000 as an outline, and 7,400 for the section wanted.
- **Search filtering and pagination**: `page`, `time_range` and `categories`.
  These are SearXNG capabilities; a scraped engine that cannot honour them says so
  rather than accepting the argument and ignoring it.
- **Direct answers surfaced.** SearXNG's `answers`, `infoboxes` and `suggestions`
  were parsed and discarded, though an answer often resolves a question without
  reading anything further.
- Response caching (`NETLENS_CACHE_TTL`, default 300s), which matters now that a
  caller can outline a page and then ask for one section of it. Only successful
  responses are cached — caching a rate-limit page as the document would be worse
  than not caching.
- Per-host request spacing (`NETLENS_HOST_DELAY`, default 0.5s). Nobody imposed
  this; hammering a host is how a reader gets itself blocked.
- Retry of transient transport failures. Failures that cannot change on a retry,
  such as a name that does not resolve, are not retried.
- `notifications/cancelled` is honoured: the work stops and, as the specification
  requires, no response is sent. Cancellations that race a completed request, or
  name an unknown id, are ignored rather than treated as errors.
- Progress notifications for tool calls, sent only when the client opts in with a
  `progressToken`.
- `NETLENS_SEARXNG_TIMEOUT` (default 8s) and a separate connect timeout. SearXNG
  is tried first in `auto` mode, so an unreachable instance would otherwise stall
  every search: a black-holed address burned the full 30s request timeout before
  another engine was tried, and now fails in about three seconds with the skip
  reported.
- `NETLENS_REQUEST_TIMEOUT` (default 120s) bounds a single tool call, so a server
  that accepts a connection and never answers cannot hold a request indefinitely.

### Fixed
- **Tables used for page layout produced unreadable output.** A table nested
  inside another had its cell contents rendered as Markdown and then escaped,
  giving rows of escaped pipes wrapping more escaped pipes. Listing pages were
  affected differently: a story list rendered as a grid, one row per item. A table
  is treated as data only when its structure says so — nothing nested inside it,
  at least two rows and columns, and either header cells or full rows. Measured
  across real pages before choosing the rule: data tables carried two to seven
  header cells and no empty cells, while item lists had no headers and 40–57%
  empty. Everything else renders inline. A discussion thread and a listing page
  now read as prose with no escaped pipes, while an encyclopedia article keeps
  all 51 of its real table rows.
- **Response size was unbounded.** The cap existed as an argument and was never
  passed, so one large or hostile payload was downloaded and parsed in full. Reads
  are now capped (`NETLENS_MAX_BYTES`, default 10MB) and report truncation.
- A timed-out request reported `Internal error:` with no message on Python 3.10,
  because `asyncio.wait_for` raises `asyncio.TimeoutError`, which is a different
  class from the builtin before 3.11.

### Changed
- `fetcher.fetch` accepts `connect_timeout`, bounding how long an unreachable host
  may stall independently of the overall request timeout.
- CI runs the server end to end over stdio on every platform, not just the unit
  suite. Every defect that reached a release so far was invisible to unit tests
  and obvious the moment the tool was run.
- The GitHub release no longer depends on the MCP registry publish, which once
  left a release uncreated after a transient registry outage; the registry step
  retries with backoff instead.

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
