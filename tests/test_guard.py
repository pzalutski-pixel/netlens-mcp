"""Tests for the address guard: what may be fetched, and that nothing gets around it."""

import pytest

from netlens_mcp import fetcher, guard

ALLOW = "NETLENS_ALLOW_PRIVATE_HOSTS"


@pytest.mark.parametrize("address", [
    "127.0.0.1", "10.1.2.3", "172.16.0.1", "192.168.1.1", "169.254.169.254", "0.0.0.0",
    "100.64.0.1", "192.0.0.8", "192.0.2.1", "192.88.99.1", "198.18.0.1", "224.0.0.1",
    "240.0.0.1", "255.255.255.255",
    "::1", "::", "fe80::1", "fe80::1%eth0", "fc00::1", "fec0::1", "ff02::1", "2001:db8::1", "3fff::1",
    "::ffff:127.0.0.1", "::ffff:0:10.0.0.1", "64:ff9b::192.168.1.1", "64:ff9b:1::1",
    "2002:7f00:1::", "2002:c0a8:101::1", "2001:0:4136:e378:8000:63bf:3fff:fdd2", "::127.0.0.1",
])
def test_non_public_addresses(address):
    assert not guard.is_public(address)


@pytest.mark.parametrize("address", [
    "93.184.216.34", "8.8.8.8", "2606:4700:4700::1111", "::ffff:8.8.8.8", "64:ff9b::8.8.8.8", "2002:808:808::1",
])
def test_public_addresses(address):
    assert guard.is_public(address)


@pytest.mark.parametrize("host", [
    "127.0.0.1", "2130706433", "0x7f000001", "0x7f.1", "127.1", "0177.0.0.1", "[::1]",
    "[::ffff:127.0.0.1]", "[::ffff:7f00:1]", "localhost", "LOCALHOST", "localhost.", "169.254.169.254",
])
def test_every_spelling_of_a_private_host_is_refused(host):
    with pytest.raises(guard.BlockedAddress) as e:
        guard.check(f"http://{host}/")
    assert ALLOW in str(e.value)


def test_a_public_name_is_approved_with_its_addresses(dns):
    dns["site.example"] = ["93.184.216.34", "2606:4700:4700::1111"]
    target = guard.check("https://site.example/x")
    assert target == ("site.example", 443, ("93.184.216.34", "2606:4700:4700::1111"))


def test_a_name_that_also_answers_with_a_private_address_is_refused(dns):
    dns["mixed.example"] = ["93.184.216.34", "10.0.0.5"]
    with pytest.raises(guard.BlockedAddress, match="mixed.example.*10.0.0.5"):
        guard.check("http://mixed.example/")


def test_unknown_name_is_reported_as_such():
    with pytest.raises(guard.UnresolvedHost, match="nope.invalid"):
        guard.check("http://nope.invalid/")


def test_a_resolver_that_hangs_is_abandoned(monkeypatch):
    import time
    monkeypatch.setattr(guard, "_lookup", lambda h, p: time.sleep(5))
    start = time.monotonic()
    with pytest.raises(guard.UnresolvedHost, match="Timed out"):
        guard.check("http://slow.example/", timeout=0.05)
    assert time.monotonic() - start < 2


@pytest.mark.parametrize("entries, url", [
    ("10.0.0.5", "http://10.0.0.5/"),
    ("10.0.0.5", "http://10.0.0.5:8080/"),
    ("10.0.0.5:8080", "http://10.0.0.5:8080/"),
    ("10.0.0.0/8", "http://10.9.9.9/"),
    ("10.0.0.0/8", "http://wiki.example/"),                     # matched on the resolved address
    ("[::1]:3000", "http://[::1]:3000/"),
    ("::1", "http://[::1]/"),
    ("wiki.example", "http://wiki.example:81/"),
    ("WIKI.example.:81", "http://wiki.example:81/"),
    ("other, wiki.example ,", "http://wiki.example/"),
    ("10.0.0.5", "http://[::ffff:10.0.0.5]/"),
    ("*", "http://169.254.169.254/"),
])
def test_allow_list_admits(monkeypatch, dns, entries, url):
    dns["wiki.example"] = ["10.1.1.1"]
    monkeypatch.setenv(ALLOW, entries)
    assert guard.check(url).addresses


@pytest.mark.parametrize("entries, url", [
    ("", "http://10.0.0.5/"),
    ("10.0.0.5:8080", "http://10.0.0.5/"),                      # other port
    ("10.0.0.0/8", "http://192.168.1.1/"),
    ("wiki.example", "http://sub.wiki.example/"),               # exact names only
    ("wiki.example", "http://10.1.1.1/"),                       # a name does not admit its address
    # Entries that are not understood admit nothing.
    ("*.example", "http://wiki.example/"),
    ("10.0.0.5/8", "http://10.0.0.5/"),
    ("10.0.0.5:", "http://10.0.0.5/"),
    ("10.0.0.5:http", "http://10.0.0.5/"),
    ("10.0.0.5:0", "http://10.0.0.5/"),
    ("10.0.0.5:99999", "http://10.0.0.5/"),
    ("[10.0.0", "http://10.0.0.5/"),
    ("http://10.0.0.5", "http://10.0.0.5/"),
    ("**", "http://10.0.0.5/"),
])
def test_allow_list_does_not_admit(monkeypatch, dns, entries, url):
    dns["wiki.example"] = dns["sub.wiki.example"] = ["10.1.1.1"]
    monkeypatch.setenv(ALLOW, entries)
    with pytest.raises(guard.BlockedAddress):
        guard.check(url)


def test_refusal_names_entries_it_could_not_read(monkeypatch):
    monkeypatch.setenv(ALLOW, "*.lan")
    with pytest.raises(guard.BlockedAddress, match=r"not understood: \*\.lan"):
        guard.check("http://10.0.0.5/")


# --- through the fetcher, on both transports --------------------------------


def test_direct_request_to_a_private_address_is_refused(transport, internal):
    with pytest.raises(guard.BlockedAddress):
        fetcher.fetch(internal.url + "/secret")
    assert internal.requests == [], "nothing may be sent before the check"


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_redirect_to_a_private_address_is_refused(transport, site, internal, status):
    site.redirect("/go", internal.url + "/secret", status)
    with pytest.raises(guard.BlockedAddress):
        fetcher.fetch(site.url + "/go")
    assert site.paths == ["/go"] and internal.requests == []


def test_later_redirect_hops_are_checked_too(transport, site, internal):
    site.redirect("/a", "/b")
    site.redirect("/b", internal.url.replace("127.0.0.1", "2130706433") + "/secret")
    with pytest.raises(guard.BlockedAddress):
        fetcher.fetch(site.url + "/a")
    assert site.paths == ["/a", "/b"] and internal.requests == []


def test_the_name_is_not_looked_up_again_after_the_check(transport, site, monkeypatch):
    """DNS rebinding: a second lookup could answer with a different address. The
    name exists only in this test's resolver, so a transport that looked it up
    itself could not connect at all."""
    answers = [["127.0.0.1"], ["10.0.0.1"], ["10.0.0.1"]]
    lookups = []

    def lookup(host, port):
        lookups.append(host)
        return answers[len(lookups) - 1]

    monkeypatch.setattr(guard, "_lookup", lookup)
    site.pages["/"] = (200, {}, b"PUBLIC PAGE")
    assert fetcher.fetch(f"http://rebind.example:{site.port}/")["html"] == "PUBLIC PAGE"
    assert lookups == ["rebind.example"]
    assert site.requests[0][1]["Host"] == f"rebind.example:{site.port}"


@pytest.mark.parametrize("template", [
    "http://site.example:{pub}\\@127.0.0.1:{priv}/",
    "http://site.example:{pub}@127.0.0.1:{priv}/",
    "http://127.0.0.1:{priv}\\@site.example:{pub}/",
    "http://127.0.0.1:{priv}@site.example:{pub}/",
    "http://127.0.0.1:{priv}#@site.example:{pub}/",
    "http://127.0.0.1:{priv}?@site.example:{pub}/",
    "http://site.example:{pub}\t@127.0.0.1:{priv}/",
    "http://127.0.0.1:{priv}\r\nHost: x@site.example:{pub}/",
    "http:\\\\127.0.0.1:{priv}/",
    "http:///127.0.0.1:{priv}/",
    "http://127.0.0.1.:{priv}/",
    "http://①②⑦.0.0.1:{priv}/",
    "http://127。0。0。1:{priv}/",
])
def test_urls_that_parsers_read_differently_never_reach_a_private_host(
        transport, site, internal, dns, template):
    dns["site.example"] = ["127.0.0.1"]
    site.pages["/"] = (200, {}, b"PUBLIC PAGE")
    try:
        html = fetcher.fetch(template.format(pub=site.port, priv=internal.port))["html"]
    except (ValueError, RuntimeError):
        html = ""
    assert "INTERNAL" not in html and internal.requests == []


def test_the_connection_follows_the_target_not_the_url(transport, site, internal, tmp_path):
    """Pinning on its own: even a URL naming another server goes to the checked address."""
    import http.cookiejar
    site.pages["/secret"] = (200, {}, b"PUBLIC PAGE")
    target = guard.Target("site.example", site.port, ("127.0.0.1",))
    if transport == "curl":
        r = fetcher._via_curl(internal.url + "/secret", target, 5, None, None, None, str(tmp_path))
    else:
        r = fetcher._via_urllib(internal.url + "/secret", target, 5, None, None, None, http.cookiejar.CookieJar())
    assert r.body == b"PUBLIC PAGE" and internal.requests == []


def test_a_trusted_fetch_reaches_only_its_own_host(transport, internal):
    """An operator-configured URL may be private; where it redirects is not covered."""
    assert fetcher.fetch(internal.url + "/secret", trusted=True)["html"] == "INTERNAL SECRET"
    internal.redirect("/go", "http://10.0.0.1/")
    with pytest.raises(guard.BlockedAddress):
        fetcher.fetch(internal.url + "/go", trusted=True)


def test_a_trusted_response_is_not_served_to_an_ordinary_fetch(internal, monkeypatch):
    monkeypatch.setenv("NETLENS_CACHE_TTL", "300")
    fetcher.fetch(internal.url + "/secret", trusted=True)
    with pytest.raises(guard.BlockedAddress):
        fetcher.fetch(internal.url + "/secret")


def test_a_private_searxng_serves_searches_but_not_web_fetch(internal, monkeypatch):
    from netlens_mcp import search
    monkeypatch.setenv("NETLENS_CACHE_TTL", "300")
    monkeypatch.setenv("NETLENS_SEARXNG_URL", internal.url)
    internal.pages["/search"] = (200, {}, b'{"results": [{"title": "T", "url": "https://e.com", "content": "c"}]}')
    assert search.search("q", engine="searxng")[0]["title"] == "T"
    with pytest.raises(guard.BlockedAddress):
        fetcher.fetch(internal.url + "/search?q=q&format=json")


# Other ways to write this machine's address. Python, curl and browsers do not all
# read them alike, and some do not resolve here at all.
DISGUISED = [
    "%31%32%37.0.0.1", "127%2e0%2e0%2e1", "%6cocalhost", "%2531%2532%2537.0.0.1", "127.0.0.1\\@public.example",
    "127.0.0.1\\.public.example", "127.0.0.1\t", "127.0.0.1%00.public.example", "127.0.0.1%20",
    "\u2460\u2461\u2466.0.0.1", "127\u30020\u30020\u30021", "2130706433", "0x7f.1", "[::1]",
    "[::ffff:127.0.0.1]", "app.localhost", "LOCALHOST.",
]


@pytest.mark.parametrize("host", DISGUISED)
def test_disguised_hosts_are_refused(transport, site, host):
    with pytest.raises(ValueError):            # BlockedAddress is one
        fetcher.fetch(f"http://{host}/")
    site.redirect("/go", f"http://{host}/")
    with pytest.raises(ValueError):
        fetcher.fetch(site.url + "/go")
    assert site.paths == ["/go"]


# --- proxies ----------------------------------------------------------------


@pytest.mark.parametrize("host", DISGUISED)
def test_a_proxy_is_never_asked_for_a_disguised_host(transport, site, monkeypatch, host):
    """A proxy connects by itself, so a host it reads differently must not reach it."""
    monkeypatch.setenv("http_proxy", site.url)
    with pytest.raises(ValueError):
        fetcher.fetch(f"http://{host}/")
    assert site.requests == []
    site.redirect("http://public.example/go", f"http://{host}/")
    with pytest.raises(ValueError):
        fetcher.fetch("http://public.example/go")
    assert site.paths == ["http://public.example/go"]


def test_a_proxy_makes_the_connection(transport, site, monkeypatch):
    """The test server stands in for the proxy: it sees the absolute URL."""
    monkeypatch.setenv("http_proxy", site.url)
    site.pages["http://only-the-proxy-knows.invalid/page"] = (200, {}, b"VIA PROXY")
    assert fetcher.fetch("http://only-the-proxy-knows.invalid/page")["html"] == "VIA PROXY"


def test_a_proxy_does_not_open_private_hosts(transport, site, monkeypatch):
    monkeypatch.setenv("http_proxy", site.url)
    for host in ("127.0.0.1", "2130706433", "localhost"):
        with pytest.raises(guard.BlockedAddress):
            fetcher.fetch(f"http://{host}/")
    assert site.requests == []


@pytest.mark.parametrize("no_proxy, url, proxied", [
    ("", "http://site.example/", True),
    ("site.example", "http://site.example/", False),
    ("10.0.0.0/8", "http://10.1.2.3/", False),
    ("10.0.0.0/8", "http://site.example/", True),
    ("*", "http://site.example/", False),
])
def test_no_proxy_is_honoured(monkeypatch, no_proxy, url, proxied):
    monkeypatch.setenv("http_proxy", "http://proxy.example:3128")
    monkeypatch.setenv("no_proxy", no_proxy)
    assert bool(fetcher._proxy_for(url)) == proxied
