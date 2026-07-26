"""Shared test setup.

The fetcher keeps process-wide state — a response cache and a per-host timestamp
used for politeness spacing. Left alone, one test's fetch is served to the next
from cache, or delays it, which shows up later as a failure that has nothing to
do with the test that reports it. Every test starts from a clean slate, and
opts in to caching or spacing explicitly when that is what it is testing.
"""

import pytest

from netlens_mcp import fetcher


@pytest.fixture(autouse=True)
def isolate_fetcher_state(monkeypatch):
    fetcher._CACHE.clear()
    fetcher._LAST_HIT.clear()
    monkeypatch.setenv("NETLENS_CACHE_TTL", "0")
    monkeypatch.setenv("NETLENS_HOST_DELAY", "0")
    yield
    fetcher._CACHE.clear()
    fetcher._LAST_HIT.clear()
