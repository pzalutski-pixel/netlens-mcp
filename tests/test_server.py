"""Tests for the MCP request router / JSON-RPC handling (spec conformance)."""

import asyncio
import json
import os
import subprocess
import sys
import time

import pytest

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
        "attempts": [{"engine": "bing", "outcome": "HTTP 200, 5,000 characters, no parsable results"}], "extras": {}})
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
    async def slow(name, arguments, progress=None):
        await asyncio.sleep(0.3)
        return server.tool_result("slow done")

    monkeypatch.setattr(server, "handle_tool_call", slow)
    t0 = asyncio.get_event_loop().time()
    calls = [server.handle_request({"jsonrpc": "2.0", "id": i, "method": "tools/call",
                                    "params": {"name": "web_fetch", "arguments": {"url": "e.com"}}})
             for i in range(5)]
    await asyncio.gather(*calls)
    assert asyncio.get_event_loop().time() - t0 < 1.0, "requests serialised instead of overlapping"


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
    async def never(msg):
        await asyncio.sleep(60)

    monkeypatch.setattr(server, "handle_request", never)
    monkeypatch.setattr(server, "_request_timeout", lambda: 0.05)
    answer = await server._answer({"jsonrpc": "2.0", "id": 40, "method": "tools/call"})
    assert answer["error"]["code"] == -32603
    assert "Timed out" in answer["error"]["message"]


@pytest.fixture
def written(monkeypatch):
    messages = []
    monkeypatch.setattr(server, "write_message", messages.append)
    return messages


def _line(msg) -> bytes:
    return json.dumps(msg).encode() + b"\n"


async def test_cancelled_request_gets_no_response(monkeypatch, written):
    """The spec forbids answering a request the client cancelled."""
    async def slow(msg):
        if msg["method"] == "tools/call":
            await asyncio.sleep(5)
        return None

    monkeypatch.setattr(server, "handle_request", slow)
    session = server._Session()
    session.receive(_line({"jsonrpc": "2.0", "id": 50, "method": "tools/call"}))
    await asyncio.sleep(0.02)
    session.receive(_line({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 50}}))
    await asyncio.wait_for(session.finish(), 1)
    assert written == [] and session.inflight == {}


# --- messages that are not proper requests -------------------------------------


@pytest.mark.parametrize("line, code", [
    (b"not json", -32700),
    (b"\xff\xfe", -32700),
    pytest.param(b"[" * 100_000, -32700, id="nested without end"),
    (b"1", -32600),
    (b"null", -32600),
    (b'"ping"', -32600),
    (b"[]", -32600),
    (b'{"jsonrpc": "2.0", "id": 1}', -32600),
    (b'{"jsonrpc": "2.0", "id": 1, "method": 5}', -32600),
    (b'{"jsonrpc": "2.0", "id": [1], "method": "ping"}', -32600),
    (b'{"jsonrpc": "2.0", "id": {}, "method": "ping"}', -32600),
    (b'{"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": [1]}', -32602),
    (b'{"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": ["x"]}}', -32602),
    (b'{"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "web_fetch", "arguments": [1]}}',
     -32602),
])
async def test_malformed_messages_are_answered_with_an_error(written, line, code):
    session = server._Session()
    session.receive(line)
    await session.finish()
    assert [m["error"]["code"] for m in written] == [code]


@pytest.mark.parametrize("line", [
    b'{"jsonrpc": "2.0", "method": "notifications/cancelled"}',
    b'{"jsonrpc": "2.0", "method": "notifications/cancelled", "params": [1]}',
    b'{"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": [1]}}',
    b'{"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": "unknown"}}',
    b'{"jsonrpc": "2.0", "id": 7, "result": {}}',
])
async def test_messages_that_need_no_answer_get_none(written, line):
    session = server._Session()
    session.receive(line)
    await session.finish()
    assert written == []


async def test_a_batch_is_answered_as_one_array(written):
    """Revision 2025-03-26, which this server offers, requires accepting batches."""
    session = server._Session()
    session.receive(_line([
        {"jsonrpc": "2.0", "id": "a", "method": "ping"},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        1,
        {"jsonrpc": "2.0", "id": "b", "method": "nope"},
    ]))
    session.receive(_line([{"jsonrpc": "2.0", "method": "notifications/initialized"}]))
    await session.finish()
    assert len(written) == 1, "a batch of notifications alone gets no answer"
    ping, invalid, unknown = written[0]
    assert (ping["id"], ping["result"]) == ("a", {})
    assert invalid["error"]["code"] == -32600
    assert (unknown["id"], unknown["error"]["code"]) == ("b", -32601)


def test_slow_fetches_do_not_hold_up_other_messages(site, tmp_path):
    """Two workers, four slow pages: everything after them must still be read."""
    site.pages["/slow"] = lambda handler: time.sleep(1.5)
    boot = ("import asyncio, concurrent.futures as f\nfrom netlens_mcp import server\n"
            "async def run():\n"
            "    asyncio.get_running_loop().set_default_executor(f.ThreadPoolExecutor(2))\n"
            "    await server.main()\n"
            "asyncio.run(run())")
    src = os.path.dirname(os.path.dirname(server.__file__))
    # The server is killed with fetches under way, so its temporary files go here.
    env = {**os.environ, "PYTHONPATH": src, **dict.fromkeys(("TMPDIR", "TEMP", "TMP"), str(tmp_path))}
    with subprocess.Popen([sys.executable, "-c", boot], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          env=env) as proc:
        def send(msg):
            proc.stdin.write(_line({"jsonrpc": "2.0", **msg}))
            proc.stdin.flush()

        send({"id": "ready", "method": "ping"})
        proc.stdout.readline()
        start = time.monotonic()
        for i in range(4):
            send({"id": i, "method": "tools/call",
                  "params": {"name": "web_fetch", "arguments": {"url": f"{site.url}/slow?{i}"}}})
        send({"id": "ping", "method": "ping"})
        first = json.loads(proc.stdout.readline())
        waited = time.monotonic() - start
        proc.kill()
    assert first["id"] == "ping" and waited < 1


# --- arguments -----------------------------------------------------------------


@pytest.mark.parametrize("tool, arguments, message", [
    ("web_fetch", {"url": "e.com", "mode": "summary"}, "'mode' must be one of article, full, raw, outline"),
    ("web_fetch", {"url": "e.com", "links": "all"}, "'links' must be one of inline, none"),
    ("web_fetch", {"url": 5}, "'url' must be a string"),
    ("web_fetch", {}, "web_fetch requires 'url'"),
    ("web_search", {"query": "q", "engine": "gogle"}, "searxng; got 'gogle'"),
    ("web_search", {"query": "q", "time_range": "hour"}, "'time_range' must be one of"),
])
async def test_arguments_are_checked_against_the_schema(tool, arguments, message):
    r = await server.handle_request({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                     "params": {"name": tool, "arguments": arguments}})
    assert r["error"]["code"] == -32602 and message in r["error"]["message"]


# --- what web_fetch returns -----------------------------------------------------


def test_links_resolve_against_the_address_after_a_redirect(site):
    site.redirect("/start", "/deep/dir/page")
    site.pages["/deep/dir/page"] = (200, {}, b"<main><p>See <a href='next'>next</a></p></main>")
    out = server.web_fetch({"url": site.url + "/start"})
    assert f"[next]({site.url}/deep/dir/next)" in out
    assert f"_Source: {site.url}/deep/dir/page_" in out


@pytest.mark.parametrize("content_type", ["text/plain; charset=utf-8", "text/markdown", "text/csv", "text/css",
                                          "application/json", "application/problem+json", ""])
def test_text_is_returned_as_it_is(site, content_type):
    body = "line one\n\n  indented |Vec[T]| *x*\n\tlast"
    if content_type:
        body += "\nif a < b and c > d: pass"
    site.pages["/t"] = (200, {"Content-Type": content_type}, body.encode())
    assert server.web_fetch({"url": site.url + "/t"}) == f"_Source: {site.url}/t_\n\n{body}"


FEED = """<?xml version="1.0" encoding="UTF-8"?>
<!-- made <by> hand --><!DOCTYPE rss [<!ENTITY x "<html>">]>
<rss version="2.0"><channel><title>Feed</title>
<item><title>First</title><link>https://e.example/1</link><description><![CDATA[<p>One</p>]]></description></item>
</channel></rss>"""


@pytest.mark.parametrize("content_type", ["application/rss+xml", "application/atom+xml; charset=utf-8", "text/xml",
                                          "application/xml", "application/vnd.example+xml", "text/html", ""])
def test_xml_that_is_not_html_is_returned_as_it_is(site, content_type):
    """An HTML parser drops the titles and the CDATA text of a feed."""
    site.pages["/feed"] = (200, {"Content-Type": content_type}, FEED.encode())
    for mode in ("article", "full"):
        assert server.web_fetch({"url": site.url + "/feed", "mode": mode}) == f"_Source: {site.url}/feed_\n\n{FEED}"
    assert "no headings" in server.web_fetch({"url": site.url + "/feed", "mode": "outline"})


def test_a_sitemap_without_a_declaration_is_returned_as_it_is(site):
    body = b"<urlset><url><loc>https://e.example/1</loc><priority>1</priority></url></urlset>"
    site.pages["/sitemap.xml"] = (200, {"Content-Type": "application/xml"}, body)
    assert server.web_fetch({"url": site.url + "/sitemap.xml"}).endswith(body.decode())


@pytest.mark.parametrize("content_type", ["application/xhtml+xml", "application/xml", "text/xml", "text/html", ""])
def test_xhtml_is_converted(site, content_type):
    body = ('<?xml version="1.0"?>\n<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.0 Strict//EN" "x.dtd">\n'
            '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>T</title></head><body><h1>Hi</h1></body></html>')
    site.pages["/x"] = (200, {"Content-Type": content_type}, body.encode())
    assert server.web_fetch({"url": site.url + "/x"}) == f"# T\n\n_Source: {site.url}/x_\n\n# Hi"


def test_a_piece_of_a_page_with_an_xml_declaration_is_converted(site):
    site.pages["/x"] = (200, {}, b"<?xml version='1.0'?><div><h1>Hi</h1></div>")
    assert server.web_fetch({"url": site.url + "/x"}).endswith("_\n\n# Hi")


@pytest.mark.parametrize("body, root", [
    ("<a/>", "a"), ("<x:Feed>", "feed"), ("", ""), ("no markup", ""), ("<!-- <a>", ""), ("<?xml", ""),
    ("<!DOCTYPE a", ""), ("<!DOCTYPE a [", ""), ("< a>", ""), ("<!DOCTYPE HTML><HTML>", "html"),
])
def test_the_root_of_a_document(body, root):
    assert server._xml_root(body) == root


@pytest.mark.parametrize("shape", ["<!-- -->", "<?a?>", "<!a>", "<!a[", "<!--", "<?", "<!"])
def test_finding_the_root_takes_time_in_proportion(shape):
    start = time.perf_counter()
    server._xml_root(shape * 200_000)
    assert time.perf_counter() - start < 5


# --- what a result says about itself ------------------------------------------------


@pytest.mark.parametrize("status", [201, 202, 203, 206, 302, 404, 503])
@pytest.mark.parametrize("mode", ["article", "raw", "outline"])
def test_any_status_but_200_is_reported(site, status, mode):
    site.pages["/s"] = (status, {}, b"<main><h1>Title</h1><p>Some text.</p></main>")
    assert f"warning: HTTP {status}" in server.web_fetch({"url": site.url + "/s", "mode": mode})
    site.pages["/ok"] = (200, {}, b"<main><h1>Title</h1><p>Some text.</p></main>")
    assert "warning" not in server.web_fetch({"url": site.url + "/ok", "mode": mode})


def test_the_status_is_reported_for_files_too(site):
    site.pages["/f.pdf"] = (403, {"Content-Type": "application/pdf"}, b"%PDF-1.5")
    out = server.web_fetch({"url": site.url + "/f.pdf"})
    assert out.startswith("_(warning: HTTP 403)_") and "a PDF document" in out


@pytest.mark.parametrize("content_type", ["text/html", "text/plain", "application/json", "application/xml", ""])
@pytest.mark.parametrize("mode", ["article", "full", "raw", "outline"])
def test_an_empty_response_says_so_once(site, content_type, mode):
    site.pages["/e"] = (200, {"Content-Type": content_type}, b" \n")
    out = server.web_fetch({"url": site.url + "/e", "mode": mode})
    assert out.count("the response has no text in it (2 characters)") == 1
    assert "No readable text" not in out


def test_a_small_page_without_text_says_so(site):
    """The challenge pages and app shells that get in the way are often this small."""
    body = b"<html><head><script>" + b"x" * 1000 + b"</script></head><body></body></html>"
    site.pages["/c"] = (202, {}, body)
    out = server.web_fetch({"url": site.url + "/c"})
    assert "warning: HTTP 202" in out
    assert f"No readable text was found in {len(body):,} characters of HTML" in out


def test_a_refresh_names_its_target_and_is_not_followed(site):
    site.pages["/r"] = (200, {}, b"<meta http-equiv='refresh' content='0; url=/en/'>")
    out = server.web_fetch({"url": site.url + "/r"})
    assert f"this page sends browsers on to {site.url}/en/, which was not followed" in out
    assert site.paths == ["/r"]


def test_what_article_mode_left_out_is_mentioned(site):
    links = "".join(f"<li><a href='/{i}'>A recommended title, number {i}</a>" for i in range(20))
    site.pages["/a"] = (200, {}, f"<main><p>{'Some prose here. ' * 100}</p><ul>{links}</ul></main>".encode())
    out = server.web_fetch({"url": site.url + "/a"})
    assert "_(note: 590 characters of text in blocks of links on this page were left out; mode='full'" in out
    full = server.web_fetch({"url": site.url + "/a", "mode": "full"})
    assert "note:" not in full and "number 19" in full


def test_the_tool_description_matches_full_mode():
    description = next(t["description"] for t in server.TOOLS if t["name"] == "web_fetch")
    assert "blocks of links included" in description and "hidden elements and ad slots" in description


def test_outline_and_section_work_on_raw_markdown(site):
    md = b"# Tool\n\nIntro\n\n## Install\n\n```\n# comment\n```\n\n## Use\n\nRun"
    site.pages["/README.md"] = (200, {"Content-Type": "text/plain"}, md)
    outline = server.web_fetch({"url": site.url + "/README.md", "mode": "outline"})
    assert "Install" in outline and "Use" in outline and "comment" not in outline
    section = server.web_fetch({"url": site.url + "/README.md", "section": "install"})
    assert section == "## Install\n\n```\n# comment\n```"


def test_data_files_have_no_headings(site):
    site.pages["/d.csv"] = (200, {"Content-Type": "text/csv"}, b"# id,name\n1,x")
    assert "no headings" in server.web_fetch({"url": site.url + "/d.csv", "mode": "outline"})


@pytest.mark.parametrize("mode", ["article", "full", "raw", "outline"])
def test_a_page_cut_at_the_size_limit_says_so(site, monkeypatch, mode):
    monkeypatch.setenv("NETLENS_MAX_BYTES", "2000")
    site.pages["/big"] = (200, {}, b"<main><h1>Top</h1><p>" + b"word " * 5000)
    out = server.web_fetch({"url": site.url + "/big", "mode": mode})
    assert "only its first 2,000 characters were read" in out
    site.pages["/small"] = (200, {}, b"<main><h1>Top</h1><p>word")
    assert "were read" not in server.web_fetch({"url": site.url + "/small", "mode": mode})


async def test_a_refused_address_is_an_error_result(internal):
    r = await server.handle_tool_call("web_fetch", {"url": internal.url + "/secret"})
    assert r["isError"] is True
    text = r["content"][0]["text"]
    assert "NETLENS_ALLOW_PRIVATE_HOSTS" in text and "INTERNAL" not in text


def test_a_direct_answer_is_not_reported_as_no_results(internal, monkeypatch, capsys):
    monkeypatch.setenv("NETLENS_SEARXNG_URL", internal.url)
    internal.pages["/search"] = (200, {"Content-Type": "application/json"},
                                 b'{"results": [], "answers": [{"answer": "2+2 = 4"}]}')
    payload = json.loads(server.web_search({"query": "2+2"}))
    assert payload == {"query": "2+2", "engine": "searxng", "results": [], "answers": ["2+2 = 4"]}
    assert server._cli(["search", "2+2"]) == 0
    assert capsys.readouterr().out == "2+2 = 4\n"


def test_searxng_is_suggested_only_when_it_is_not_in_use(monkeypatch):
    monkeypatch.setattr(server.search, "search_detailed", lambda *a: {
        "results": [], "engine": None, "attempts": [], "extras": {}})
    assert "NETLENS_SEARXNG_URL" in json.loads(server.web_search({"query": "q"}))["note"]
    monkeypatch.setenv("NETLENS_SEARXNG_URL", "http://searx.example")
    assert "SEARXNG" not in json.loads(server.web_search({"query": "q"}))["note"].upper()


# --- command line ----------------------------------------------------------------


def test_the_command_line_runs_the_same_code_as_the_tools(site, capsys):
    site.pages["/f.pdf"] = (200, {"Content-Type": "application/pdf"}, b"%PDF-1.5 junk")
    site.pages["/p"] = (404, {}, b"<main><h1>Gone</h1></main>")
    assert server._cli(["fetch", site.url + "/f.pdf"]) == 0
    assert "a PDF document" in capsys.readouterr().out
    assert server._cli(["outline", site.url + "/p"]) == 0
    out = capsys.readouterr().out
    assert "HTTP 404" in out and "- Gone" in out


def test_the_command_line_reports_failures(internal, capsys):
    assert server._cli(["fetch", internal.url]) == 1
    assert "error: Refused to fetch" in capsys.readouterr().err
    assert server._cli([]) == server._cli(["fetch"]) == server._cli(["delete", "x"]) == 2


# --- search arguments --------------------------------------------------------------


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
