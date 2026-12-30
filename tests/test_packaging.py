"""Checks on the files a release touches, which nothing else reads until it is out."""

import json
import re
from pathlib import Path

import pytest

import netlens_mcp

ROOT = Path(__file__).resolve().parent.parent

# server.json and the npm package are not part of the source distribution.
needs_repo = pytest.mark.skipif(not (ROOT / "server.json").exists(), reason="not a repository checkout")


def _read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


@needs_repo
def test_every_version_agrees():
    server = json.loads(_read("server.json"))
    versions = {
        "pyproject.toml": re.search(r'^version = "(.+)"$', _read("pyproject.toml"), re.M).group(1),
        "npm/package.json": json.loads(_read("npm/package.json"))["version"],
        "server.json": server["version"],
        **{f"server.json {p['registryType']}": p["version"] for p in server["packages"]},
        "CHANGELOG.md": re.search(r"^## \[(.+?)\]", _read("CHANGELOG.md"), re.M).group(1),
    }
    assert versions == dict.fromkeys(versions, netlens_mcp.__version__)


@needs_repo
def test_every_setting_is_documented():
    source = "".join(p.read_text(encoding="utf-8") for p in (ROOT / "src/netlens_mcp").glob("*.py"))
    settings = set(re.findall(r'"(NETLENS_[A-Z_]+)"', source))
    assert "NETLENS_ALLOW_PRIVATE_HOSTS" in settings
    for readme in ("README.md", "npm/README.md"):
        assert settings == set(re.findall(r"^\| `(NETLENS_\w+)` \|", _read(readme), re.M)), readme
    for package in json.loads(_read("server.json"))["packages"]:
        assert settings == {v["name"] for v in package["environmentVariables"]}, package["registryType"]


@needs_repo
def test_only_the_jobs_that_publish_can_publish():
    """A job that installs development tools must not hold a token that can release."""
    head, jobs = _read(".github/workflows/release.yml").split("\njobs:\n")
    assert re.search(r"^permissions:\n  contents: read\n$", head + "\n", re.M) and "write" not in head
    parts = re.split(r"^  ([a-z-]+):\n", jobs, flags=re.M)[1:]
    jobs = dict(zip(parts[::2], parts[1::2]))
    writes = {name: set(re.findall(r"^      ([a-z-]+): write", text, re.M)) for name, text in jobs.items()}
    assert {name: w for name, w in writes.items() if w} == {
        "publish-pypi": {"id-token"}, "publish-npm": {"id-token"}, "publish-mcp-registry": {"id-token"},
        "github-release": {"contents"}}
    assert not [name for name, w in writes.items() if w and "pip install" in jobs[name]]


@needs_repo
@pytest.mark.parametrize("name", ["release.yml", "publish-mcp-registry.yml"])
def test_a_failed_download_fails_the_workflow(name):
    downloads = re.findall(r"curl .*", _read(f".github/workflows/{name}"))
    assert downloads and all(" -fsSL --retry " in line and "| tar" not in line for line in downloads)


@needs_repo
def test_the_registry_accepts_the_description():
    assert len(json.loads(_read("server.json"))["description"]) <= 100
