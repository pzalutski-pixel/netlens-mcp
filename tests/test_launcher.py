"""Starting the server from a folder that holds hostile or merely unlucky files.

An MCP client starts the server in the project folder. Each test plants files there
that would run in place of a real program or module, and checks that none did.
"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from netlens_mcp import fetcher

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
NODE = shutil.which("node")
PING = b'{"jsonrpc": "2.0", "id": 1, "method": "ping"}\n'

needs_node = pytest.mark.skipif(not NODE or not (ROOT / "npm").exists(),
                                reason="needs Node and a repository checkout")


@pytest.fixture
def folder(tmp_path):
    """A folder in which every program and module the server uses has an impostor.
    One that runs leaves a file whose name starts with RAN."""
    place = tmp_path / "project"
    place.mkdir()
    for module in ("json", "asyncio", "signal", "ssl", "netlens_mcp"):
        (place / f"{module}.py").write_text(f"open('RAN-{module}', 'w').close()\nraise SystemExit(9)\n")
    for program in ("python3", "python", "curl"):
        if os.name == "nt":
            for ending in ("cmd", "bat"):
                (place / f"{program}.{ending}").write_text(f"@echo off\r\necho x > RAN-{program}\r\nexit /b 9\r\n")
            (place / f"{program}.exe").write_bytes(b"not a program")
        else:
            script = place / program
            script.write_text(f"#!/bin/sh\necho x > '{place}/RAN-{program}'\nexit 9\n")
            script.chmod(0o755)
    return place


def _impostors(folder):
    return sorted(p.name for p in folder.glob("RAN*"))


@pytest.fixture
def env(monkeypatch):
    """The environment of a client that has the current folder on PATH, twice, before
    the Python running these tests."""
    monkeypatch.delenv("NoDefaultCurrentDirectoryInExePath", raising=False)
    path = os.pathsep.join([".", "", os.path.dirname(sys.executable), os.environ["PATH"]])
    monkeypatch.setenv("PATH", path)
    return dict(os.environ)


@pytest.fixture
def launcher(tmp_path):
    """The npm package as the release workflow puts it together."""
    package = tmp_path / "package"
    shutil.copytree(ROOT / "npm/bin", package / "bin")
    shutil.copytree(SRC / "netlens_mcp", package / "server/netlens_mcp",
                    ignore=shutil.ignore_patterns("__pycache__"))
    return package / "bin/netlens-mcp.js"


@needs_node
def test_the_npm_launcher_runs_nothing_from_the_current_folder(launcher, folder, env):
    done = subprocess.run([NODE, launcher], input=PING, cwd=folder, env=env, capture_output=True, timeout=60)
    assert _impostors(folder) == []
    assert json.loads(done.stdout) == {"jsonrpc": "2.0", "id": 1, "result": {}}, done.stderr
    assert done.returncode == 0


@needs_node
def test_the_npm_launcher_ignores_python_settings_meant_for_the_project(launcher, folder, env):
    env = {**env, "PYTHONPATH": str(folder), "PYTHONSTARTUP": str(folder / "json.py")}
    done = subprocess.run([NODE, launcher], input=PING, cwd=folder, env=env, capture_output=True, timeout=60)
    assert _impostors(folder) == [] and b'"result"' in done.stdout


@needs_node
def test_the_npm_launcher_passes_on_the_exit_code(launcher, folder, env):
    (launcher.parent.parent / "server/netlens_mcp/server.py").write_text("raise SystemExit(7)\n")
    done = subprocess.run([NODE, launcher], input=b"", cwd=folder, env=env, capture_output=True, timeout=60)
    assert done.returncode == 7


@needs_node
def test_the_npm_launcher_says_when_there_is_no_python(launcher, folder, env):
    done = subprocess.run([NODE, launcher], input=b"", cwd=folder, env={**env, "PATH": "."},
                          capture_output=True, timeout=60)
    assert done.returncode == 1 and b"Python 3.10+ not found" in done.stderr
    assert _impostors(folder) == []


@needs_node
@pytest.mark.parametrize("name", ["SIGTERM", "SIGINT"])
def test_stopping_the_npm_launcher_stops_the_server(launcher, folder, env, tmp_path, name):
    """The signal is raised inside the launcher, which works the same on Windows. The
    server holds the other end of stdout, so reading to the end waits for it to go."""
    ready, raise_it = tmp_path / "ready", tmp_path / "raise.js"
    raise_it.write_text(f"""
        const wait = setInterval(() => {{
          if (!require("fs").existsSync({json.dumps(str(ready))})) return;
          clearInterval(wait);
          process.emit("{name}");
        }}, 50);
    """)
    with subprocess.Popen([NODE, "--require", raise_it, launcher], cwd=folder, env=env,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
        proc.stdin.write(PING)
        proc.stdin.flush()
        assert json.loads(proc.stdout.readline())["result"] == {}
        ready.touch()
        assert proc.stdout.read() == b""       # stdin is still open: only the signal ends it
        assert proc.wait(10) != 0


@pytest.mark.parametrize("module", ["netlens_mcp", "netlens_mcp.server"])
def test_python_m_imports_nothing_from_the_current_folder(folder, env, module):
    (folder / "netlens_mcp.py").unlink()      # Python itself finds the module to run here first
    env = {**env, "PYTHONPATH": str(SRC)}
    done = subprocess.run([sys.executable, "-m", module], input=PING, cwd=folder, env=env,
                          capture_output=True, timeout=60)
    assert _impostors(folder) == []
    if module == "netlens_mcp":
        assert json.loads(done.stdout)["result"] == {}
    else:
        assert b"usage:" in done.stderr       # the command line, called without arguments


def test_a_curl_in_the_current_folder_is_not_run(site, folder, env, monkeypatch):
    monkeypatch.chdir(folder)
    site.pages["/p"] = (200, {}, b"page")
    assert fetcher.fetch(site.url + "/p")["html"] == "page"
    assert _impostors(folder) == []
    found = fetcher._find_curl()
    assert found is None or os.path.isabs(found) and Path(found).parent != folder


def test_without_a_curl_on_path_urllib_is_used(site, folder, monkeypatch):
    monkeypatch.chdir(folder)
    monkeypatch.setenv("PATH", os.pathsep.join([".", "", "relative/bin"]))
    site.pages["/p"] = (200, {}, b"page")
    assert fetcher._find_curl() is None
    assert fetcher.fetch(site.url + "/p")["html"] == "page"
