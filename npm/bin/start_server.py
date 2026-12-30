"""Run the server bundled in ../server.

The launcher starts this with `python -I`, which leaves the current folder and the
PYTHON* variables out of the import path, so only the standard library and the
bundled package can be imported.
"""

import os
import signal
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "server"))

from netlens_mcp.server import main_sync

# End at once on an interrupt. Python's own handling waits for the thread that reads
# stdin, which returns only when the client sends another line or closes the pipe.
signal.signal(signal.SIGINT, signal.SIG_DFL)

main_sync()
