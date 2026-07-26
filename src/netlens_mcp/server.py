"""netlens-mcp: MCP server for unobstructed web reading.

Searches the web and fetches any URL directly with browser-like headers (to get
past naive bot filters), returning FULL page content as clean Markdown — not a
summary. Conversion happens locally; no third-party proxy or reader. Speaks
JSON-RPC 2.0 over stdio per the MCP spec (2025-06-18), zero-dependency (stdlib
only). Also runnable as a CLI:

    python -m netlens_mcp.server search  "http caching best practices"
    python -m netlens_mcp.server fetch   https://example.com/article
    python -m netlens_mcp.server full    https://example.com   # whole body, keep chrome
    python -m netlens_mcp.server raw     https://example.com   # unconverted HTML
"""

import asyncio
import json
import os
import sys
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
    "web_fetch to read them. It does not solve JS/Cloudflare challenge pages or CAPTCHAs."
)

# ---------------------------------------------------------------------------
# JSON-RPC plumbing
# ---------------------------------------------------------------------------


def write_message(data: dict) -> None:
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
                    "enum": ["auto", "duckduckgo", "bing", "mojeek", "searxng"],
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
            "Markdown locally (no third-party proxy/reader). Content is found by "
            "selecting the page's main content region and pruning navigation rails, "
            "so surrounding chrome is left out without ever risking the article. "
            "mode='article' (default) returns that region; mode='full' keeps the "
            "whole page body; mode='raw' returns unconverted HTML. Does NOT solve "
            "full JS/Cloudflare challenge pages or CAPTCHAs."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "The URL to fetch (scheme optional; https assumed)"},
                "mode": {
                    "type": "string",
                    "enum": ["article", "full", "raw", "outline"],
                    "description": (
                        "article=main content only (default), full=whole body, "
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

KNOWN_TOOLS = {t["name"] for t in TOOLS}
REQUIRED_ARGS = {t["name"]: t["inputSchema"].get("required", []) for t in TOOLS}


# ---------------------------------------------------------------------------
# Tool dispatch (blocking I/O runs in a thread to keep the loop responsive)
# ---------------------------------------------------------------------------


# Content types that carry no extractable HTML text. Matched on the type the
# server declared; the leading-bytes check is a fallback for servers that send
# no Content-Type at all.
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


def _non_html_kind(content_type: str, body: str) -> str | None:
    """Describe the payload if it isn't HTML, else None."""
    ct = (content_type or "").split(";")[0].strip().lower()
    if ct in _NON_HTML_TYPES:
        return _NON_HTML_TYPES[ct]
    for prefix, label in _NON_HTML_PREFIXES.items():
        if ct.startswith(prefix):
            return label
    if ct in ("text/html", "application/xhtml+xml", "text/plain", "application/xml", "text/xml"):
        return None
    for sig, label in _BINARY_SIGNATURES.items():
        if body.startswith(sig):
            return label
    return None


def _cap(text: str, max_chars: int | None) -> str:
    if max_chars and len(text) > max_chars:
        return text[:max_chars] + f"\n\n_(truncated at {max_chars} characters)_"
    return text


async def handle_tool_call(name: str, arguments: dict, progress=None) -> dict:
    """Run a tool. Execution failures are returned as isError results (per spec);
    an unknown tool name is handled as a protocol error by the router instead.

    `progress`, when the client asked for it, is called with (done, total, message).
    """
    loop = asyncio.get_event_loop()
    if progress:
        progress(1, 3, f"starting {name}")
    try:
        if name == "web_search":
            query = arguments["query"]
            limit = arguments.get("limit")
            limit = int(limit) if limit else None
            engine = arguments.get("engine")
            page = int(arguments.get("page") or 1)
            time_range = arguments.get("time_range")
            categories = arguments.get("categories")
            found = await loop.run_in_executor(
                None, lambda: search.search_detailed(
                    query, limit, engine, page, time_range, categories))
            # Always report which engine answered and what happened to the ones
            # tried before it. Falling through to another engine is a decision the
            # caller should see rather than one made silently on their behalf.
            payload = {
                "query": query,
                "engine": found["engine"],
                "results": found["results"],
            }
            skipped = [a for a in found["attempts"] if a["outcome"] != "ok"]
            if skipped:
                payload["engines_skipped"] = skipped
            # Direct answers, infoboxes and suggestions from SearXNG. A scraped
            # results page does not carry these, and they often answer outright.
            payload.update(found.get("extras") or {})
            if not found["results"]:
                payload["note"] = (
                    "No results. An engine reporting an HTTP status or a full page with "
                    "no parsable results may be limiting this client or may have changed "
                    "its markup — that cannot be determined from the response. Pin a "
                    "specific backend with the 'engine' argument, or configure SearXNG."
                )
            return tool_result(json.dumps(payload, indent=2))

        if name == "web_fetch":
            url = arguments["url"]
            mode = arguments.get("mode", "article")
            section = arguments.get("section")
            max_chars = arguments.get("max_chars")
            max_chars = int(max_chars) if max_chars else None

            links = arguments.get("links", "inline")

            if progress:
                progress(2, 3, f"fetching {url}")
            res = await loop.run_in_executor(None, lambda: fetcher.fetch(url))
            if progress:
                progress(3, 3, "converting")
            status = res.get("status")
            warn = "" if (status is None or status < 400) else f"_(warning: HTTP {status})_\n\n"

            if mode == "raw":
                body = f"<!-- {res['url']} (HTTP {status}) -->\n" + res["html"]
                return tool_result(_cap(body, max_chars))

            # Running a PDF, image or archive through an HTML parser emits binary
            # noise that looks like a result. Decided from the Content-Type the
            # server sent, not from the URL's extension.
            kind = _non_html_kind(res.get("content_type", ""), res["html"])
            if kind:
                return tool_result(
                    f"_Source: {res['url']}_\n\n"
                    f"This URL returned {kind}, not an HTML page, so there is no text to "
                    f"extract. netlens reads HTML; fetch it with a tool that understands "
                    f"this format, or use mode='raw' to see the bytes."
                )

            render_mode = "article" if mode == "outline" else mode
            page = convert.page_to_markdown(res["html"], res["url"], mode=render_mode, links=links)
            # Surface a near-empty extraction rather than returning it as a success:
            # an agent cannot tell an empty result from a genuinely empty page.
            if page["warning"]:
                warn += f"_(note: {page['warning']})_\n\n"

            if mode == "outline":
                toc = convert.outline(page["markdown"])
                if not toc:
                    return tool_result(
                        warn + f"_Source: {res['url']}_\n\nThis page has no headings to "
                        f"outline ({len(page['markdown']):,} characters total). Fetch it "
                        f"without mode='outline' to read it.")
                return tool_result(_cap(
                    warn + f"# Outline of {res['url']}\n\n{toc}\n\n"
                    f"_Total {len(page['markdown']):,} characters. Request one part with "
                    f"the 'section' argument._", max_chars))

            if section:
                body = convert.select_section(page["markdown"], section)
                if body is None:
                    available = convert.outline(page["markdown"]) or "(no headings)"
                    return tool_result(
                        f"No section matching {section!r}. Available:\n\n{available}")
                return tool_result(_cap(warn + body, max_chars))

            return tool_result(_cap(warn + page["markdown"], max_chars))

        # Unreachable: router validates the name first.
        return tool_result(json.dumps({"error": f"Unknown tool: {name}"}), is_error=True)

    except Exception as e:
        return tool_result(json.dumps({"error": str(e), "tool": name}), is_error=True)


# ---------------------------------------------------------------------------
# MCP request router
# ---------------------------------------------------------------------------


def _negotiate_version(requested: Any) -> str:
    if isinstance(requested, str) and requested in SUPPORTED_PROTOCOL_VERSIONS:
        return requested
    return LATEST_PROTOCOL_VERSION


async def handle_request(msg: dict) -> dict | None:
    method = msg.get("method", "")
    req_id = msg.get("id")
    params = msg.get("params") or {}

    if req_id is None:
        return None  # a notification (e.g. notifications/initialized); nothing to return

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
        name = params.get("name", "")
        if name not in KNOWN_TOOLS:
            return jsonrpc_error(req_id, -32602, f"Unknown tool: {name}")
        arguments = params.get("arguments") or {}
        # Missing required arguments are invalid params, not a tool failure. Without
        # this the handler raises a bare KeyError and the caller receives {"error":
        # "'url'"}, which says nothing about what went wrong.
        missing = [a for a in REQUIRED_ARGS[name] if not arguments.get(a)]
        if missing:
            return jsonrpc_error(
                req_id, -32602,
                f"{name} requires {' and '.join(repr(a) for a in missing)}")
        # A client that wants progress says so with a token in the request meta;
        # sending notifications it never asked for would be noise.
        token = ((params.get("_meta") or {}).get("progressToken"))
        result = await handle_tool_call(name, arguments, _progress_sender(token))
        return jsonrpc_response(req_id, result)

    return jsonrpc_error(req_id, -32601, f"Method not found: {method}")


# ---------------------------------------------------------------------------
# stdio server loop (resilient: one bad message never kills the server)
# ---------------------------------------------------------------------------


async def _read_line() -> bytes:
    loop = asyncio.get_event_loop()
    return await loop.run_in_executor(None, sys.stdin.buffer.readline)


def _request_timeout() -> int:
    """Ceiling on a single tool call. Without one, a server that never answers
    holds a task for as long as the client is willing to wait."""
    try:
        return max(5, int(os.environ.get("NETLENS_REQUEST_TIMEOUT", "120")))
    except ValueError:
        return 120


async def _dispatch(msg: dict, write_lock: asyncio.Lock) -> None:
    """Handle one request and write its response, serialising only the write."""
    req_id = msg.get("id") if isinstance(msg, dict) else None
    try:
        response = await asyncio.wait_for(handle_request(msg), timeout=_request_timeout())
    except asyncio.CancelledError:
        # Cancelled by the client. The spec forbids answering a cancelled request,
        # so nothing is written; re-raise so the task ends as cancelled.
        raise
    except asyncio.TimeoutError:
        # asyncio.TimeoutError, not the builtin: before Python 3.11 they are
        # different classes and wait_for raises the asyncio one, so catching the
        # builtin silently misses the timeout on the minimum supported version.
        response = jsonrpc_error(
            req_id, -32603,
            f"Timed out after {_request_timeout()}s. Raise NETLENS_REQUEST_TIMEOUT "
            f"if the target is simply slow.")
    except Exception as e:  # never let a handler kill the server
        response = jsonrpc_error(req_id, -32603, f"Internal error: {e}")
    if response is not None:
        async with write_lock:
            write_message(response)


async def main():
    # Requests are dispatched concurrently: a fetch can take seconds, and handling
    # them one at a time would stall every other call — including pings — behind
    # the slowest page. Responses carry their request id, so they may complete in
    # any order; only the write is serialised, to keep messages from interleaving.
    write_lock = asyncio.Lock()
    inflight: dict[object, asyncio.Task] = {}

    while True:
        raw = await _read_line()
        if not raw:
            break  # EOF: client closed stdin, shut down
        text = raw.strip()
        if not text:
            continue

        try:
            msg = json.loads(text.decode("utf-8-sig"))
        except (ValueError, UnicodeDecodeError):
            async with write_lock:
                write_message(jsonrpc_error(None, -32700, "Parse error"))
            continue

        if msg.get("method") == "notifications/cancelled":
            # Stop the work and send nothing: the spec is explicit that a cancelled
            # request gets no response. A cancellation can arrive after the work
            # finished, so an unknown id is ignored rather than treated as an error.
            target = (msg.get("params") or {}).get("requestId")
            task = inflight.get(target)
            if task and not task.done():
                task.cancel()
            continue

        req_id = msg.get("id")
        task = asyncio.create_task(_dispatch(msg, write_lock))
        if req_id is not None:
            inflight[req_id] = task
            task.add_done_callback(lambda t, k=req_id: inflight.pop(k, None))

    if inflight:  # let in-flight work finish before exiting
        await asyncio.gather(*inflight.values(), return_exceptions=True)


# ---------------------------------------------------------------------------
# CLI mode (usable immediately, before the MCP is loaded into a session)
# ---------------------------------------------------------------------------


def _cli(argv: list[str]) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    if not argv:
        print("usage: netlens_mcp.server <search|fetch|full|raw> <args...>", file=sys.stderr)
        return 2
    cmd, rest = argv[0], argv[1:]
    if cmd == "search":
        for r in search.search(" ".join(rest)):
            line = f"- {r['title']} -> {r['url']}"
            if r.get("snippet"):
                line += f"\n    {r['snippet']}"
            print(line)
        return 0
    if cmd in ("fetch", "full", "raw"):
        if not rest:
            print(f"usage: netlens_mcp.server {cmd} <url>", file=sys.stderr)
            return 2
        res = fetcher.fetch(rest[0])
        if cmd == "raw":
            print(f"<!-- {res['url']} (HTTP {res['status']}) -->")
            print(res["html"])
        else:
            mode = "article" if cmd == "fetch" else "full"
            print(convert.page_to_markdown(res["html"], res["url"], mode=mode)["markdown"])
        return 0
    print(f"unknown command: {cmd}", file=sys.stderr)
    return 2


def main_sync():
    asyncio.run(main())


if __name__ == "__main__":
    sys.exit(_cli(sys.argv[1:]))
