"""Decide which addresses the reader may connect to.

A URL handed to this server can come from anywhere, including text on a page an
agent has just read. Without a check, that text could steer the reader at the
user's router, a development server or a cloud metadata endpoint, and the reply
would come back as ordinary page content. So only public internet addresses are
fetched unless the operator lists others in NETLENS_ALLOW_PRIVATE_HOSTS.

The check resolves a name once and returns the addresses it approved. The caller
connects to exactly those, so a name cannot pass with one address and then be
fetched from another. Every redirect hop goes through the same check.
"""

import ipaddress
import os
import re
import socket
import threading
import urllib.parse
from typing import NamedTuple

ALLOW_ENV = "NETLENS_ALLOW_PRIVATE_HOSTS"

_DEFAULT_PORTS = {"http": 80, "https": 443}

# IPv6 forms that carry an IPv4 address in their low 32 bits. The packet ends up
# at that IPv4 address, so that is the one to judge.
_EMBEDS_IPV4_LOW = tuple(ipaddress.IPv6Network(n) for n in (
    "::ffff:0:0/96",      # IPv4-mapped
    "::ffff:0:0:0/96",    # IPv4-translated
    "64:ff9b::/96",       # NAT64 well-known prefix
))
_6TO4 = ipaddress.IPv6Network("2002::/16")
_GLOBAL_UNICAST = ipaddress.IPv6Network("2000::/3")

# Special-purpose ranges that `is_global` reports differently across the Python
# versions supported here. Listing them makes the answer the same on all of them.
_NOT_PUBLIC = tuple(ipaddress.ip_network(n) for n in (
    "100.64.0.0/10",      # shared address space (carrier NAT)
    "192.0.0.0/24",       # IETF protocol assignments
    "192.88.99.0/24",     # 6to4 relay anycast, retired
    "2001::/23",          # IETF protocol assignments, including Teredo
    "2001:db8::/32",      # documentation
    "3fff::/20",          # documentation
))

_HOSTNAME_RE = re.compile(r"[a-z0-9_]([a-z0-9_.-]*[a-z0-9_])?")


class BlockedAddress(ValueError):
    """The URL points at an address the reader is not allowed to fetch."""

    reason = f"led to an address that is not public and not listed in {ALLOW_ENV}"


class UnresolvedHost(RuntimeError):
    """The host name has no address."""

    reason = "the host name did not resolve"


class Target(NamedTuple):
    """A checked destination. `addresses` are the only ones to connect to."""

    host: str
    port: int
    addresses: tuple[str, ...]


def _effective(address: str):
    """The address a packet really reaches, with any embedded IPv4 unwrapped."""
    ip = ipaddress.ip_address(address.split("%", 1)[0])
    if ip.version == 6:
        if any(ip in net for net in _EMBEDS_IPV4_LOW):
            return ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
        if ip in _6TO4:
            return ipaddress.IPv4Address((int(ip) >> 80) & 0xFFFFFFFF)
    return ip


def is_public(address: str) -> bool:
    """True when `address` is an ordinary, globally routable unicast address."""
    ip = _effective(address)
    if ip.version == 6 and ip not in _GLOBAL_UNICAST:
        return False
    if any(ip.version == net.version and ip in net for net in _NOT_PUBLIC):
        return False
    return ip.is_global and not ip.is_multicast


# ---------------------------------------------------------------------------
# NETLENS_ALLOW_PRIVATE_HOSTS
# ---------------------------------------------------------------------------


class _Allowed(NamedTuple):
    name: str | None        # exact host name, or None when `network` is set
    network: object | None  # address range matched against the resolved address
    port: int | None        # None means any port


def _network(text: str):
    try:
        return ipaddress.ip_network(text)
    except ValueError:
        return None


def _parse_entry(entry: str) -> _Allowed | None:
    """One allow-list entry, or None when it is not understood."""
    network = _network(entry)          # 10.0.0.5, 10.0.0.0/8, ::1
    if network:
        return _Allowed(None, network, None)

    bracketed = re.fullmatch(r"\[([^\]]+)\](?::([0-9]+))?", entry)
    if bracketed:                      # [::1] or [::1]:8080
        host, port = bracketed.groups()
        network = _network(host)
        if network is None:
            return None
    else:                              # host, host:port, 10.0.0.5:8080
        host, sep, port = entry.partition(":")
        if sep and not re.fullmatch(r"[0-9]+", port):
            return None
        network = _network(host)
    if port and not 0 < int(port) < 65536:
        return None

    number = int(port) if port else None
    if network:
        return _Allowed(None, network, number)
    name = host.lower().rstrip(".")
    return _Allowed(name, None, number) if _HOSTNAME_RE.fullmatch(name) else None


def _allow_list() -> tuple[bool, list[_Allowed], list[str]]:
    """(allow everything, entries, entries that were not understood)."""
    everything, entries, rejected = False, [], []
    for raw in os.environ.get(ALLOW_ENV, "").split(","):
        text = raw.strip()
        if not text:
            continue
        if text == "*":
            everything = True
            continue
        parsed = _parse_entry(text)
        if parsed:
            entries.append(parsed)
        else:
            rejected.append(text)
    return everything, entries, rejected


def _is_allowed(entry: _Allowed, host: str, port: int, address: str) -> bool:
    if entry.port is not None and entry.port != port:
        return False
    if entry.name is not None:
        return entry.name == host
    ip = _effective(address)
    return ip.version == entry.network.version and ip in entry.network


# ---------------------------------------------------------------------------
# Resolving and checking
# ---------------------------------------------------------------------------


def numeric_ipv4(host: str) -> str | None:
    """The dotted form of an IPv4 address in any spelling, or None for a name.

    2130706433, 0x7f.1 and 127.1 are all 127.0.0.1. Some system resolvers read them
    and some do not, while curl always does; this gives one answer everywhere.
    """
    if re.fullmatch(r"[0-9a-fx.]+", host):
        try:
            return socket.inet_ntoa(socket.inet_aton(host))
        except OSError:
            pass                       # a name made of those letters
    return None


def _lookup(host: str, port: int) -> list[str]:
    """Every address the system gives for `host`."""
    numeric = numeric_ipv4(host)
    if numeric:
        return [numeric]
    if host.endswith(".localhost"):    # loopback by definition (RFC 6761), known to DNS or not
        host = "localhost"
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(info[4][0] for info in infos))


def _resolve(host: str, port: int, timeout: float | None) -> list[str]:
    """`_lookup` with a time limit, which the system resolver does not offer."""
    outcome: list = []

    def work():
        try:
            outcome.append(_lookup(host, port))
        except (OSError, ValueError) as e:     # ValueError: not a usable host name
            outcome.append(e)

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    thread.join(timeout)
    if not outcome:
        raise UnresolvedHost(f"Timed out resolving host: {host}")
    if isinstance(outcome[0], Exception) or not outcome[0]:
        raise UnresolvedHost(f"Could not resolve host: {host}")
    return outcome[0]


def split_host(url: str) -> tuple[str, int]:
    """(host, port) of an absolute http(s) URL. The host is lower case and has no
    trailing dot, so one host has one spelling."""
    parts = urllib.parse.urlsplit(url)
    host = (parts.hostname or "").rstrip(".")
    if not host or parts.scheme not in _DEFAULT_PORTS:
        raise ValueError(f"Not a fetchable http(s) URL: {url}")
    return host, parts.port or _DEFAULT_PORTS[parts.scheme]


def check(url: str, trusted_host: str | None = None, timeout: float | None = None,
          must_resolve: bool = True) -> Target:
    """Resolve the URL's host and approve its addresses, or raise.

    Every address has to be acceptable: a name that answers with a public and a
    private address is refused, because which one gets used is not ours to pick.
    `trusted_host` names a host the operator configured, which is accepted as is.
    With must_resolve=False a name that does not resolve here is let through with
    no addresses, for requests whose connection is made by a proxy.
    """
    host, port = split_host(url)
    try:
        addresses = _resolve(host, port, timeout)
    except UnresolvedHost:
        if must_resolve:
            raise
        return Target(host, port, ())

    if host != trusted_host:
        everything, entries, rejected = _allow_list()
        for address in addresses:
            if everything or is_public(address):
                continue
            if any(_is_allowed(e, host, port, address) for e in entries):
                continue
            shown = f"[{host}]" if ":" in host else host
            message = (
                f"Refused to fetch {shown}:{port}: {address} is not a public internet "
                f"address. If the operator of this server wants it reachable, they can add "
                f"{shown}:{port} to {ALLOW_ENV}.")
            if rejected:
                message += f" Entries there that were not understood: {', '.join(rejected)}."
            raise BlockedAddress(message)
    return Target(host, port, tuple(addresses))
