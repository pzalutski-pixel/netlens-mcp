"""Run `python -m netlens_mcp` as the MCP stdio server."""

import sys

# `python -m` puts the current folder first on the import path, ahead of the standard
# library, so a json.py lying there would run in place of the real one.
if not getattr(sys.flags, "safe_path", sys.flags.isolated):
    del sys.path[0]

from netlens_mcp.server import main_sync

main_sync()
