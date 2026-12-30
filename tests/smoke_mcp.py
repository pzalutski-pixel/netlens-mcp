"""End-to-end smoke test: drive the built server over stdio, as a client would.

The unit suite exercises functions; this exercises the program. Every defect that
reached a release so far was invisible to the unit tests and obvious the moment
the tool was actually run — a PDF returned as binary, links that could not be
followed, a bare KeyError as an error message. This runs in CI on every platform
so those are caught before a tag rather than after one.

Uses a local HTTP server rather than the internet: CI must not depend on a third
party being up, and the assertions need content that does not change. That server
is private by the reader's rules, so it is allowed by address and port, and a
second one that is not allowed stands in for everything that must stay closed.

Run directly:  python tests/smoke_mcp.py
"""

import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

PAGE = b"""<!doctype html><html><head><title>Smoke Page</title></head><body>
<header><nav><a href="/">Home</a></nav></header>
<main>
  <h1>Main Heading</h1>
  <p>The body text of the article, long enough to be chosen as content.
     It mentions <a href="sub/page">a relative link</a> and
     <a href="javascript:void(0)">a script handler</a>.</p>
  <h2>Second Section</h2>
  <p>Content belonging to the second section only.</p>
  <table><tr><th>Key</th><th>Value</th></tr><tr><td>a</td><td>1</td></tr></table>
  <div style="display:none">HIDDEN MARKER</div>
</main>
<footer>footer text</footer></body></html>"""


class Handler(BaseHTTPRequestHandler):
    internal = ""

    def do_GET(self):
        if self.path in ("/moved", "/to-internal"):
            self.send_response(302)
            self.send_header("Location", "/dir/page" if self.path == "/moved" else self.internal)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if self.path.startswith("/pdf"):
            body, ctype = b"%PDF-1.5\nbinary junk here", "application/pdf"
        elif self.path.startswith("/text"):
            body, ctype = b"key:\n  nested: 1\n", "text/plain"
        else:
            body, ctype = PAGE, "text/html; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def main() -> int:
    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    base = f"http://127.0.0.1:{httpd.server_port}"
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    other = HTTPServer(("127.0.0.1", 0), Handler)
    Handler.internal = f"http://127.0.0.1:{other.server_port}/page"
    threading.Thread(target=other.serve_forever, daemon=True).start()

    src = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
    env = dict(os.environ, PYTHONPATH=src, PYTHONUTF8="1",
               NETLENS_HOST_DELAY="0", NETLENS_CACHE_TTL="0",
               NETLENS_ALLOW_PRIVATE_HOSTS=f"127.0.0.1:{httpd.server_port}")
    proc = subprocess.Popen([sys.executable, "-m", "netlens_mcp"],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, env=env, text=True,
                            encoding="utf-8", bufsize=1)
    counter = [0]

    def rpc(method, params=None):
        counter[0] += 1
        proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": counter[0],
                                     "method": method, "params": params or {}}) + "\n")
        proc.stdin.flush()
        return json.loads(proc.stdout.readline())

    def fetch(**args):
        r = rpc("tools/call", {"name": "web_fetch", "arguments": args})
        if "error" in r:
            return f"<<ERROR {r['error']['code']}: {r['error']['message']}>>"
        return r["result"]["content"][0]["text"]

    checks: list[tuple[str, bool]] = []
    try:
        init = rpc("initialize", {"protocolVersion": "2025-06-18"})
        checks.append(("initialize", init["result"]["serverInfo"]["name"] == "netlens-mcp"))

        tools = {t["name"] for t in rpc("tools/list")["result"]["tools"]}
        checks.append(("tools listed", tools == {"web_fetch", "web_search"}))

        md = fetch(url=base + "/page")
        checks.append(("content extracted", "Main Heading" in md and "body text" in md))
        checks.append(("hidden content filtered", "HIDDEN MARKER" not in md))
        checks.append(("relative link resolved", f"{base}/sub/page" in md))
        checks.append(("javascript href dropped", "javascript:" not in md))
        checks.append(("table rendered", "| Key | Value |" in md and "| --- | --- |" in md))

        outline = fetch(url=base + "/page", mode="outline")
        checks.append(("outline lists sections", "Second Section" in outline and "chars" in outline))

        section = fetch(url=base + "/page", section="Second Section")
        checks.append(("section isolated",
                       "second section only" in section and "body text" not in section))

        nolinks = fetch(url=base + "/page", links="none")
        checks.append(("links=none drops urls", "a relative link" in nolinks and base + "/sub" not in nolinks))

        pdf = fetch(url=base + "/pdf")
        checks.append(("pdf reported not dumped", "a PDF document" in pdf and "binary junk" not in pdf))

        checks.append(("plain text kept as is", fetch(url=base + "/text").endswith("key:\n  nested: 1\n")))

        raw = fetch(url=base + "/page", mode="raw")
        checks.append(("raw returns html", "<!doctype html>" in raw.lower()))

        moved = fetch(url=base + "/moved")
        checks.append(("links follow a redirect", f"{base}/dir/sub/page" in moved))

        for name, url in (("private address refused", Handler.internal),
                          ("redirect to it refused", base + "/to-internal")):
            refused = fetch(url=url)
            checks.append((name, "NETLENS_ALLOW_PRIVATE_HOSTS" in refused and "Main Heading" not in refused))

        missing = fetch()
        checks.append(("missing argument rejected", "-32602" in missing or "requires" in missing))

        bad = rpc("tools/call", {"name": "no_such_tool", "arguments": {}})
        checks.append(("unknown tool is a protocol error", bad.get("error", {}).get("code") == -32602))

        proc.stdin.write('7\n[{"jsonrpc": "2.0", "id": "b", "method": "ping"}]\n')
        proc.stdin.flush()
        replies = [json.loads(proc.stdout.readline()) for _ in range(2)]
        invalid, batch = sorted(replies, key=lambda m: isinstance(m, list))
        checks.append(("malformed message survived", invalid["error"]["code"] == -32600))
        checks.append(("batch answered", batch == [{"jsonrpc": "2.0", "id": "b", "result": {}}]))

        checks.append(("ping", rpc("ping").get("result") == {}))
    finally:
        try:
            proc.stdin.close()
            proc.wait(timeout=10)
        except Exception:
            proc.kill()
        httpd.shutdown()
        other.shutdown()

    width = max(len(n) for n, _ in checks)
    for name, ok in checks:
        print(f"  [{'PASS' if ok else 'FAIL'}] {name.ljust(width)}")
    failed = [n for n, ok in checks if not ok]
    if failed:
        print(f"\n{len(failed)} smoke check(s) failed: {', '.join(failed)}")
        err = proc.stderr.read()
        if err.strip():
            print("server stderr:\n" + err[:2000])
        return 1
    print(f"\nall {len(checks)} smoke checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
