# netlens-mcp

[![npm](https://img.shields.io/npm/v/netlens-mcp.svg)](https://www.npmjs.com/package/netlens-mcp)
[![PyPI](https://img.shields.io/pypi/v/netlens-mcp.svg)](https://pypi.org/project/netlens-mcp/)
[![License: Apache 2.0](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](https://github.com/pzalutski-pixel/netlens-mcp/blob/main/LICENSE)

An MCP server for **unobstructed web reading**: it fetches any public URL directly with
browser-like headers — past `robots.txt` and naive bot blocks — and returns the
**full page** as clean, ad-stripped Markdown, not a summary.

## Requirements

- **Python 3.10+** installed and on PATH

## Quick Start

```json
{
  "mcpServers": {
    "netlens": {
      "command": "npx",
      "args": ["-y", "netlens-mcp"]
    }
  }
}
```

## What This Package Does

This npm package bundles the full NetLens server (pure Python, no pip install and
no network dependency after install). It:

1. Finds Python 3.10+ on `PATH`, never in the folder it is started from
2. Launches the bundled MCP server over stdio

Zero external Python dependencies — the server uses only the standard library.

## Tools

- **`web_search`** — search the web and get real result links (title/URL/snippet),
  not summaries. Selectable engine (DuckDuckGo → Mojeek → Bing, or SearXNG).
- **`web_fetch`** — fetch any page as full, clean Markdown. Modes: `article`
  (main content, default), `full` (whole body, every block of links included), `raw`
  (HTML), `outline` (headings with sizes). `section` returns one part of a long page.
  Plain text, Markdown, JSON and XML are returned as they are.

## Configuration

| Environment Variable | Default | Description |
|---|---|---|
| `NETLENS_ALLOW_PRIVATE_HOSTS` | — | Private addresses that may be fetched, e.g. `localhost:3000, 192.168.1.20`. All others are refused |
| `NETLENS_SEARCH_ENGINE` | `auto` | Default search backend: `auto`, `duckduckgo`, `bing`, `mojeek`, `searxng` |
| `NETLENS_SEARXNG_URL` | — | Base URL of a SearXNG instance; tried first in `auto` mode |
| `NETLENS_SEARXNG_TIMEOUT` | `8` | Seconds before an unreachable SearXNG is skipped |
| `NETLENS_USER_AGENT` | Chrome UA | Override the request User-Agent |
| `NETLENS_MAX_BYTES` | `10485760` | Cap on a single response; the download stops there |
| `NETLENS_CACHE_TTL` | `300` | Seconds to reuse a fetched page; `0` disables caching |
| `NETLENS_HOST_DELAY` | `0.5` | Minimum seconds between requests to the same host |
| `NETLENS_REQUEST_TIMEOUT` | `120` | Ceiling on a single tool call |

## Documentation

Full documentation and tool reference: [GitHub](https://github.com/pzalutski-pixel/netlens-mcp)
