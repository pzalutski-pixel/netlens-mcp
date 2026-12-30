"""Tests for the fetcher. Anything that involves a request runs against a real
server on this machine, once per transport."""

import os
import time
import tracemalloc

import pytest

from netlens_mcp import fetcher, guard


def test_charset_from_content_type_header():
    assert fetcher._charset_from("text/html; charset=windows-1251", b"") == "cp1251"
    assert fetcher._charset_from('text/html; charset="utf-16"', b"") == "utf-16-le"


def test_charset_from_meta_tag_when_no_header():
    head = b'<html><head><meta charset="iso-8859-1"></head>'
    assert fetcher._charset_from("", head) == "cp1252"
    head = b'<meta http-equiv="Content-Type" content="text/html; charset = koi8-r">'
    assert fetcher._charset_from("text/html", head) == "koi8-r"


def test_charset_defaults_to_utf8():
    assert fetcher._charset_from("", b"<html></html>") == "utf-8"


def test_decode_respects_declared_charset():
    # 'é' in latin-1 is 0xE9; decoding as utf-8 would mangle it.
    body = "café".encode("latin-1")
    assert fetcher._decode(body, "text/html; charset=latin-1") == "café"


def test_decode_bad_charset_falls_back_without_crashing():
    body = "hello".encode("utf-8")
    assert fetcher._decode(body, "text/html; charset=totally-bogus") == "hello"


def test_byte_order_mark_is_removed():
    assert fetcher._decode(b"\xef\xbb\xbf# Title", "text/plain") == "# Title"


@pytest.mark.parametrize("label, codec, text", [
    ("iso-8859-1", "cp1252", "\u201cIt\u2019s 5\u20ac\u201d \u2013 caf\u00e9"),
    ("us-ascii", "cp1252", "\u201cquoted\u201d"),
    ("ISO_8859-1:1987", "cp1252", "\u2019"),
    ("iso-8859-9", "cp1254", "\u201c\u015f\u201d"),
    ("gb2312", "gbk", "\u6731\u9555\u57fa"),
    ("shift_jis", "cp932", "\u2460\u9ad9"),
    ("ks_c_5601-1987", "cp949", "\ub620"),
    ("tis-620", "cp874", "\u201c\u0e01\u201d"),
    ("x-cp1251", "cp1251", "\u041f\u0440\u0438"),
    ("iso88592", "iso8859-2", "\u0142"),
    ("utf8", "utf-8", "\u0142"),
])
def test_charset_labels_mean_what_they_mean_to_browsers(label, codec, text):
    """Pages labelled iso-8859-1 are written in windows-1252, and so on."""
    body = text.encode(codec)
    assert fetcher._decode(body, f"text/html; charset={label}") == text
    assert fetcher._decode(b"<meta charset=" + label.encode() + b">" + body, "text/html").endswith(text)


def test_an_xml_declaration_names_the_charset():
    body = "<?xml version='1.0' encoding='windows-1251'?><a>\u041f\u0440\u0438</a>".encode("cp1251")
    assert "\u041f\u0440\u0438" in fetcher._decode(body, "application/rss+xml")


@pytest.mark.parametrize("mark, codec", [
    (b"\xff\xfe", "utf-16-le"), (b"\xfe\xff", "utf-16-be"), (b"\xef\xbb\xbf", "utf-8"),
])
@pytest.mark.parametrize("content_type", ["text/plain", "text/html; charset=iso-8859-1"])
def test_a_byte_order_mark_wins_over_any_label(mark, codec, content_type):
    assert fetcher._decode(mark + "h\u00e9llo".encode(codec), content_type) == "h\u00e9llo"


@pytest.mark.parametrize("label", [
    "punycode", "idna", "rot13", "hex", "unicode_escape", "utf-7", "bogus", "..", "utf-16"])
def test_labels_that_are_no_charset_of_a_page(label):
    """The next source is used: here what the page itself says, and then utf-8."""
    page = f"<meta charset={label}>caf\u00e9".encode()
    assert fetcher._decode(page, "text/html").endswith("caf\u00e9")
    if label != "utf-16":
        page = b"<meta charset=windows-1251>" + "\u041f".encode("cp1251")
        assert fetcher._decode(page, f"text/html; charset={label}").endswith("\u041f")


# --- URLs -------------------------------------------------------------------


@pytest.mark.parametrize("given, sent", [
    ("example.com/page", "https://example.com/page"),
    ("localhost:3000/x", "https://localhost:3000/x"),
    ("//example.com/x", "https://example.com/x"),
    ("  http://example.com/a b?q=c d ", "http://example.com/a%20b?q=c%20d"),
    ("https://example.com/%7Eme/%20", "https://example.com/%7Eme/%20"),
    ("https://example.com/caf\u00e9?q=\u00fc", "https://example.com/caf%C3%A9?q=%C3%BC"),
    ("https://b\u00fccher.example:8080/", "https://xn--bcher-kva.example:8080/"),
    ("https://example.com/x?a[]=1&b={2}#frag", "https://example.com/x?a[]=1&b=%7B2%7D#frag"),
    ("HTTP://Example.COM:0080", "http://example.com:80"),
    ("http://my_host.example/", "http://my_host.example/"),
    ("http://example.com./", "http://example.com./"),
    ("http://me:p%40ss@example.com/", "http://me:p%40ss@example.com/"),
    ("http://a@b@example.com/", "http://a%40b@example.com/"),
    ("http://ex%61mple.com/", "http://example.com/"),
    ("http://[2606:4700:4700::1111]:8080/", "http://[2606:4700:4700::1111]:8080/"),
    ("http://0x8.8.2056/", "http://8.8.8.8/"),
    ("http://example.com/\\@other.example", "http://example.com/%5C@other.example"),
])
def test_urls_are_normalized(given, sent):
    assert fetcher._normalize(given) == sent


@pytest.mark.parametrize("url", ["file:///etc/passwd", "ftp://example.com/x", "gopher://example.com"])
def test_other_schemes_are_refused(url):
    with pytest.raises(ValueError, match="Only http and https"):
        fetcher.fetch(url)


@pytest.mark.parametrize("host", [
    "", ":80", "me@", "a..b", ".example.com", "exam ple.com", "example.com\\", "exam\tple.com", "example.com%00",
    "example.com%20", "example.com%2f", "example.com%3a80", "%2565xample.com", "%ff.example", "ex*mple.com",
    "example.com\uff0fx", "example.com:http", "example.com:0", "example.com:65536", "example.com:80:80",
    "1.2.3.256", "1.2.3.4.5", "example.1", "[::1", "::1", "[::1]x", "[example.com]", "[fe80::1%25eth0]",
    "x" * 64 + ".example",
])
def test_what_is_not_a_host_is_refused(host):
    with pytest.raises(ValueError, match="Not a valid host"):
        fetcher.fetch(f"http://{host}/")


def test_brackets_and_braces_are_sent_as_one_request(transport, site):
    """curl expands [1-3] and {a,b} into several requests unless told not to."""
    site.pages["/x"] = (200, {}, b"page")
    for query in ("a[]=1", "r=[1-3]", "s={a,b}"):
        site.requests.clear()
        assert fetcher.fetch(f"{site.url}/x?{query}")["html"] == "page"
        assert len(site.requests) == 1


# --- responses --------------------------------------------------------------


def test_fetch_reports_what_the_server_sent(transport, site):
    site.pages["/p"] = (200, {"Content-Type": "text/html; charset=latin-1"}, "café".encode("latin-1"))
    assert fetcher.fetch(site.url + "/p") == {
        "url": site.url + "/p", "requested_url": site.url + "/p", "status": 200,
        "content_type": "text/html; charset=latin-1", "html": "café", "truncated": False}
    headers = site.requests[0][1]
    assert headers["User-Agent"] == fetcher.USER_AGENT
    assert headers["Accept-Language"] == fetcher.HEADERS["Accept-Language"]


@pytest.mark.parametrize("status", [403, 404, 429, 503])
def test_error_statuses_are_returned_with_their_page(transport, site, status):
    site.pages["/e"] = (status, {}, b"error page")
    res = fetcher.fetch(site.url + "/e")
    assert (res["status"], res["html"]) == (status, "error page")


def test_body_text_cannot_pass_for_metadata(transport, site):
    body = b"text\n__NETLENS_META__\t404\ttext/plain\nHTTP/1.1 500 No\r\nContent-Type: image/png\r\n\r\n"
    site.pages["/m"] = (200, {}, body)
    res = fetcher.fetch(site.url + "/m")
    assert res["status"] == 200 and res["content_type"].startswith("text/html")
    assert res["html"] == body.decode()


def test_interim_responses_and_trailers_are_not_the_status():
    dump = (b"HTTP/1.1 103 Early Hints\r\nLink: </a.css>\r\n\r\n"
            b"HTTP/2 200 \r\ncontent-type: text/plain\r\nlocation: \r\n\r\nx-checksum: 1\r\n\r\n")
    status, headers = fetcher._parse_header_dump(dump)
    assert status == 200 and headers["content-type"] == "text/plain"


def test_credentials_in_the_url_are_sent(transport, site):
    site.pages["/p"] = (200, {}, b"ok")
    fetcher.fetch(site.url.replace("://", "://me:p%40ss@") + "/p")
    assert site.requests[0][1]["Authorization"] == "Basic bWU6cEBzcw=="


# --- redirects --------------------------------------------------------------


def test_redirects_are_followed_to_the_final_url(transport, site):
    site.redirect("/old/start", "../new/page?x=1")
    site.redirect("/new/page", f"{site.url}/final/")
    site.pages["/final/"] = (200, {}, b"arrived")
    res = fetcher.fetch(site.url + "/old/start")
    assert res["html"] == "arrived"
    assert res["url"] == site.url + "/final/"
    assert res["requested_url"] == site.url + "/old/start"
    assert site.paths == ["/old/start", "/new/page?x=1", "/final/"]


def test_cookies_are_kept_across_redirects(transport, site):
    """Sites that bounce through a cookie-setting page need this to let a reader in."""
    site.redirect("/enter", "/page", **{"Set-Cookie": "seen=yes; Path=/"})
    site.pages["/page"] = (200, {}, b"welcome")
    fetcher.fetch(site.url + "/enter")
    assert site.requests[1][1].get("Cookie") == "seen=yes"
    # and they do not outlive the fetch
    fetcher.fetch(site.url + "/page")
    assert "Cookie" not in site.requests[2][1]


def test_a_redirect_may_name_its_target_in_utf8(transport, site):
    site.redirect("/go", "/caf\u00e9")
    site.pages["/caf%C3%A9"] = (200, {}, b"found")
    assert fetcher.fetch(site.url + "/go")["html"] == "found"


def test_a_redirect_loop_ends(transport, site, monkeypatch):
    monkeypatch.setattr(fetcher, "_MAX_REDIRECTS", 3)
    site.redirect("/loop", "/loop")
    with pytest.raises(fetcher.TransportError, match="3 redirects"):
        fetcher.fetch(site.url + "/loop")
    assert len(site.requests) == 4


def test_redirect_to_another_scheme_is_refused(transport, site):
    site.redirect("/f", "file:///etc/passwd")
    with pytest.raises(ValueError, match="Only http and https"):
        fetcher.fetch(site.url + "/f")


def test_redirect_status_without_a_location_is_returned(transport, site):
    site.pages["/odd"] = (302, {}, b"no location")
    assert fetcher.fetch(site.url + "/odd")["status"] == 302


def test_the_timeout_covers_the_whole_redirect_chain(transport, site):
    def slow_hop(handler):
        time.sleep(0.4)
        handler.send_response(302)
        handler.send_header("Location", "/hop")
        handler.send_header("Content-Length", "0")
        handler.end_headers()

    site.pages["/hop"] = slow_hop
    start = time.monotonic()
    with pytest.raises(fetcher.TransportError):
        fetcher.fetch(site.url + "/hop", timeout=1)
    assert time.monotonic() - start < 3


def test_temporary_files_are_removed(transport, site, internal, monkeypatch, tmp_path):
    monkeypatch.setattr(fetcher.tempfile, "tempdir", str(tmp_path))
    site.pages["/p"] = (200, {}, b"ok")
    site.redirect("/bad", internal.url)
    fetcher.fetch(site.url + "/p")
    with pytest.raises(guard.BlockedAddress):
        fetcher.fetch(site.url + "/bad")
    assert os.listdir(tmp_path) == []


# --- size limit -------------------------------------------------------------


def test_the_default_limit_is_10_mb(monkeypatch):
    assert fetcher._default_max_bytes() == 10 * 1024 * 1024
    monkeypatch.setenv("NETLENS_MAX_BYTES", "4096")
    assert fetcher._default_max_bytes() == 4096
    monkeypatch.setenv("NETLENS_MAX_BYTES", "lots")
    assert fetcher._default_max_bytes() == 10 * 1024 * 1024


def test_reading_stops_at_the_limit(transport, site, monkeypatch):
    """The limit has to stop the download, not trim it afterwards: otherwise one
    endless response still fills the memory."""
    sent = []

    def endless(handler):
        handler.send_response(200)
        handler.send_header("Content-Type", "text/plain")
        handler.end_headers()
        for _ in range(64):
            handler.wfile.write(b"x" * 1024 * 1024)
            sent.append(1)

    site.pages["/big"] = endless
    monkeypatch.setenv("NETLENS_MAX_BYTES", "1000000")
    tracemalloc.start()
    try:
        res = fetcher.fetch(site.url + "/big")
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert res["truncated"] is True and len(res["html"]) == 1_000_000
    assert (res["status"], res["content_type"]) == (200, "text/plain")
    assert peak < 8 * 1024 * 1024
    assert len(sent) < 64, "the server should have been cut off"


def test_a_page_exactly_at_the_limit_is_complete(transport, site, monkeypatch):
    monkeypatch.setenv("NETLENS_MAX_BYTES", "10")
    site.pages["/ten"] = (200, {}, b"0123456789")
    res = fetcher.fetch(site.url + "/ten")
    assert res["html"] == "0123456789" and res["truncated"] is False


# --- cache ------------------------------------------------------------------


def test_repeat_fetch_is_served_from_cache(site, monkeypatch):
    monkeypatch.setenv("NETLENS_CACHE_TTL", "300")
    site.pages["/page"] = (200, {}, b"cached")
    a = fetcher.fetch(site.url + "/page")
    b = fetcher.fetch(site.url + "/page")
    assert a == b and len(site.requests) == 1, "second read should not hit the network"
    # and an explicit bypass still does
    fetcher.fetch(site.url + "/page", use_cache=False)
    assert len(site.requests) == 2


def test_non_200_is_not_cached(site, monkeypatch):
    monkeypatch.setenv("NETLENS_CACHE_TTL", "300")
    site.pages["/x"] = (429, {}, b"blocked")
    fetcher.fetch(site.url + "/x")
    fetcher.fetch(site.url + "/x")
    assert len(site.requests) == 2, "a rate-limit response must not be cached as the page"


def test_the_caller_decides_what_is_worth_caching(site, monkeypatch):
    monkeypatch.setenv("NETLENS_CACHE_TTL", "300")
    site.pages["/s"] = (200, {}, b"empty")
    fetcher.fetch(site.url + "/s", cacheable=lambda res: "hit" in res["html"])
    site.pages["/s"] = (200, {}, b"hit")
    for _ in range(2):
        assert fetcher.fetch(site.url + "/s", cacheable=lambda res: "hit" in res["html"])["html"] == "hit"
    assert len(site.requests) == 2


# --- failures and retries ---------------------------------------------------




def test_transient_failure_is_retried(transport, site, monkeypatch):
    monkeypatch.setattr(fetcher.time, "sleep", lambda s: None)

    def cut_short_once(handler):
        site.pages["/p"] = (200, {}, b"complete")
        handler.send_response(200)
        handler.send_header("Content-Length", "100")
        handler.end_headers()
        handler.wfile.write(b"part")
        handler.close_connection = True

    site.pages["/p"] = cut_short_once
    assert fetcher.fetch(site.url + "/p")["html"] == "complete"
    assert len(site.requests) == 2


def test_a_timeout_is_not_retried(transport, site):
    """The wait was already spent once; a retry would double the stall."""
    site.pages["/hang"] = lambda handler: time.sleep(1.5)
    start = time.monotonic()
    with pytest.raises(fetcher.TransportError):
        fetcher.fetch(site.url + "/hang", timeout=0.5)
    assert len(site.requests) == 1 and time.monotonic() - start < 1.5


def test_a_server_that_drips_cannot_outlast_the_timeout(transport, site):
    def drip(handler):
        handler.send_response(200)
        handler.end_headers()
        for _ in range(30):
            handler.wfile.write(b"x")
            time.sleep(0.1)

    site.pages["/drip"] = drip
    start = time.monotonic()
    with pytest.raises(fetcher.TransportError):
        fetcher.fetch(site.url + "/drip", timeout=0.6)
    assert time.monotonic() - start < 2


def test_unknown_host_is_not_retried(monkeypatch):
    lookups = []

    def lookup(host, port):
        lookups.append(host)
        raise OSError("no such host")

    monkeypatch.setattr(guard, "_lookup", lookup)
    with pytest.raises(guard.UnresolvedHost):
        fetcher.fetch("https://nope.invalid")
    assert len(lookups) == 1, "a name that does not resolve will not resolve on retry"


def test_a_proxy_password_does_not_appear_in_errors(monkeypatch, dns):
    if not fetcher._find_curl():
        pytest.skip("curl is not installed")
    monkeypatch.setenv("http_proxy", "nonsense://me:hunter2@proxy.example:1")
    with pytest.raises(fetcher.TransportError) as e:
        fetcher.fetch("http://site.example/")
    assert "hunter2" not in str(e.value)


def test_a_failed_connection_names_the_host_that_was_asked_for(transport, site, dns):
    dns["site.example"] = ["127.0.0.1"]
    site.close()
    with pytest.raises(fetcher.TransportError) as e:
        fetcher.fetch(f"http://site.example:{site.port}/", retries=0)
    assert "pinned" not in str(e.value)
    if transport == "curl":
        assert "site.example" in str(e.value)


def test_requests_to_one_host_are_spaced(monkeypatch, dns):
    monkeypatch.setenv("NETLENS_HOST_DELAY", "0.2")
    slept = []
    monkeypatch.setattr(fetcher.time, "sleep", lambda s: slept.append(s))
    monkeypatch.setattr(fetcher, "_follow", lambda url, *a: (
        url, fetcher._Response(200, "text/html", "", b"x", False)))
    fetcher.fetch("https://same-host.example/a")
    fetcher.fetch("https://same-host.example/b")
    assert slept and slept[-1] > 0, "second request to the same host should wait"
    fetcher.fetch("https://other-host.example/a")
    assert len(slept) == 1, "a different host should not be delayed"


def test_connect_timeout_bounds_an_unreachable_host(transport, monkeypatch, dns):
    """A host that never answers must not stall the caller for the full timeout."""
    dns["dead.example"] = ["192.0.2.1"]            # reserved for documentation: nothing answers
    monkeypatch.setenv("NETLENS_ALLOW_PRIVATE_HOSTS", "192.0.2.1")
    start = time.monotonic()
    with pytest.raises(fetcher.TransportError):
        fetcher.fetch("http://dead.example/", timeout=20, connect_timeout=0.5, retries=0)
    assert time.monotonic() - start < 5
