"""Shared test setup.

The fetcher keeps process-wide state — a response cache and a per-host timestamp
used for politeness spacing. Left alone, one test's fetch is served to the next
from cache, or delays it, which shows up later as a failure that has nothing to
do with the test that reports it. Every test starts from a clean slate, and
opts in to caching or spacing explicitly when that is what it is testing.

Nothing here reaches the internet. Name lookups are answered from a table, and
pages come from servers on this machine.
"""

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from netlens_mcp import fetcher, guard

PUBLIC_IP = "93.184.216.34"


@pytest.fixture(autouse=True)
def isolate_fetcher_state(monkeypatch):
    fetcher._CACHE.clear()
    fetcher._LAST_HIT.clear()
    monkeypatch.setenv("NETLENS_CACHE_TTL", "0")
    monkeypatch.setenv("NETLENS_HOST_DELAY", "0")
    for name in ("NETLENS_ALLOW_PRIVATE_HOSTS", "NETLENS_MAX_BYTES", "NETLENS_SEARCH_ENGINE",
                 "NETLENS_SEARXNG_URL", "NETLENS_SEARXNG_TIMEOUT"):
        monkeypatch.delenv(name, raising=False)
    for scheme in ("http", "https", "all", "no"):
        monkeypatch.delenv(f"{scheme}_proxy", raising=False)
        monkeypatch.delenv(f"{scheme}_proxy".upper(), raising=False)
    yield
    fetcher._CACHE.clear()
    fetcher._LAST_HIT.clear()


@pytest.fixture(autouse=True)
def dns(monkeypatch):
    """Host name -> addresses. Names ending in .example or .com get a public
    address by default; numeric hosts and localhost go to the system resolver,
    which answers those without a network."""
    table: dict[str, list[str]] = {}
    system = guard._lookup

    def lookup(host, port):
        if host in table:
            return table[host]
        if host.endswith((".example", ".com")):
            return [PUBLIC_IP]
        if ("." + host).endswith(".localhost") or host.replace(".", "").isalnum() and host[0].isdigit() or ":" in host:
            return system(host, port)
        raise OSError(f"unknown host {host}")

    monkeypatch.setattr(guard, "_lookup", lookup)
    return table


class Site:
    """A web server on 127.0.0.1. `pages` maps a path to (status, headers, body)
    or to a function that writes the reply itself; `requests` records what came in."""

    def __init__(self):
        self.pages = {}
        self.requests = []
        site = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                site.requests.append((self.path, dict(self.headers)))
                page = site.pages.get(self.path.split("?")[0], (404, {}, b"not found"))
                try:
                    if callable(page):
                        return page(self)
                    status, headers, body = page
                    self.send_response(status)
                    for name, value in {"Content-Type": "text/html; charset=utf-8", **headers}.items():
                        self.send_header(name, value)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                except OSError:
                    pass               # the client stopped reading

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_port
        self.url = f"http://127.0.0.1:{self.port}"
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()

    @property
    def paths(self):
        return [path for path, _ in self.requests]

    def redirect(self, path, location, status=302, **headers):
        raw = location.encode("utf-8").decode("latin-1")     # headers go out as these bytes
        self.pages[path] = (status, {"Location": raw, **headers}, b"moved")

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def site(monkeypatch):
    """A server the reader is allowed to fetch from."""
    s = Site()
    monkeypatch.setenv("NETLENS_ALLOW_PRIVATE_HOSTS", f"127.0.0.1:{s.port}")
    yield s
    s.close()


@pytest.fixture
def internal():
    """A server the reader is NOT allowed to fetch from."""
    s = Site()
    s.pages["/"] = s.pages["/secret"] = (200, {}, b"INTERNAL SECRET")
    yield s
    s.close()


@pytest.fixture(params=["curl", "urllib"])
def transport(request, monkeypatch):
    """Run the test once per transport."""
    if request.param == "urllib":
        monkeypatch.setattr(fetcher.shutil, "which", lambda name: None)
    elif not fetcher.shutil.which("curl"):
        pytest.skip("curl is not installed")
    return request.param
