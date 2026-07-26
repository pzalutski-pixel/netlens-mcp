"""Tests for the fetcher's pure helpers and URL handling (no network)."""

from netlens_mcp import fetcher


def test_charset_from_content_type_header():
    assert fetcher._charset_from("text/html; charset=Shift_JIS", b"") == "Shift_JIS"


def test_charset_from_meta_tag_when_no_header():
    head = b'<html><head><meta charset="iso-8859-1"></head>'
    assert fetcher._charset_from("", head).lower() == "iso-8859-1"


def test_charset_defaults_to_utf8():
    assert fetcher._charset_from("", b"<html></html>") == "utf-8"


def test_decode_respects_declared_charset():
    # 'é' in latin-1 is 0xE9; decoding as utf-8 would mangle it.
    body = "café".encode("latin-1")
    assert fetcher._decode(body, "text/html; charset=latin-1") == "café"


def test_decode_bad_charset_falls_back_without_crashing():
    body = "hello".encode("utf-8")
    assert fetcher._decode(body, "text/html; charset=totally-bogus") == "hello"


def test_fetch_adds_https_scheme(monkeypatch):
    seen = {}

    def fake_curl(url, timeout, max_bytes, connect_timeout=None):
        seen["url"] = url
        return ("<html>ok</html>", 200, "text/html; charset=utf-8", False)

    monkeypatch.setattr(fetcher, "_via_curl", fake_curl)
    res = fetcher.fetch("example.com/page")
    assert seen["url"] == "https://example.com/page"
    assert res["status"] == 200
    assert res["html"] == "<html>ok</html>"
    assert res["truncated"] is False


def test_fetch_falls_back_to_urllib_when_curl_absent(monkeypatch):
    monkeypatch.setattr(fetcher, "_via_curl", lambda *a, **k: None)
    monkeypatch.setattr(fetcher, "_via_urllib", lambda url, t, mb: ("<html>via urllib</html>", 200, "text/html", False))
    res = fetcher.fetch("https://example.com")
    assert res["html"] == "<html>via urllib</html>"


def _no_side_effects(monkeypatch):
    """Disable cache and politeness so a test measures only what it targets."""
    monkeypatch.setenv("NETLENS_CACHE_TTL", "0")
    monkeypatch.setenv("NETLENS_HOST_DELAY", "0")


def test_response_size_is_capped_by_default(monkeypatch):
    """Without a ceiling one huge response can exhaust memory."""
    _no_side_effects(monkeypatch)
    seen = {}

    def fake_curl(url, timeout, max_bytes, connect_timeout=None):
        seen["max_bytes"] = max_bytes
        return ("<html>ok</html>", 200, "text/html", False)

    monkeypatch.setattr(fetcher, "_via_curl", fake_curl)
    fetcher.fetch("https://example.com")
    assert seen["max_bytes"] == 10 * 1024 * 1024

    monkeypatch.setenv("NETLENS_MAX_BYTES", "4096")
    fetcher.fetch("https://example.com")
    assert seen["max_bytes"] == 4096


def test_repeat_fetch_is_served_from_cache(monkeypatch):
    monkeypatch.setenv("NETLENS_CACHE_TTL", "300")
    monkeypatch.setenv("NETLENS_HOST_DELAY", "0")
    fetcher._CACHE.clear()
    calls = []

    def fake_curl(url, timeout, max_bytes, connect_timeout=None):
        calls.append(url)
        return ("<html>cached</html>", 200, "text/html", False)

    monkeypatch.setattr(fetcher, "_via_curl", fake_curl)
    a = fetcher.fetch("https://example.com/page")
    b = fetcher.fetch("https://example.com/page")
    assert a["html"] == b["html"] == "<html>cached</html>"
    assert len(calls) == 1, "second read should not hit the network"
    # and an explicit bypass still does
    fetcher.fetch("https://example.com/page", use_cache=False)
    assert len(calls) == 2


def test_non_200_is_not_cached(monkeypatch):
    monkeypatch.setenv("NETLENS_CACHE_TTL", "300")
    monkeypatch.setenv("NETLENS_HOST_DELAY", "0")
    fetcher._CACHE.clear()
    calls = []

    def fake_curl(url, timeout, max_bytes, connect_timeout=None):
        calls.append(url)
        return ("blocked", 429, "text/html", False)

    monkeypatch.setattr(fetcher, "_via_curl", fake_curl)
    fetcher.fetch("https://example.com/x")
    fetcher.fetch("https://example.com/x")
    assert len(calls) == 2, "a rate-limit response must not be cached as the page"


def test_transient_failure_is_retried(monkeypatch):
    _no_side_effects(monkeypatch)
    attempts = []

    def flaky(url, timeout, max_bytes, connect_timeout=None):
        attempts.append(1)
        if len(attempts) == 1:
            raise RuntimeError("curl error (56): recv failure: connection reset")
        return ("<html>ok</html>", 200, "text/html", False)

    monkeypatch.setattr(fetcher, "_via_curl", flaky)
    monkeypatch.setattr(fetcher.time, "sleep", lambda s: None)
    assert fetcher.fetch("https://example.com")["html"] == "<html>ok</html>"
    assert len(attempts) == 2


def test_permanent_failure_is_not_retried(monkeypatch):
    _no_side_effects(monkeypatch)
    attempts = []

    def dns_fail(url, timeout, max_bytes, connect_timeout=None):
        attempts.append(1)
        raise RuntimeError("curl error (6): Could not resolve host")

    monkeypatch.setattr(fetcher, "_via_curl", dns_fail)
    try:
        fetcher.fetch("https://nope.invalid")
    except RuntimeError:
        pass
    assert len(attempts) == 1, "a name that does not resolve will not resolve on retry"


def test_requests_to_one_host_are_spaced(monkeypatch):
    monkeypatch.setenv("NETLENS_CACHE_TTL", "0")
    monkeypatch.setenv("NETLENS_HOST_DELAY", "0.2")
    fetcher._LAST_HIT.clear()
    slept = []
    monkeypatch.setattr(fetcher.time, "sleep", lambda s: slept.append(s))
    monkeypatch.setattr(fetcher, "_via_curl",
                        lambda *a, **k: ("<html>x</html>", 200, "text/html", False))
    fetcher.fetch("https://same-host.example/a")
    fetcher.fetch("https://same-host.example/b")
    assert slept and slept[-1] > 0, "second request to the same host should wait"
    fetcher.fetch("https://other-host.example/a")
    assert len(slept) == 1, "a different host should not be delayed"


def test_connect_timeout_bounds_an_unreachable_host(monkeypatch):
    """A host that never answers must not stall the caller for the full timeout."""
    seen = {}

    def fake_curl(url, timeout, max_bytes, connect_timeout=None):
        seen["timeout"], seen["connect"] = timeout, connect_timeout
        return ("<html>ok</html>", 200, "text/html", False)

    monkeypatch.setattr(fetcher, "_via_curl", fake_curl)
    fetcher.fetch("https://example.com", timeout=30, connect_timeout=3)
    assert seen == {"timeout": 30, "connect": 3}


def test_urllib_fallback_uses_the_smaller_bound(monkeypatch):
    """urllib has no separate connect timeout, so the tighter bound must win."""
    seen = {}

    def fake_urllib(url, timeout, max_bytes):
        seen["timeout"] = timeout
        return ("<html>x</html>", 200, "text/html", False)

    monkeypatch.setattr(fetcher, "_via_curl", lambda *a, **k: None)
    monkeypatch.setattr(fetcher, "_via_urllib", fake_urllib)
    fetcher.fetch("https://example.com", timeout=30, connect_timeout=3)
    assert seen["timeout"] == 3
