"""Fetch any URL directly, with browser-like headers to get past naive bot
filters (missing/!browser User-Agent, missing Accept headers, etc.).

Uses the system `curl` (better TLS/HTTP-2/compression than urllib, so it looks
more like a real browser), falling back to urllib if curl is unavailable. No
proxy or third-party reader is involved — requests go straight to the target,
unless the usual proxy environment variables say otherwise.

This defeats *header-based* blocking (the common case: sites that answer 403 or an
empty 202 to non-browser clients) and does not consult robots.txt (a reader acting
on the user's behalf, like the browser they'd open themselves). It does NOT solve
interactive JS challenges
(full Cloudflare "checking your browser") or CAPTCHAs — those need a real browser
engine and are deliberately out of scope. We surface the HTTP status honestly.

Redirects are followed here, one request at a time, rather than by the transport:
each hop is a new destination and has to pass `guard.check` before anything is
sent to it. Both transports connect only to the addresses that check approved.
"""

import base64
import codecs
import http.client
import http.cookiejar
import ipaddress
import os
import re
import socket
import ssl
import subprocess
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import NamedTuple

from netlens_mcp import guard

# A desktop Chrome on Windows. A User-Agent cannot be made self-maintaining: it
# names a specific browser build, and a version that drifts far behind the real
# Chrome release is itself a signal that the client is not a browser. Override it
# without waiting for a release by setting NETLENS_USER_AGENT.
_DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/150.0.0.0 Safari/537.36"
)
USER_AGENT = os.environ.get("NETLENS_USER_AGENT") or _DEFAULT_USER_AGENT
HEADERS = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
    "Upgrade-Insecure-Requests": "1",
}

_REDIRECTS = {301, 302, 303, 307, 308}
_MAX_REDIRECTS = 20            # the limit browsers use
_CHUNK = 64 * 1024

class TransportError(RuntimeError):
    """The request failed before a usable response arrived.

    `transient` marks failures a second attempt can plausibly get past. `reason` says
    what went wrong without naming the server, for callers that must not reveal it.
    """

    def __init__(self, message: str, transient: bool = False, reason: str = ""):
        super().__init__(message)
        self.transient = transient
        self.reason = reason or "the request failed"


class _Response(NamedTuple):
    """One HTTP response, redirects included, as either transport returns it."""

    status: int | None
    content_type: str
    location: str
    body: bytes
    truncated: bool


# ---------------------------------------------------------------------------
# Decoding
# ---------------------------------------------------------------------------


_CT_CHARSET_RE = re.compile(r"charset\s*=\s*[\"']?\s*([a-zA-Z0-9_.:\-]+)", re.I)
_META_CHARSET_RE = re.compile(rb"""<meta[^>]+charset\s*=\s*["']?\s*([a-zA-Z0-9_.:\-]+)""", re.I)
_XML_CHARSET_RE = re.compile(rb"""\s*<\?xml[^>]*?\sencoding\s*=\s*["']([a-zA-Z0-9_.:\-]+)""")

_BYTE_ORDER_MARKS = ((b"\xef\xbb\xbf", "utf-8"), (b"\xfe\xff", "utf-16-be"), (b"\xff\xfe", "utf-16-le"))

# Labels that browsers read as a different or larger character set than Python does,
# from the WHATWG Encoding Standard: a page labelled iso-8859-1 is written in
# windows-1252 as a rule, curly quotes included. Labels are compared with "_" as "-".
# Labels that are not listed mean the same to both.
_BROWSER_CHARSETS = {
    label: codec for codec, labels in {
        "cp1252": "ansi-x3.4-1968 ascii us-ascii cp819 ibm819 csisolatin1 iso-8859-1 iso-ir-100 iso8859-1 "
                  "iso88591 l1 latin1 latin-1 x-cp1252 x-user-defined",
        "cp1254": "csisolatin5 iso-8859-9 iso-ir-148 iso8859-9 iso88599 l5 latin5 x-cp1254",
        "cp874": "dos-874 iso-8859-11 iso8859-11 iso885911 tis-620 windows-874",
        "gb18030": "chinese csgb2312 csiso58gb231280 gb2312 gb-2312 gb-2312-80 gbk iso-ir-58 x-gbk",
        "big5hkscs": "big5 big5-hkscs cn-big5 csbig5 x-x-big5",
        "cp932": "csshiftjis ms932 ms-kanji shift-jis sjis windows-31j x-sjis",
        "euc_jp": "cseucpkdfmtjapanese x-euc-jp",
        "cp949": "cseuckr csksc56011987 euc-kr iso-ir-149 korean ks-c-5601-1987 ks-c-5601-1989 ksc5601 "
                 "ksc-5601 windows-949",
        "cp1250": "x-cp1250", "cp1251": "x-cp1251", "cp1253": "x-cp1253", "cp1255": "x-cp1255",
        "cp1256": "x-cp1256", "cp1257": "x-cp1257", "cp1258": "x-cp1258",
        "koi8_r": "koi koi8", "koi8_u": "koi8-ru",
        "iso8859_6": "iso88596 iso-8859-6-e iso-8859-6-i csiso88596e csiso88596i",
        "iso8859_7": "iso88597 sun-eu-greek",
        "iso8859_8": "iso88598 iso-8859-8-e iso-8859-8-i csiso88598e csiso88598i logical visual",
        "mac_roman": "mac x-mac-roman csmacintosh", "mac_cyrillic": "x-mac-cyrillic x-mac-ukrainian",
        "utf-8": "unicode-1-1-utf-8 unicode11utf8 unicode20utf8 x-unicode20utf8",
        "utf-16-le": "utf-16 utf-16le csunicode iso-10646-ucs-2 ucs-2 unicode unicodefeff",
        "utf-16-be": "utf-16be unicodefffe",
        "iso8859_15": "iso885915 csisolatin9",
        **{f"iso8859_{n}": f"iso8859{n}" for n in (2, 3, 4, 5, 10, 13, 14)},
    }.items() for label in labels.split()
}

# Codecs that Python looks up by name like a character set, but that no page is written
# in. Some are not text, some take time that grows with the square of the page.
_NOT_CHARSETS = {"idna", "mbcs", "oem", "punycode", "raw-unicode-escape", "undefined", "unicode-escape", "utf-7"}


def _codec(label: str) -> str | None:
    """The Python codec for a charset label, or None when it is not known."""
    label = label.partition(":")[0]    # iso_8859-1:1987
    known = _BROWSER_CHARSETS.get(label.lower().replace("_", "-"))
    if known:
        return known
    try:
        name = codecs.lookup(label).name
        "".encode(name)                # rules out codecs that do not turn text into bytes
    except (LookupError, ValueError):
        return None
    return None if name.replace("_", "-") in _NOT_CHARSETS else name


def _charset_from(content_type: str, body: bytes) -> str:
    """The codec for a body: a byte order mark decides, then the Content-Type header,
    then what the document says about itself, and utf-8 when nothing does."""
    for mark, codec in _BYTE_ORDER_MARKS:
        if body.startswith(mark):
            return codec
    header = _CT_CHARSET_RE.search(content_type or "")
    codec = _codec(header.group(1)) if header else None
    if codec:
        return codec
    declared = _XML_CHARSET_RE.match(body[:1024]) or _META_CHARSET_RE.search(body[:4096])
    codec = _codec(declared.group(1).decode("ascii")) if declared else None
    # A declaration that could be read byte by byte is not in UTF-16, whatever it says.
    return "utf-8" if not codec or codec.startswith("utf-16") else codec


def _decode(body: bytes, content_type: str) -> str:
    text = body.decode(_charset_from(content_type, body), "replace")
    return text.removeprefix("\ufeff")   # a byte order mark is not part of the text


# ---------------------------------------------------------------------------
# URLs and proxies
# ---------------------------------------------------------------------------

# Characters left alone when a URL is made safe to send: everything reserved, and
# "%" so an already-encoded URL is not encoded twice.
_URL_SAFE = "!#$%&'()*+,/:;=?@[]~"


_HOST_RE = re.compile(r"[a-z0-9_-]+(\.[a-z0-9_-]+)*\.?")


def _normalize_host(text: str) -> str:
    """A host in the one spelling every reader agrees on, or ValueError."""
    if text.startswith("["):
        address = text.removeprefix("[").removesuffix("]").lower()
        ipaddress.IPv6Address(address)
        if "%" in address:
            raise ValueError("zone ids are not supported")
        return f"[{address}]"
    host = urllib.parse.unquote(text, errors="strict").encode("idna").decode("ascii").lower()
    if not _HOST_RE.fullmatch(host):
        raise ValueError("not a host name")
    if re.fullmatch(r"[0-9]+|0x[0-9a-f]*", host.rstrip(".").rpartition(".")[2]):
        # Only an address ends in a number.
        host = guard.numeric_ipv4(host.rstrip("."))
        if not host:
            raise ValueError("not an IPv4 address")
    return host


def _normalize_authority(text: str) -> str:
    """The user:password@host:port part of a URL, with nothing left to interpret.

    Browsers, Python and curl read odd ones differently: a backslash ends the host
    for some and not for others, and only some decode %31 to 1. What gets checked
    has to be what gets fetched, by a proxy too, so the host is reduced to a plain
    name or address here and anything that cannot be is refused.
    """
    login, at, place = text.rpartition("@")
    parts = re.fullmatch(r"(\[[^\]]*\]|[^:\[\]]*)(?::([0-9]*))?", place)
    try:
        if not parts or re.search(r"[\\\x00-\x20\x7f]", text):
            raise ValueError("unexpected characters")
        host, port = _normalize_host(parts.group(1)), parts.group(2)
        if port and not 0 < int(port) < 65536:
            raise ValueError("port out of range")
    except ValueError as e:                # UnicodeError is one too
        raise ValueError(f"Not a valid host in a URL: {place!r} ({e})") from None
    return urllib.parse.quote(login, safe="!$%&'()*+,;=:~") + at + host + (f":{int(port)}" if port else "")


def _normalize(url: str) -> str:
    """An absolute http(s) URL in ASCII: https assumed when there is no scheme,
    spaces and non-ASCII characters percent-encoded, the host in plain form."""
    url = url.strip()
    if url.startswith("//"):
        url = "https:" + url
    scheme = re.match(r"([a-z][a-z0-9+.-]*)://", url, re.I)
    if not scheme:
        url = "https://" + url
    elif scheme.group(1).lower() not in ("http", "https"):
        raise ValueError(f"Only http and https URLs can be fetched, not {scheme.group(1)}://")

    # The authority is taken from the text itself: urlsplit silently removes tabs and
    # line breaks, which would hide them from the check.
    scheme, _, rest = url.partition("://")
    authority = re.split(r"[/?#]", rest, maxsplit=1)[0]
    parts = urllib.parse.urlsplit("http://host" + rest[len(authority):])
    return urllib.parse.urlunsplit((
        scheme.lower(), _normalize_authority(authority), urllib.parse.quote(parts.path, safe=_URL_SAFE),
        urllib.parse.quote(parts.query, safe=_URL_SAFE),
        urllib.parse.quote(parts.fragment, safe=_URL_SAFE)))


def _proxy_for(url: str) -> str | None:
    """The proxy the environment names for this URL, if any.

    Decided once here and handed to the transport, because whether a proxy makes
    the connection determines whether the connection can be pinned.
    """
    proxies = urllib.request.getproxies_environment()
    host, port = guard.split_host(url)
    proxy = proxies.get(url.split(":", 1)[0]) or proxies.get("all")
    if not proxy or urllib.request.proxy_bypass_environment(f"{host}:{port}", proxies):
        return None
    for entry in proxies.get("no", "").split(","):
        try:
            if ipaddress.ip_address(host) in ipaddress.ip_network(entry.strip()):
                return None
        except ValueError:
            continue                   # one of the two is a name, not an address
    return proxy


# ---------------------------------------------------------------------------
# curl
# ---------------------------------------------------------------------------

# Exit codes for failures a retry can get past: could not connect, transfer cut
# short, connection reset. Not 28 (timed out): the wait has already been spent
# once, and spending it again doubles how long a dead host stalls the caller.
_TRANSIENT_CURL = {7, 18, 56}

_CURL_REASONS = {
    5: "the proxy's name did not resolve", 6: "the host name did not resolve", 7: "could not connect",
    18: "the response was cut short", 28: "timed out", 35: "the TLS handshake failed",
    52: "the server closed the connection without a response", 56: "the connection was lost",
    60: "the TLS certificate was not accepted",
}

# curl is told to connect here whatever host the URL names, and this name exists
# only in the --resolve entry that maps it to the checked addresses. That holds
# even for a URL curl reads differently from Python, and if the mapping were ever
# missing the name could not resolve at all (.invalid is reserved, RFC 2606).
_PINNED = "netlens-pinned.invalid"


def _find_curl() -> str | None:
    """The first curl in the folders on PATH, or None.

    Relative entries are skipped, and `shutil.which` is not used, because on Windows
    it looks in the current folder first. That is often a project folder, and a curl
    lying there is not the user's.
    """
    name = "curl.exe" if os.name == "nt" else "curl"
    for folder in os.environ.get("PATH", os.defpath).split(os.pathsep):
        folder = folder.strip('"')
        path = os.path.join(folder, name)
        if os.path.isabs(folder) and os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return None


def _connection_args(target: guard.Target, proxy: str | None) -> tuple[list[str], dict]:
    """curl arguments and environment that fix where the connection goes."""
    env = {k: v for k, v in os.environ.items() if not k.lower().endswith("_proxy")}
    if proxy:
        # Through the environment rather than --proxy: a proxy URL may hold a
        # password, and arguments are visible to other users of the machine.
        env["all_proxy"] = proxy
        return [], env
    addresses = ",".join(f"[{a}]" if ":" in a else a for a in target.addresses)
    return ["--noproxy", "*",
            "--connect-to", f"::{_PINNED}:{target.port}",
            "--resolve", f"{_PINNED}:{target.port}:{addresses}"], env


def _header_text(raw: bytes) -> str:
    """Header bytes as text. Servers send UTF-8 here more often than Latin-1, which
    is what the older HTTP specifications assumed."""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("latin-1")


def _parse_header_dump(raw: bytes) -> tuple[int | None, dict[str, str]]:
    """(status, headers) of the last response in a `curl -D` file.

    The file can hold several blocks: interim 1xx responses come before the real
    one, and trailers may follow it without a status line of their own.
    """
    status, headers = None, {}
    for block in re.split(r"\r?\n\r?\n", _header_text(raw)):
        lines = block.splitlines()
        first = re.match(r"HTTP/\S+\s+(\d{3})", lines[0]) if lines else None
        if first:
            status = int(first.group(1))
            headers = {}
            for line in lines[1:]:
                name, _, value = line.partition(":")
                headers.setdefault(name.strip().lower(), value.strip())
    return status, headers


def _via_curl(url: str, target: guard.Target, timeout: float, max_bytes: int | None,
              connect_timeout: float | None, proxy: str | None, workdir: str) -> _Response | None:
    """One request with curl, or None when curl is not installed."""
    curl = _find_curl()
    if not curl:
        return None
    where, env = _connection_args(target, proxy)
    # -q must come first: it skips the user's curl config, which could turn on
    # redirect following. --globoff stops [] and {} in a URL being expanded into
    # several requests. The cookie jar carries cookies to the next hop, which sites
    # that bounce through a cookie-setting page need.
    cmd = [curl, "-q", "-sS", "--globoff", "--proto", "=http,https", "--compressed",
           "-b", "cookies", "-c", "cookies", "-D", "headers", "--suppress-connect-headers",
           "--max-time", f"{timeout:.2f}", "-A", USER_AGENT, *where]
    if connect_timeout:
        # Separate from --max-time: a host that is simply unreachable should fail
        # in seconds. Without this, a black-holed address (powered-off box,
        # dropped packets) burns the whole timeout before anything else is tried.
        cmd += ["--connect-timeout", f"{connect_timeout:.2f}"]
    for k, v in HEADERS.items():
        cmd += ["-H", f"{k}: {v}"]
    cmd.append(url)

    body = bytearray()
    truncated = False
    with subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, env=env, cwd=workdir) as proc:
        while chunk := proc.stdout.read(_CHUNK):
            body += chunk
            if max_bytes is not None and len(body) > max_bytes:
                truncated = True
                # With nowhere left to write, curl exits by itself and finishes its
                # header file. Kill it only if it is stuck waiting on the server.
                proc.stdout.close()
                try:
                    proc.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    proc.kill()
                break
        error = proc.stderr.read()
    if proc.returncode != 0 and not truncated:
        code = proc.returncode
        message = error.decode("utf-8", "replace").strip().removeprefix(f"curl: ({code}) ") or "request failed"
        message = message.replace(_PINNED, target.host)
        if proxy:                      # it may hold a password
            message = message.replace(proxy, "the proxy")
        raise TransportError(f"curl error ({code}): {message}", transient=code in _TRANSIENT_CURL,
                             reason=_CURL_REASONS.get(code, f"curl error {code}"))

    try:
        with open(os.path.join(workdir, "headers"), "rb") as f:
            status, headers = _parse_header_dump(f.read())
    except FileNotFoundError:
        status, headers = None, {}
    return _Response(status, headers.get("content-type", ""), headers.get("location", ""),
                     bytes(body[:max_bytes]) if truncated else bytes(body), truncated)


# ---------------------------------------------------------------------------
# urllib fallback
# ---------------------------------------------------------------------------


def _dial(target: guard.Target, timeout: float | None) -> socket.socket:
    """Connect to the first checked address that answers."""
    last: OSError | None = None
    for address in target.addresses:
        try:
            return socket.create_connection((address, target.port), timeout)
        except OSError as e:
            last = e
    raise last or OSError("no address to connect to")


class _PinnedHTTPConnection(http.client.HTTPConnection):
    pinned: tuple                      # (target, connect timeout), set per request

    def connect(self):
        target, connect_timeout = self.pinned
        self.sock = _dial(target, connect_timeout)
        self.sock.settimeout(self.timeout)


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    pinned: tuple
    tls: ssl.SSLContext

    def connect(self):
        target, connect_timeout = self.pinned
        raw = _dial(target, connect_timeout)
        raw.settimeout(self.timeout)
        # The certificate is checked against the name in the URL, not the address.
        self.sock = self.tls.wrap_socket(raw, server_hostname=self.host)


class _PinnedHandler(urllib.request.HTTPHandler, urllib.request.HTTPSHandler):
    """Opens http and https URLs on connections that go to the checked addresses."""

    def __init__(self, target: guard.Target, connect_timeout: float):
        super().__init__()
        self._pinned = (target, connect_timeout)

    def _connect(self, cls, host, **kwargs):
        connection = cls(host, **kwargs)
        connection.pinned = self._pinned
        return connection

    def http_open(self, req):
        return self.do_open(lambda host, **kw: self._connect(_PinnedHTTPConnection, host, **kw), req)

    def https_open(self, req):
        tls = ssl.create_default_context()

        def connect(host, **kw):
            connection = self._connect(_PinnedHTTPSConnection, host, context=tls, **kw)
            connection.tls = tls
            return connection

        return self.do_open(connect, req)


_URLLIB_REASONS = (
    (TimeoutError, "timed out"),
    (ConnectionRefusedError, "could not connect"),
    (ConnectionError, "the connection was lost"),
    (http.client.IncompleteRead, "the response was cut short"),
    (ssl.SSLCertVerificationError, "the TLS certificate was not accepted"),
    (ssl.SSLError, "the TLS handshake failed"),
)


class _AnyStatus(urllib.request.HTTPErrorProcessor):
    """Return every response as it is. The default turns 4xx/5xx into exceptions
    and follows 3xx by itself; here both are the caller's to handle."""

    def http_response(self, request, response):
        return response

    https_response = http_response


def _via_urllib(url: str, target: guard.Target, timeout: float, max_bytes: int | None,
                connect_timeout: float | None, proxy: str | None,
                cookies: http.cookiejar.CookieJar) -> _Response:
    """One request with urllib, behaving like `_via_curl`."""
    deadline = time.monotonic() + timeout
    handlers = [urllib.request.HTTPCookieProcessor(cookies), _AnyStatus]
    if proxy:
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    else:
        handlers += [urllib.request.ProxyHandler({}),
                     _PinnedHandler(target, min(timeout, connect_timeout or timeout))]

    headers = {"User-Agent": USER_AGENT, **HEADERS}
    parts = urllib.parse.urlsplit(url)
    if "@" in parts.netloc:            # curl sends URL credentials as a header; so do we
        login, _, host = parts.netloc.rpartition("@")
        token = base64.b64encode(urllib.parse.unquote_to_bytes(login)).decode("ascii")
        headers["Authorization"] = f"Basic {token}"
        url = urllib.parse.urlunsplit(parts._replace(netloc=host))

    body = bytearray()
    truncated = False
    try:
        request = urllib.request.Request(url, headers=headers)
        with urllib.request.build_opener(*handlers).open(request, timeout=timeout) as resp:
            # read1 returns what has arrived instead of waiting for a full chunk,
            # so a server that drips bytes cannot outlast the deadline.
            while chunk := resp.read1(_CHUNK):
                body += chunk
                if max_bytes is not None and len(body) > max_bytes:
                    truncated = True
                    break
                if time.monotonic() > deadline:
                    raise TimeoutError("timed out")
            if resp.length and not truncated:      # closed before Content-Length bytes
                raise http.client.IncompleteRead(b"", resp.length)
            # http.client decodes headers as Latin-1, which keeps every byte.
            location = _header_text(resp.headers.get("Location", "").encode("latin-1"))
            content_type = resp.headers.get("Content-Type", "")
            status = resp.status
    except (OSError, http.client.HTTPException) as e:
        cause = getattr(e, "reason", None)
        cause = cause if isinstance(cause, Exception) else e
        raise TransportError(
            f"request failed: {str(cause) or type(cause).__name__}",
            transient=isinstance(cause, (ConnectionError, http.client.IncompleteRead)),
            reason=next((text for kind, text in _URLLIB_REASONS if isinstance(cause, kind)),
                        type(cause).__name__)) from e
    return _Response(status, content_type, location,
                     bytes(body[:max_bytes]) if truncated else bytes(body), truncated)


# ---------------------------------------------------------------------------
# Limits, cache and politeness
# ---------------------------------------------------------------------------


# A response larger than this is truncated. Nothing useful to a reader lives past
# it, and without a ceiling a single huge or hostile response can exhaust memory.
# Override with NETLENS_MAX_BYTES; 0 removes the limit.
def _default_max_bytes() -> int:
    try:
        return max(0, int(os.environ.get("NETLENS_MAX_BYTES", str(10 * 1024 * 1024))))
    except ValueError:
        return 10 * 1024 * 1024


# Repeat reads of the same URL are common when an agent outlines a page and then
# asks for a section. Entries expire so a cache never serves a stale page for
# longer than NETLENS_CACHE_TTL seconds; set it to 0 to disable caching. The key
# holds whether the fetch was trusted: what a trusted fetch may read from a private
# host must not reach an ordinary fetch of the same URL.
_CACHE: dict[tuple[str, bool], tuple[float, dict]] = {}
_CACHE_LOCK = threading.Lock()
_CACHE_MAX_ENTRIES = 64


def _cache_ttl() -> int:
    try:
        return max(0, int(os.environ.get("NETLENS_CACHE_TTL", "300")))
    except ValueError:
        return 300


# Consecutive requests to one host are spaced out. This is our own politeness, not
# a limit anyone imposed: hammering a host is how a reader gets itself blocked.
_LAST_HIT: dict[str, float] = {}
_HOST_LOCK = threading.Lock()


def _host_delay() -> float:
    try:
        return max(0.0, float(os.environ.get("NETLENS_HOST_DELAY", "0.5")))
    except ValueError:
        return 0.5


def _wait_turn(url: str) -> None:
    delay = _host_delay()
    if not delay:
        return
    host = urllib.parse.urlsplit(url).netloc.lower()
    with _HOST_LOCK:
        last = _LAST_HIT.get(host, 0.0)
        wait = delay - (time.monotonic() - last)
        _LAST_HIT[host] = time.monotonic() + max(0.0, wait)
    if wait > 0:
        time.sleep(wait)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def _follow(url: str, timeout: float, max_bytes: int | None, connect_timeout: float | None,
            trusted_host: str | None) -> tuple[str, _Response]:
    """Request `url` and whatever it redirects to. Returns (final URL, response).

    `timeout` covers the whole chain, so a long one cannot multiply it.
    """
    deadline = time.monotonic() + timeout
    cookies = http.cookiejar.CookieJar()
    with tempfile.TemporaryDirectory(prefix="netlens-", ignore_cleanup_errors=True) as workdir:
        for _ in range(_MAX_REDIRECTS + 1):
            proxy = _proxy_for(url)
            remaining = deadline - time.monotonic()
            target = guard.check(url, trusted_host, timeout=min(remaining, connect_timeout or remaining),
                                 must_resolve=proxy is None)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TransportError(f"timed out after {timeout:g}s while following redirects",
                                     reason="timed out")
            response = _via_curl(url, target, remaining, max_bytes, connect_timeout, proxy, workdir)
            if response is None:
                response = _via_urllib(url, target, remaining, max_bytes, connect_timeout, proxy, cookies)
            if response.status not in _REDIRECTS or not response.location:
                return url, response
            url = _normalize(urllib.parse.urljoin(url, response.location))
    message = f"gave up after {_MAX_REDIRECTS} redirects"
    raise TransportError(message, reason=message)


def fetch(url: str, timeout: float = 30, max_bytes: int | None = None,
          connect_timeout: float | None = None, retries: int = 1,
          use_cache: bool = True, cacheable: Callable[[dict], bool] | None = None,
          trusted: bool = False) -> dict:
    """Fetch a URL with browser-like headers.

    Returns {url, requested_url, status, content_type, html, truncated}. `url` is
    where the content came from, after any redirects. `status` is the HTTP status
    (or None if the transport couldn't report one); callers should check it rather
    than assume success. `truncated` says the body was cut at the size limit.

    `connect_timeout` bounds how long an unreachable host may stall before the
    caller can move on. `cacheable` decides whether a 200 response is worth
    keeping, for callers that can tell a useful reply from an empty one.
    `trusted` is for a URL the operator configured: its host may be a private
    address. Any other host it redirects to is checked as usual.

    Raises guard.BlockedAddress when the URL, or a redirect, leads to an address
    that may not be fetched.
    """
    requested = url
    url = _normalize(url)
    if max_bytes is None:
        max_bytes = _default_max_bytes() or None

    ttl = _cache_ttl()
    key = (url, trusted)
    if use_cache and ttl:
        with _CACHE_LOCK:
            hit = _CACHE.get(key)
            if hit and time.monotonic() - hit[0] < ttl:
                return {**hit[1], "requested_url": requested}

    trusted_host = guard.split_host(url)[0] if trusted else None
    for attempt in range(retries + 1):
        _wait_turn(url)
        try:
            final_url, response = _follow(url, timeout, max_bytes, connect_timeout, trusted_host)
            break
        except TransportError as e:
            if attempt >= retries or not e.transient:
                raise
            time.sleep(0.5 * (attempt + 1))

    out = {
        "url": final_url,
        "requested_url": requested,
        "status": response.status,
        "content_type": response.content_type,
        "html": _decode(response.body, response.content_type),
        "truncated": response.truncated,
    }
    if use_cache and ttl and response.status == 200 and (cacheable is None or cacheable(out)):
        with _CACHE_LOCK:
            if len(_CACHE) >= _CACHE_MAX_ENTRIES:
                oldest = min(_CACHE, key=lambda k: _CACHE[k][0])
                _CACHE.pop(oldest, None)
            _CACHE[key] = (time.monotonic(), dict(out))
    return out
