"""Tests for the MCP request router / JSON-RPC handling (spec conformance)."""

import json

from netlens_mcp import server


def _init(version="2025-06-18"):
    return {"jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": version, "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}}


async def test_initialize_echoes_supported_version():
    r = await server.handle_request(_init("2025-03-26"))
    assert r["result"]["protocolVersion"] == "2025-03-26"


async def test_initialize_negotiates_down_on_unsupported():
    r = await server.handle_request(_init("1.0.0"))
    assert r["result"]["protocolVersion"] == server.LATEST_PROTOCOL_VERSION


async def test_initialize_advertises_tools_and_serverinfo():
    r = await server.handle_request(_init())
    assert r["result"]["capabilities"]["tools"] == {"listChanged": False}
    assert r["result"]["serverInfo"]["name"] == "netlens-mcp"
    assert r["result"]["instructions"]


async def test_notification_returns_nothing():
    assert await server.handle_request({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None


async def test_tools_list_shape():
    r = await server.handle_request({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    tools = {t["name"]: t for t in r["result"]["tools"]}
    assert set(tools) == {"web_search", "web_fetch"}
    assert all("annotations" in t for t in tools.values())
    assert tools["web_fetch"]["inputSchema"]["properties"]["mode"]["enum"] == [
        "article", "full", "raw", "outline"]
    assert "section" in tools["web_fetch"]["inputSchema"]["properties"]
    assert "searxng" in tools["web_search"]["inputSchema"]["properties"]["engine"]["enum"]


async def test_ping():
    r = await server.handle_request({"jsonrpc": "2.0", "id": 3, "method": "ping"})
    assert r["result"] == {}


async def test_unknown_tool_is_protocol_error_32602():
    r = await server.handle_request(
        {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "nope", "arguments": {}}})
    assert r["error"]["code"] == -32602


async def test_unknown_method_is_32601():
    r = await server.handle_request({"jsonrpc": "2.0", "id": 5, "method": "resources/list"})
    assert r["error"]["code"] == -32601


async def test_web_fetch_returns_markdown(monkeypatch):
    monkeypatch.setattr(server.fetcher, "fetch",
                        lambda url: {"url": url, "status": 200, "content_type": "text/html",
                                     "html": "<html><body><main><h1>Hi</h1><p>Body.</p></main></body></html>"})
    r = await server.handle_request({"jsonrpc": "2.0", "id": 6, "method": "tools/call",
                                     "params": {"name": "web_fetch", "arguments": {"url": "example.com"}}})
    result = r["result"]
    assert result["isError"] is False
    text = result["content"][0]["text"]
    assert "# Hi" in text and "Body." in text


async def test_web_fetch_warns_on_http_error(monkeypatch):
    monkeypatch.setattr(server.fetcher, "fetch",
                        lambda url: {"url": url, "status": 404, "content_type": "text/html",
                                     "html": "<html><body><main><p>Not found page.</p></main></body></html>"})
    r = await server.handle_request({"jsonrpc": "2.0", "id": 7, "method": "tools/call",
                                     "params": {"name": "web_fetch", "arguments": {"url": "example.com"}}})
    assert "HTTP 404" in r["result"]["content"][0]["text"]


async def test_web_fetch_max_chars_truncates(monkeypatch):
    big = "<html><body><main><p>" + ("x" * 5000) + "</p></main></body></html>"
    monkeypatch.setattr(server.fetcher, "fetch",
                        lambda url: {"url": url, "status": 200, "content_type": "text/html", "html": big})
    r = await server.handle_request({"jsonrpc": "2.0", "id": 8, "method": "tools/call",
                                     "params": {"name": "web_fetch", "arguments": {"url": "e.com", "max_chars": 200}}})
    text = r["result"]["content"][0]["text"]
    assert "truncated at 200 characters" in text


def test_non_html_content_types_detected():
    assert server._non_html_kind("application/pdf", "") == "a PDF document"
    assert server._non_html_kind("image/png", "") == "an image"
    assert server._non_html_kind("text/html; charset=utf-8", "<html>") is None
    assert server._non_html_kind("text/plain", "hello") is None
    # no Content-Type at all: fall back to the leading bytes
    assert server._non_html_kind("", "%PDF-1.5 junk") == "a PDF document"
    assert server._non_html_kind("", "<!doctype html>") is None


async def test_pdf_returns_explanation_not_binary(monkeypatch):
    monkeypatch.setattr(server.fetcher, "fetch",
                        lambda url: {"url": url, "status": 200, "content_type": "application/pdf",
                                     "html": "%PDF-1.5 \x86 0 obj << /Type /XObject"})
    r = await server.handle_request({"jsonrpc": "2.0", "id": 20, "method": "tools/call",
                                     "params": {"name": "web_fetch", "arguments": {"url": "e.com/x.pdf"}}})
    text = r["result"]["content"][0]["text"]
    assert "a PDF document" in text
    assert "/Type /XObject" not in text, "binary payload must not be emitted as content"


async def test_no_results_reports_what_each_engine_did(monkeypatch):
    monkeypatch.setattr(server.search, "search_detailed", lambda q, limit, engine, *a, **k: {
        "results": [], "engine": None,
        "attempts": [{"engine": "bing", "outcome": "served a full page with no parsable results"}], "extras": {}})
    r = await server.handle_request({"jsonrpc": "2.0", "id": 21, "method": "tools/call",
                                     "params": {"name": "web_search", "arguments": {"query": "x"}}})
    payload = json.loads(r["result"]["content"][0]["text"])
    assert payload["results"] == []
    assert payload["engines_skipped"][0]["engine"] == "bing"
    assert "note" in payload


async def test_throttled_engine_is_visible_even_when_search_succeeds(monkeypatch):
    """Falling through must be reported, not decided silently on the caller's behalf."""
    monkeypatch.setattr(server.search, "search_detailed", lambda q, limit, engine, *a, **k: {
        "results": [{"title": "t", "url": "u", "snippet": "s"}], "engine": "mojeek",
        "attempts": [{"engine": "duckduckgo", "outcome": "HTTP 202"},
                     {"engine": "mojeek", "outcome": "ok"}], "extras": {}})
    r = await server.handle_request({"jsonrpc": "2.0", "id": 22, "method": "tools/call",
                                     "params": {"name": "web_search", "arguments": {"query": "x"}}})
    payload = json.loads(r["result"]["content"][0]["text"])
    assert payload["engine"] == "mojeek"
    assert payload["engines_skipped"] == [{"engine": "duckduckgo", "outcome": "HTTP 202"}]
    assert "note" not in payload          # results were found; no advisory needed


async def test_requests_are_handled_concurrently(monkeypatch):
    """A slow fetch must not block other calls behind it."""
    import asyncio as _a

    async def slow(name, arguments, progress=None):
        await _a.sleep(0.3)
        return server.tool_result("slow done")

    monkeypatch.setattr(server, "handle_tool_call", slow)
    t0 = _a.get_event_loop().time()
    calls = [server.handle_request({"jsonrpc": "2.0", "id": i, "method": "tools/call",
                                    "params": {"name": "web_fetch", "arguments": {"url": "e.com"}}})
             for i in range(5)]
    await _a.gather(*calls)
    assert _a.get_event_loop().time() - t0 < 1.0, "requests serialised instead of overlapping"


async def test_progress_only_sent_when_client_asks(monkeypatch):
    """A progressToken is how a client opts in; unrequested notifications are noise."""
    sent = []
    monkeypatch.setattr(server, "write_message", lambda m: sent.append(m))
    monkeypatch.setattr(server.fetcher, "fetch",
                        lambda url: {"url": url, "status": 200, "content_type": "text/html",
                                     "html": "<html><body><main><p>Hi there.</p></main></body></html>"})

    await server.handle_request({"jsonrpc": "2.0", "id": 30, "method": "tools/call",
                                 "params": {"name": "web_fetch", "arguments": {"url": "e.com"}}})
    assert sent == [], "no token means no progress notifications"

    await server.handle_request({"jsonrpc": "2.0", "id": 31, "method": "tools/call",
                                 "params": {"name": "web_fetch", "arguments": {"url": "e.com"},
                                            "_meta": {"progressToken": "tok-1"}}})
    notes = [m for m in sent if m.get("method") == "notifications/progress"]
    assert notes, "a token means progress should be reported"
    assert all(n["params"]["progressToken"] == "tok-1" for n in notes)
    values = [n["params"]["progress"] for n in notes]
    assert values == sorted(values) and len(set(values)) == len(values), \
        "the spec requires progress to increase on every notification"


async def test_request_timeout_is_bounded(monkeypatch):
    """A target that never answers must not hold the request forever."""
    import asyncio as _a
    monkeypatch.setenv("NETLENS_REQUEST_TIMEOUT", "5")   # floor is 5
    written = []
    monkeypatch.setattr(server, "write_message", lambda m: written.append(m))

    async def never(msg):
        await _a.sleep(60)

    monkeypatch.setattr(server, "handle_request", never)
    monkeypatch.setattr(server, "_request_timeout", lambda: 0.05)
    await server._dispatch({"jsonrpc": "2.0", "id": 40, "method": "tools/call"}, _a.Lock())
    assert written and written[0]["error"]["code"] == -32603
    assert "Timed out" in written[0]["error"]["message"]


async def test_cancelled_request_gets_no_response(monkeypatch):
    """The spec forbids answering a request the client cancelled."""
    import asyncio as _a
    written = []
    monkeypatch.setattr(server, "write_message", lambda m: written.append(m))

    async def slow(msg):
        await _a.sleep(5)
        return {"jsonrpc": "2.0", "id": 50, "result": {}}

    monkeypatch.setattr(server, "handle_request", slow)
    task = _a.create_task(server._dispatch({"jsonrpc": "2.0", "id": 50, "method": "tools/call"}, _a.Lock()))
    await _a.sleep(0.05)
    task.cancel()
    try:
        await task
    except _a.CancelledError:
        pass
    assert written == [], "a cancelled request must produce no response"


async def test_web_search_passes_engine_through(monkeypatch):
    captured = {}

    def fake_search(query, limit, engine, *a, **k):
        captured.update(query=query, limit=limit, engine=engine)
        return {"results": [{"title": "t", "url": "u", "snippet": "s"}], "engine": "bing",
                "attempts": [{"engine": "bing", "outcome": "ok"}], "extras": {}}

    monkeypatch.setattr(server.search, "search_detailed", fake_search)
    r = await server.handle_request({"jsonrpc": "2.0", "id": 9, "method": "tools/call",
                                     "params": {"name": "web_search", "arguments": {"query": "hi", "engine": "bing"}}})
    # no limit given -> None (search() decides the full-page default), engine passed through
    assert captured == {"query": "hi", "limit": None, "engine": "bing"}
    assert r["result"]["isError"] is False
