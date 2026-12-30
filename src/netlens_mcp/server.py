"""netlens-mcp: MCP server for unobstructed web reading.

Searches the web and fetches any URL directly with browser-like headers (to get
past naive bot filters), returning FULL page content as clean Markdown — not a
summary. Conversion happens locally; no third-party proxy or reader. Speaks
JSON-RPC 2.0 over stdio per the MCP spec (2025-06-18), zero-dependency (stdlib
only). Only public internet addresses are fetched; see guard.py. Also runnable as
a CLI:

    python -m netlens_mcp.server search  "http caching best practices"
    python -m netlens_mcp.server fetch   https://example.com/article
    python -m netlens_mcp.server full    https://example.com   # whole body, keep chrome
    python -m netlens_mcp.server raw     https://example.com   # unconverted HTML
    python -m netlens_mcp.server outline https://example.com   # headings and sizes
"""

import sys

if __name__ == "__main__" and not getattr(sys.flags, "safe_path", sys.flags.isolated):
    del sys.path[0]                    # the current folder; see __main__.py

import asyncio
import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from netlens_mcp import __version__, convert, fetcher, search

# Protocol revisions we implement, newest first. We negotiate against these: if
# the client asks for one we support we echo it, otherwise we return our latest.
SUPPORTED_PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
LATEST_PROTOCOL_VERSION = SUPPORTED_PROTOCOL_VERSIONS[0]

SERVER_INSTRUCTIONS = (
    "Read web pages that Anthropic's native tools can't: this fetches URLs directly "
    "with browser-like headers (past robots.txt and naive bot blocks) and returns the "
    "FULL page as clean Markdown, not a summary. Use web_search to find pages, then "
    "web_fetch to read them. It does not solve JS/Cloudflare challenge pages or CAPTCHAs, "
    "and it refuses private and local network addresses unless the operator allowed them."
)

# ---------------------------------------------------------------------------
# JSON-RPC plumbing
# ---------------------------------------------------------------------------


def write_message(data: dict | list) -> None:
    # json.dumps escapes embedded newlines and non-ASCII, so the serialized line
    # is a single newline-delimited MCP message per the stdio transport rules.
    sys.stdout.buffer.write((json.dumps(data) + "\n").encode("utf-8"))
    sys.stdout.buffer.flush()


def jsonrpc_response(req_id: Any, result: Any) -> dict:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def jsonrpc_error(req_id: Any, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def tool_result(text: str, is_error: bool = False) -> dict:
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


def write_notification(method: str, params: dict) -> None:
    write_message({"jsonrpc": "2.0", "method": method, "params": params})


def _progress_sender(token):
    """Build a progress callback, or None when the client did not ask for one.

    The spec requires the progress value to increase on every notification, so the
    caller passes monotonically rising step numbers.
    """
    if token is None:
        return None

    def send(done: float, total: float | None, message: str = "") -> None:
        params = {"progressToken": token, "progress": done}
        if total is not None:
            params["total"] = total
        if message:
            params["message"] = message
        write_notification("notifications/progress", params)

    return send


# ---------------------------------------------------------------------------
# Tool definitions
# ---------------------------------------------------------------------------

# Read-only (no side effects) and open-world (reach out to the live internet).
_READ_WEB = {"readOnlyHint": True, "openWorldHint": True}

TOOLS = [
    {
        "name": "web_search",
        "title": "Web Search",
        "description": (
            "Search the web and return real result links (title, URL, snippet), "
            "parsed locally from a search engine's HTML endpoint via a direct, "
            "bot-bypassing fetch. Returns LINKS, not summaries — follow up with "
            "web_fetch to read a result's full content. Returns the full first page "
            "of results (~10); a search fetches one page, so refine the query rather "
            "than expecting deep pagination. WORKFLOW: web_search to find pages, then "
            "web_fetch to read them."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "The search query"},
                "limit": {
                    "type": "integer",
                    "description": "Optional cap on results; default returns the full first page (~10)",
                },
                "engine": {
                    "type": "string",
                    "enum": list(search.ENGINE_NAMES),
                    "description": (
                        "Search backend. 'auto' (default) tries SearXNG first when configured, "
                        "then DuckDuckGo, Mojeek, Bing. 'searxng' needs NETLENS_SEARXNG_URL."
                    ),
                },
                "page": {
                    "type": "integer",
                    "description": (
                        "Result page, 1-based. SearXNG only — the scraped engines serve one "
                        "page and are reported as not supporting this rather than ignoring it."
                    ),
                },
                "time_range": {
                    "type": "string",
                    "enum": ["day", "week", "month", "year"],
                    "description": "Restrict to recent results. SearXNG only.",
                },
                "categories": {
                    "type": "string",
                    "description": (
                        "SearXNG category filter, e.g. 'it', 'science', 'news'. SearXNG only."
                    ),
                },
            },
            "required": ["query"],
        },
        "annotations": _READ_WEB,
    },
    {
        "name": "web_fetch",
        "title": "Web Fetch (full page)",
        "description": (
            "Fetch ANY web page directly and return its FULL content as clean Markdown "
            "(not a summary). Uses browser-like headers to get past common bot filters "
            "that block naive/robots-respecting clients (e.g. 403/202 to non-browser "
            "clients). Requests go straight to the target site; HTML is converted to "
            "Markdown locally (no third-party proxy/reader). mode='article' (default) "
            "returns the page's main content without navigation and blocks of links; a "
            "note says when a sizeable amount of other text was left out. mode='full' "
            "keeps the whole page body, blocks of links included, and leaves out only "
            "hidden elements and ad slots; mode='raw' returns unconverted HTML. For a "
            "long page, mode='outline' lists its headings and 'section' returns one of "
            "them. Plain text, Markdown, JSON and XML such as feeds and sitemaps are "
            "returned as they are. Does NOT solve full "
            "JS/Cloudflare challenge pages or CAPTCHAs. Private and local network "
            "addresses are refused unless the operator allowed them."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "The URL to fetch (scheme optional; https assumed)"},
                "mode": {
                    "type": "string",
                    "enum": ["article", "full", "raw", "outline"],
                    "description": (
                        "article=main content only (default), full=whole body with every link, "
                        "raw=unconverted HTML, outline=heading structure with each "
                        "section's size, for deciding what to request"
                    ),
                },
                "section": {
                    "type": "string",
                    "description": (
                        "Return only the section with this heading, plus anything nested "
                        "under it. Matched case-insensitively on a substring. Use "
                        "mode='outline' first to see what a long page contains."
                    ),
                },
                "links": {
                    "type": "string",
                    "enum": ["inline", "none"],
                    "description": (
                        "inline (default) keeps Markdown link targets; 'none' keeps link text but "
                        "drops the URLs, which cuts a large share of the output on link-heavy pages"
                    ),
                },
                "max_chars": {
                    "type": "integer",
                    "description": "Optional cap on returned characters (truncates with a note); omit for full content",
                },
            },
            "required": ["url"],
        },
        "annotations": _READ_WEB,
    },
]

SCHEMAS = {t["name"]: t["inputSchema"] for t in TOOLS}


# ---------------------------------------------------------------------------
# Reading a response
# ---------------------------------------------------------------------------


# Content types that carry no extractable text. Matched on the type the server
# declared; the leading-bytes check is a fallback for servers that send no
# Content-Type at all.
_NON_HTML_TYPES = {
    "application/pdf": "a PDF document",
    "application/zip": "a ZIP archive",
    "application/octet-stream": "binary data",
    "application/epub+zip": "an EPUB document",
    "application/msword": "a Word document",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "a Word document",
    "application/vnd.ms-excel": "an Excel workbook",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "an Excel workbook",
}
_NON_HTML_PREFIXES = {"image/": "an image", "video/": "a video", "audio/": "an audio file",
                      "font/": "a font file"}
_BINARY_SIGNATURES = {"%PDF-": "a PDF document", "PK\x03\x04": "a ZIP-based file",
                      "\x89PNG": "an image", "GIF8": "an image", "\xff\xd8\xff": "an image"}
_HTML_TYPES = {"text/html", "application/xhtml+xml"}
_XML_TYPES = {"application/xml", "text/xml"}
_HTML_ROOTS = {"html", "head", "body", "div"}     # a whole page, or a piece of one

# Types that are already readable text. An HTML parser would run their lines
# together and drop anything in angle brackets.
_TEXT_TYPES = {
    "application/json", "application/ld+json", "application/x-ndjson", "application/yaml",
    "application/x-yaml", "application/toml", "application/javascript", "application/x-javascript",
    "application/x-sh", "application/sql",
}
# Text that may be Markdown. Raw files are usually served as text/plain.
_MARKDOWN_TYPES = {"text/markdown", "text/x-markdown", "text/plain", ""}


def _media_type(content_type: str) -> str:
    return (content_type or "").split(";")[0].strip().lower()


def _non_html_kind(content_type: str, body: str) -> str | None:
    """Describe the payload if it is a format with no text to read, else None."""
    ct = _media_type(content_type)
    if ct in _NON_HTML_TYPES:
        return _NON_HTML_TYPES[ct]
    for prefix, label in _NON_HTML_PREFIXES.items():
        if ct.startswith(prefix):
            return label
    if ct in _HTML_TYPES or ct in _XML_TYPES or ct == "text/plain":
        return None
    for sig, label in _BINARY_SIGNATURES.items():
        if body.startswith(sig):
            return label
    return None


def _xml_root(body: str) -> str:
    """Name of the outermost element, in lower case and without its namespace prefix."""
    at = body.find("<")
    while at >= 0:
        if body.startswith("<!--", at):
            end = body.find("-->", at)
        elif body.startswith("<?", at):
            end = body.find("?>", at)
        elif body.startswith("<!", at):
            end = body.find(">", at)
            if "[" in body[at:end]:    # declarations of the document's own
                end = body.find("]", end)
        else:
            name = re.match(r"<(?:[\w.-]+:)?([\w.-]+)", body[at:at + 200])
            return name.group(1).lower() if name else ""
        at = body.find("<", end) if end >= 0 else -1
    return ""


def _is_xml(content_type: str, body: str) -> bool:
    """True for XML other than HTML: a feed, a sitemap, a data file. An HTML parser would
    drop its titles and CDATA text and run the rest together."""
    ct = _media_type(content_type)
    declared = body[:200].lstrip().startswith("<?xml")
    if ct in _XML_TYPES or ct.endswith("+xml") and ct not in _HTML_TYPES or declared and ct in ("", "text/html"):
        return _xml_root(body) not in _HTML_ROOTS
    return False


def _is_plain_text(content_type: str, body: str) -> bool:
    """True for text that is meant to be read as it is rather than as markup."""
    ct = _media_type(content_type)
    if _is_xml(ct, body):
        return True
    if ct in _HTML_TYPES or ct in _XML_TYPES or ct.endswith("+xml"):
        return False
    if not ct:                         # undeclared: markup shows itself early
        return "<" not in body[:1024]
    return ct.startswith("text/") or ct in _TEXT_TYPES or ct.endswith(("+json", "+yaml"))


def _as_text(notes: list[str]) -> str:
    return "".join(f"_({note})_\n\n" for note in notes)


def _cap(text: str, max_chars: int | None) -> str:
    if max_chars and len(text) > max_chars:
        return text[:max_chars] + f"\n\n_(truncated at {max_chars} characters)_"
    return text


# ---------------------------------------------------------------------------
# Tools. Each takes its arguments and a `progress(done, total, message)` callback,
# blocks until it is done, and returns the result text. The command line runs the
# same functions.
# ---------------------------------------------------------------------------


def _no_progress(done, total, message=""):
    pass


def web_search(arguments: dict, progress=_no_progress) -> str:
    limit = arguments.get("limit")
    found = search.search_detailed(
        arguments["query"],
        int(limit) if limit else None,
        arguments.get("engine"),
        int(arguments.get("page") or 1),
        arguments.get("time_range"),
        arguments.get("categories"),
    )
    # Always report which engine answered and what happened to the ones tried
    # before it. Falling through to another engine is a decision the caller should
    # see rather than one made silently on their behalf.
    payload = {"query": arguments["query"], "engine": found["engine"], "results": found["results"]}
    skipped = [a for a in found["attempts"] if a["outcome"] != "ok"]
    if skipped:
        payload["engines_skipped"] = skipped
    # Direct answers, infoboxes and suggestions from SearXNG. A scraped results
    # page does not carry these, and they often answer outright.
    payload.update(found.get("extras") or {})
    if not found["results"] and not found["engine"]:
        payload["note"] = (
            "No results. engines_skipped says what each engine returned. An HTTP status, or a "
            "page with no parsable results, may mean the engine is limiting this client, has "
            "changed its markup, or found nothing; the response alone does not tell which. "
            "Rewording the query, retrying later or pinning a backend with the 'engine' "
            "argument may help."
        )
        if not os.environ.get("NETLENS_SEARXNG_URL"):
            payload["note"] += " A SearXNG instance (NETLENS_SEARXNG_URL) avoids scraping altogether."
    return json.dumps(payload, indent=2)


def web_fetch(arguments: dict, progress=_no_progress) -> str:
    mode = arguments.get("mode") or "article"
    section = arguments.get("section")
    max_chars = arguments.get("max_chars")
    max_chars = int(max_chars) if max_chars else None

    progress(2, 3, f"fetching {arguments['url']}")
    res = fetcher.fetch(arguments["url"])
    progress(3, 3, "converting")

    url, status, html = res["url"], res.get("status"), res["html"]
    notes = []
    if status is not None and status != 200:
        notes.append(f"warning: HTTP {status}")
    if res.get("truncated"):
        notes.append(f"note: the response was larger than the size limit, so only its first "
                     f"{len(html):,} characters were read. NETLENS_MAX_BYTES sets the limit")

    empty = not html.strip()
    if empty:
        notes.append(f"note: the response has no text in it ({len(html):,} characters)")

    if mode == "raw":
        comments = "".join(f"<!-- {n} -->\n" for n in [f"{url} (HTTP {status})", *notes])
        return _cap(comments + html, max_chars)

    # Running a PDF, image or archive through an HTML parser emits binary noise
    # that looks like a result. Decided from the Content-Type the server sent, not
    # from the URL's extension.
    content_type = res.get("content_type", "")
    kind = _non_html_kind(content_type, html)
    if kind:
        return (f"{_as_text(notes)}_Source: {url}_\n\n"
                f"This URL returned {kind}, not an HTML page, so there is no text to "
                f"extract. netlens reads HTML and plain text; fetch it with a tool that "
                f"understands this format, or use mode='raw' to see the bytes.")

    if _is_plain_text(content_type, html):
        source, body = f"_Source: {url}_\n\n", html
        has_headings = _media_type(content_type) in _MARKDOWN_TYPES and not _is_xml(content_type, html)
    else:
        page = convert.page_to_markdown(html, url, mode="full" if mode == "full" else "article",
                                        links=arguments.get("links") or "inline")
        source, body, has_headings = "", page["markdown"], True
        # Surface a near-empty extraction rather than returning it as a success:
        # an agent cannot tell an empty result from a genuinely empty page.
        if page["warning"] and not empty:
            notes.append(f"note: {page['warning']}")
        if page["refresh"]:
            notes.append(f"note: this page sends browsers on to {page['refresh']}, which was not followed")
        if page["left_out"]:
            notes.append(f"note: {page['left_out']}")
    warn = _as_text(notes)

    if mode == "outline":
        toc = convert.outline(body) if has_headings else ""
        if not toc:
            return (warn + f"_Source: {url}_\n\nThis page has no headings to outline "
                    f"({len(body):,} characters total). Fetch it without mode='outline' to read it.")
        return _cap(warn + f"# Outline of {url}\n\n{toc}\n\n_Total {len(body):,} characters. "
                    f"Request one part with the 'section' argument._", max_chars)

    if section:
        found = convert.select_section(body, section) if has_headings else None
        if found is None:
            available = (convert.outline(body) if has_headings else "") or "(no headings)"
            return warn + f"No section matching {section!r}. Available:\n\n{available}"
        return _cap(warn + found, max_chars)

    return _cap(warn + source + body, max_chars)


_HANDLERS = {"web_search": web_search, "web_fetch": web_fetch}


async def handle_tool_call(name: str, arguments: dict, progress=None) -> dict:
    """Run a tool on a worker thread, so the loop keeps answering meanwhile.

    Execution failures are returned as isError results (per spec); an unknown tool
    name is handled as a protocol error by the router instead. `progress`, when the
    client asked for it, is called with (done, total, message).
    """
    loop = asyncio.get_running_loop()
    running = True

    def report(done, total, message=""):
        # Called on the worker thread, sent from the loop so messages cannot
        # interleave. Nothing may be sent once the request has ended, and a worker
        # can outlive a request that was cancelled or timed out.
        loop.call_soon_threadsafe(lambda: progress(done, total, message) if running else None)

    if progress:
        progress(1, 3, f"starting {name}")
    try:
        text = await loop.run_in_executor(
            None, _HANDLERS[name], arguments, report if progress else _no_progress)
        return tool_result(text)
    except Exception as e:
        return tool_result(json.dumps({"error": str(e), "tool": name}), is_error=True)
    finally:
        running = False


# ---------------------------------------------------------------------------
# MCP request router
# ---------------------------------------------------------------------------


def _negotiate_version(requested: Any) -> str:
    if isinstance(requested, str) and requested in SUPPORTED_PROTOCOL_VERSIONS:
        return requested
    return LATEST_PROTOCOL_VERSION


def _invalid_arguments(name: str, arguments: Any) -> str | None:
    """What is wrong with a tool's arguments, judged by its schema, or None."""
    if not isinstance(arguments, dict):
        return f"{name} takes its arguments as an object"
    schema = SCHEMAS[name]
    missing = [a for a in schema.get("required", []) if not arguments.get(a)]
    if missing:
        return f"{name} requires {' and '.join(repr(a) for a in missing)}"
    for arg, value in arguments.items():
        spec = schema["properties"].get(arg, {})
        if value is None:
            continue
        if spec.get("type") == "string" and not isinstance(value, str):
            return f"{name}: {arg!r} must be a string"
        if "enum" in spec and value not in spec["enum"]:
            return f"{name}: {arg!r} must be one of {', '.join(spec['enum'])}; got {value!r}"
    return None


async def handle_request(msg: Any) -> dict | None:
    """Answer one JSON-RPC message, or return None when it calls for no answer."""
    if not isinstance(msg, dict):
        return jsonrpc_error(None, -32600, "Invalid Request: a message must be a JSON object")
    req_id = msg.get("id")
    if req_id is not None and not isinstance(req_id, (str, int, float)):
        return jsonrpc_error(None, -32600, "Invalid Request: id must be a string or a number")
    method = msg.get("method")
    if not isinstance(method, str):
        if "result" in msg or "error" in msg:
            return None  # a response; this server sends no requests, so nothing awaits it
        return jsonrpc_error(req_id, -32600, "Invalid Request: method is missing")

    if req_id is None:
        return None  # a notification (e.g. notifications/initialized); nothing to return

    params = msg.get("params") or {}
    if not isinstance(params, dict):
        return jsonrpc_error(req_id, -32602, "params must be an object")

    if method == "initialize":
        return jsonrpc_response(req_id, {
            "protocolVersion": _negotiate_version(params.get("protocolVersion")),
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "netlens-mcp", "title": "NetLens", "version": __version__},
            "instructions": SERVER_INSTRUCTIONS,
        })
    if method == "ping":
        return jsonrpc_response(req_id, {})
    if method == "tools/list":
        return jsonrpc_response(req_id, {"tools": TOOLS})
    if method == "tools/call":
        name = params.get("name")
        if not isinstance(name, str) or name not in SCHEMAS:
            return jsonrpc_error(req_id, -32602, f"Unknown tool: {name}")
        arguments = params.get("arguments") or {}
        # Arguments that do not fit the schema are invalid params, not a tool
        # failure, and saying which one is wrong lets the caller correct it.
        problem = _invalid_arguments(name, arguments)
        if problem:
            return jsonrpc_error(req_id, -32602, problem)
        # A client that wants progress says so with a token in the request meta;
        # sending notifications it never asked for would be noise.
        meta = params.get("_meta")
        token = meta.get("progressToken") if isinstance(meta, dict) else None
        result = await handle_tool_call(name, arguments, _progress_sender(token))
        return jsonrpc_response(req_id, result)

    return jsonrpc_error(req_id, -32601, f"Method not found: {method}")


# ---------------------------------------------------------------------------
# stdio server loop (resilient: one bad message never kills the server)
# ---------------------------------------------------------------------------


def _request_timeout() -> int:
    """Ceiling on a single tool call. Without one, a server that never answers
    holds a task for as long as the client is willing to wait."""
    try:
        return max(5, int(os.environ.get("NETLENS_REQUEST_TIMEOUT", "120")))
    except ValueError:
        return 120


async def _answer(msg: Any) -> dict | None:
    """The response to one message. Only cancellation escapes as an exception."""
    req_id = msg.get("id") if isinstance(msg, dict) else None
    try:
        return await asyncio.wait_for(handle_request(msg), timeout=_request_timeout())
    except asyncio.TimeoutError:
        # asyncio.TimeoutError, not the builtin: before Python 3.11 they are
        # different classes and wait_for raises the asyncio one, so catching the
        # builtin silently misses the timeout on the minimum supported version.
        return jsonrpc_error(
            req_id, -32603,
            f"Timed out after {_request_timeout()}s. Raise NETLENS_REQUEST_TIMEOUT "
            f"if the target is simply slow.")
    except Exception as e:  # never let a handler kill the server
        return jsonrpc_error(req_id, -32603, f"Internal error: {e}")


class _Session:
    """The requests in progress on one connection."""

    def __init__(self):
        self.write_lock = asyncio.Lock()
        self.inflight: dict[str | int | float, asyncio.Task] = {}
        self.replies: set[asyncio.Task] = set()

    def receive(self, line: bytes) -> None:
        """Start whatever one line of input asks for, without waiting for it.

        A fetch can take seconds, and handling requests one at a time would stall
        every other call — including pings — behind the slowest page. Responses
        carry their request id, so they may complete in any order.
        """
        try:
            msg = json.loads(line.decode("utf-8-sig"))
        except (ValueError, RecursionError):
            self._later(self._write(jsonrpc_error(None, -32700, "Parse error")))
            return
        if isinstance(msg, list) and msg:
            # A batch. Revision 2025-03-26 requires accepting them: the answers go
            # back together, as one array.
            self._later(self._reply([self._start(m) for m in msg], batch=True))
        else:
            self._later(self._reply([self._start(msg)]))

    def _start(self, msg: Any) -> asyncio.Task:
        if isinstance(msg, dict) and msg.get("method") == "notifications/cancelled":
            self._cancel(msg.get("params"))
        task = asyncio.create_task(_answer(msg))
        req_id = msg.get("id") if isinstance(msg, dict) else None
        if isinstance(req_id, (str, int, float)):
            self.inflight[req_id] = task
            task.add_done_callback(lambda t: self.inflight.pop(req_id, None))
        return task

    def _cancel(self, params: Any) -> None:
        # A cancellation can arrive after the work finished, so an unknown id is
        # ignored rather than treated as an error.
        target = params.get("requestId") if isinstance(params, dict) else None
        task = self.inflight.get(target) if isinstance(target, (str, int, float)) else None
        if task:
            task.cancel()

    def _later(self, work) -> None:
        task = asyncio.create_task(work)
        self.replies.add(task)
        task.add_done_callback(self.replies.discard)

    async def _reply(self, tasks: list[asyncio.Task], batch: bool = False) -> None:
        # A cancelled request comes back as an exception and is left out: the spec
        # forbids answering it.
        done = await asyncio.gather(*tasks, return_exceptions=True)
        answers = [r for r in done if isinstance(r, dict)]
        if answers:
            await self._write(answers if batch else answers[0])

    async def _write(self, data: dict | list) -> None:
        async with self.write_lock:        # messages must not interleave
            write_message(data)

    async def finish(self) -> None:
        """Let requests in progress complete before exiting."""
        while self.replies:
            await asyncio.gather(*self.replies, return_exceptions=True)


async def main():
    session = _Session()
    loop = asyncio.get_running_loop()
    # Input is read on a thread of its own. Tools use the shared pool, and a reader
    # waiting there for a free worker would leave pings and cancellations unread
    # for as long as the fetches take.
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="stdin") as reader:
        while line := await loop.run_in_executor(reader, sys.stdin.buffer.readline):
            if line.strip():
                session.receive(line)
    await session.finish()                 # end of input: the client closed stdin


# ---------------------------------------------------------------------------
# CLI mode (usable immediately, before the MCP is loaded into a session)
# ---------------------------------------------------------------------------


def _cli(argv: list[str]) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    modes = {"fetch": "article", "full": "full", "raw": "raw", "outline": "outline"}
    if not argv or argv[0] not in ("search", *modes):
        print("usage: netlens_mcp.server <search|fetch|full|raw|outline> <args...>", file=sys.stderr)
        return 2
    cmd, rest = argv[0], argv[1:]
    if not rest:
        print(f"usage: netlens_mcp.server {cmd} <{'query' if cmd == 'search' else 'url'}>", file=sys.stderr)
        return 2
    try:
        if cmd != "search":
            print(web_fetch({"url": rest[0], "mode": modes[cmd]}))
            return 0
        found = json.loads(web_search({"query": " ".join(rest)}))
    except Exception as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    for answer in found.get("answers", []):
        print(answer)
    for r in found["results"]:
        line = f"- {r['title']} -> {r['url']}"
        if r.get("snippet"):
            line += f"\n    {r['snippet']}"
        print(line)
    for skipped in found.get("engines_skipped", []):
        print(f"{skipped['engine']}: {skipped['outcome']}", file=sys.stderr)
    return 0


def main_sync():
    asyncio.run(main())


if __name__ == "__main__":
    sys.exit(_cli(sys.argv[1:]))
