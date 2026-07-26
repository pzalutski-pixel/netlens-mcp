"""Fetch any URL directly, with browser-like headers to get past naive bot
filters (missing/!browser User-Agent, missing Accept headers, etc.).

Uses the system `curl` (better TLS/HTTP-2/compression than urllib, so it looks
more like a real browser), falling back to urllib if curl is unavailable. No
proxy or third-party reader is involved — requests go straight to the target.

This defeats *header-based* blocking (the common case: sites that answer 403 or an
empty 202 to non-browser clients) and does not consult robots.txt (a reader acting
on the user's behalf, like the browser they'd open themselves). It does NOT solve
interactive JS challenges
(full Cloudflare "checking your browser") or CAPTCHAs — those need a real browser
engine and are deliberately out of scope. We surface the HTTP status honestly.
"""

import http.cookiejar
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.parse
import urllib.request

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

# curl appends this after the body via -w, so we can read status + content-type
# without mixing response headers into the body. Distinctive enough not to clash.
_SEP = b"\n__NETLENS_META__\t"

_META_CHARSET_RE = re.compile(
    rb"""<meta[^>]+charset=["']?\s*([a-zA-Z0-9_\-]+)""", re.I
)
_CT_CHARSET_RE = re.compile(r"charset=([a-zA-Z0-9_\-]+)", re.I)


def _charset_from(content_type: str, head: bytes) -> str:
    """Best-effort charset: Content-Type header first, then an HTML <meta>, else utf-8."""
    m = _CT_CHARSET_RE.search(content_type or "")
    if m:
        return m.group(1)
    m = _META_CHARSET_RE.search(head[:4096])
    if m:
        try:
            return m.group(1).decode("ascii")
        except UnicodeDecodeError:
            pass
    return "utf-8"


def _decode(body: bytes, content_type: str) -> str:
    charset = _charset_from(content_type, body)
    try:
        return body.decode(charset, "replace")
    except (LookupError, TypeError):
        return body.decode("utf-8", "replace")


def _via_curl(url: str, timeout: int, max_bytes: int | None, connect_timeout: int | None = None):
    curl = shutil.which("curl")
    if not curl:
        return None
    # -b "" turns on the cookie engine without reading a file, so cookies set
    # during a redirect chain are sent on the following hops. Sites that bounce
    # through a cookie-setting interstitial need this to reach the real page.
    cmd = [curl, "-sSL", "--compressed", "-b", "", "--max-time", str(timeout), "-A", USER_AGENT]
    if connect_timeout:
        # Separate from --max-time: a host that is simply unreachable should fail
        # in seconds. Without this, a black-holed address (powered-off box,
        # dropped packets) burns the whole timeout before anything else is tried.
        cmd += ["--connect-timeout", str(connect_timeout)]
    for k, v in HEADERS.items():
        cmd += ["-H", f"{k}: {v}"]
    # write-out (parsed by us) is appended after the body on stdout.
    cmd += ["-w", "\\n__NETLENS_META__\\t%{http_code}\\t%{content_type}", url]
    proc = subprocess.run(cmd, capture_output=True)  # binary; we decode ourselves
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", "replace").strip()
        raise RuntimeError(f"curl error ({proc.returncode}): {err or 'request failed'}")

    raw = proc.stdout
    status: int | None = None
    content_type = ""
    idx = raw.rfind(_SEP)
    if idx != -1:
        meta = raw[idx + len(_SEP):].decode("utf-8", "replace")
        raw = raw[:idx]
        parts = meta.split("\t")
        if parts and parts[0].strip().isdigit():
            status = int(parts[0].strip())
        if len(parts) > 1:
            content_type = parts[1].strip()

    truncated = False
    if max_bytes is not None and len(raw) > max_bytes:
        raw = raw[:max_bytes]
        truncated = True
    return _decode(raw, content_type), status, content_type, truncated


def _via_urllib(url: str, timeout: int, max_bytes: int | None):
    # Same reasoning as the curl path: keep cookies across the redirect chain.
    opener = urllib.request.build_opener(
        urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
    )
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, **HEADERS})
    with opener.open(req, timeout=timeout) as resp:
        content_type = resp.headers.get("Content-Type", "")
        raw = resp.read() if max_bytes is None else resp.read(max_bytes)
        truncated = max_bytes is not None and len(raw) == max_bytes
        status = getattr(resp, "status", None)
    return _decode(raw, content_type), status, content_type, truncated


# A response larger than this is truncated. Nothing useful to a reader lives past
# it, and without a ceiling a single huge or hostile response can exhaust memory.
# Override with NETLENS_MAX_BYTES.
def _default_max_bytes() -> int:
    try:
        return max(0, int(os.environ.get("NETLENS_MAX_BYTES", str(10 * 1024 * 1024))))
    except ValueError:
        return 10 * 1024 * 1024


# Repeat reads of the same URL are common when an agent outlines a page and then
# asks for a section. Entries expire so a cache never serves a stale page for
# longer than NETLENS_CACHE_TTL seconds; set it to 0 to disable caching.
_CACHE: dict[str, tuple[float, dict]] = {}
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


# Transient transport failures: curl's codes for connection reset, timeout, and
# partial transfer. A retry costs a second; failing the read costs the answer.
_RETRYABLE = ("curl error (7)", "curl error (18)", "curl error (28), ", "curl error (56)")


def fetch(url: str, timeout: int = 30, max_bytes: int | None = None,
          connect_timeout: int | None = None, retries: int = 1,
          use_cache: bool = True) -> dict:
    """Fetch a URL with browser-like headers.

    Returns {url, status, content_type, html, truncated}. `status` is the HTTP
    status (or None if the transport couldn't report one); callers should check
    it rather than assume success. `connect_timeout` bounds how long an
    unreachable host may stall before the caller can move on.
    """
    if not url.lower().startswith(("http://", "https://")):
        url = "https://" + url
    if max_bytes is None:
        max_bytes = _default_max_bytes() or None

    ttl = _cache_ttl()
    if use_cache and ttl:
        with _CACHE_LOCK:
            hit = _CACHE.get(url)
            if hit and time.monotonic() - hit[0] < ttl:
                return dict(hit[1])

    last_error: Exception | None = None
    for attempt in range(retries + 1):
        _wait_turn(url)
        try:
            result = _via_curl(url, timeout, max_bytes, connect_timeout)
            if result is None:
                # urllib has no separate connect timeout; the smaller bound applies
                # to the whole request, safe direction for an unreachable host.
                result = _via_urllib(url, min(timeout, connect_timeout or timeout), max_bytes)
            break
        except Exception as e:
            last_error = e
            if attempt >= retries or not any(code in str(e) for code in _RETRYABLE):
                raise
            time.sleep(0.5 * (attempt + 1))
    else:  # pragma: no cover - loop always breaks or raises
        raise last_error  # type: ignore[misc]

    html, status, content_type, truncated = result
    out = {
        "url": url,
        "status": status,
        "content_type": content_type,
        "html": html,
        "truncated": truncated,
    }
    if use_cache and ttl and status == 200:
        with _CACHE_LOCK:
            if len(_CACHE) >= _CACHE_MAX_ENTRIES:
                oldest = min(_CACHE, key=lambda k: _CACHE[k][0])
                _CACHE.pop(oldest, None)
            _CACHE[url] = (time.monotonic(), dict(out))
    return out
