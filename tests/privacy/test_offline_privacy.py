"""Offline-privacy gate (PROJECT_BOOK section 11, acceptance A8; task T011).

What this module proves, and how:

1. No first-party source file under ``src/celllineage`` imports or calls a
   network client (``requests``, ``urllib``/``urllib.request``, ``socket``,
   ``httpx``, ``aiohttp``, ``ftplib``, ``smtplib``, ``http.client`` and
   friends), including through ``__import__`` / ``importlib.import_module``
   with a literal module name.
2. No first-party source file references an external ``http(s)://``
   resource. Documentation-link strings are handled by an explicit
   allowlist, ``ALLOWED_DOC_URLS``, which is currently **empty**: adding a
   URL to the source fails this test until a reviewer adds the exact URL
   to the allowlist with a justification. Even an allowlisted URL fails if
   it appears in a resource-loading context (``src=``, ``href=``, ``url(``,
   ``@import``, ``<script``, ``<link``, ``fetch(``), because a doc link
   must never become a runtime fetch.
3. No first-party source reads environment variables at all
   (``os.environ`` / ``os.getenv`` / ``environ.get``), so no environment
   secret (API key, token, proxy credential) can be picked up at runtime.
4. ``.streamlit/config.toml`` keeps usage stats off, binds ``127.0.0.1``
   and caps uploads at the 50 MiB input limit.
5. The exported HTML report contains no external reference. The detailed
   HTML assertions also live in
   ``tests/unit/test_report.py::test_html_has_no_external_resources_and_states_boundary``
   and ``tests/integration/test_audit_e2e.py``; the check here is a small
   independent re-export so the privacy gate stands on its own.

The scanner itself is tested against constructed violating samples
(``test_scanner_catches_*``), so a scanner regression that stops flagging
real violations fails loudly instead of silently passing. Those samples
are string literals inside this test file; the scanner's scope is
``src/celllineage`` only, never ``tests/``.

Scope note: this gate covers first-party code. Transitive dependencies of
Streamlit (for example ``requests``/``urllib3``) are network-capable
libraries that CellLineage never imports; they are inventoried in
THIRD_PARTY_NOTICES.md. The claim verified here is that *our* code opens
no network connection, loads no remote resource and sends no telemetry.
"""

from __future__ import annotations

import ast
import re
import tomllib
from pathlib import Path

import pytest

from celllineage.core.audit import run_audit
from celllineage.core.normalize import normalize_table
from celllineage.core.report import export_report
from celllineage.io.csv import IDENTITY_COLUMN_MAP

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SRC_DIR = _REPO_ROOT / "src" / "celllineage"
_CONFIG_PATH = _REPO_ROOT / ".streamlit" / "config.toml"

# Module roots (or dotted prefixes) that must never be imported by
# first-party code. ``urllib`` is banned whole: nothing in this project
# needs URL parsing, and banning the root also covers urllib.request.
BANNED_IMPORT_PREFIXES = (
    "requests",
    "urllib",
    "socket",
    "httpx",
    "aiohttp",
    "ftplib",
    "smtplib",
    "http.client",
    "http.server",
    "telnetlib",
    "poplib",
    "imaplib",
    "nntplib",
    "xmlrpc",
    "websockets",
    "websocket",
    "curl_cffi",
    "pycurl",
)

# Attribute/name calls that indicate a network operation even without a
# banned import in the same file (e.g. reached via an alias).
BANNED_CALL_NAMES = frozenset(
    {
        "urlopen",
        "urlretrieve",
        "create_connection",
        "getaddrinfo",
        "gethostbyname",
    }
)

# Exact documentation URLs allowed as inert strings in first-party source.
# Empty on purpose: any http(s) string in src/ is a violation until a
# reviewer adds the exact URL here with a justification comment. An
# allowlisted URL still fails in a resource-loading context (below).
ALLOWED_DOC_URLS: frozenset[str] = frozenset()

_URL_RE = re.compile(r"https?://[^\s\"'<>)\]]+")
_RESOURCE_CONTEXT_RE = re.compile(
    r"(src\s*=|href\s*=|url\(\s*['\"]?|@import|<script|<link|fetch\s*\()"
    r"[^\"'\n]{0,40}https?://",
    re.IGNORECASE,
)


def _is_banned_module(module: str) -> bool:
    return any(
        module == prefix or module.startswith(prefix + ".")
        for prefix in BANNED_IMPORT_PREFIXES
    )


def scan_source(source: str, filename: str = "<sample>") -> list[str]:
    """Return privacy violations found in one Python source text.

    Pure function over text so the scanner can be unit-tested on
    constructed violating samples without touching the real tree.
    """
    violations: list[str] = []
    tree = ast.parse(source, filename=filename)

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if _is_banned_module(alias.name):
                    violations.append(
                        f"{filename}:{node.lineno}: banned import {alias.name!r}"
                    )
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if _is_banned_module(module):
                violations.append(
                    f"{filename}:{node.lineno}: banned import from {module!r}"
                )
            # `from os import environ` / `from os import getenv`
            if module == "os":
                for alias in node.names:
                    if alias.name in {"environ", "getenv"}:
                        violations.append(
                            f"{filename}:{node.lineno}: environment access "
                            f"via from os import {alias.name}"
                        )
        elif isinstance(node, ast.Call):
            func = node.func
            # Dynamic imports with a literal module name.
            is_dynamic_import = (
                isinstance(func, ast.Name) and func.id == "__import__"
            ) or (
                isinstance(func, ast.Attribute) and func.attr == "import_module"
            )
            if is_dynamic_import and node.args:
                first = node.args[0]
                if isinstance(first, ast.Constant) and isinstance(first.value, str):
                    if _is_banned_module(first.value):
                        violations.append(
                            f"{filename}:{node.lineno}: banned dynamic import "
                            f"{first.value!r}"
                        )
            # Bare network call names, e.g. urlopen(...).
            if isinstance(func, ast.Name) and func.id in BANNED_CALL_NAMES:
                violations.append(
                    f"{filename}:{node.lineno}: banned network call {func.id}()"
                )
            if isinstance(func, ast.Attribute):
                if func.attr in BANNED_CALL_NAMES:
                    violations.append(
                        f"{filename}:{node.lineno}: banned network call "
                        f".{func.attr}()"
                    )
                # os.getenv(...) / environ.get(...)
                if func.attr == "getenv":
                    violations.append(
                        f"{filename}:{node.lineno}: environment access via getenv()"
                    )
                if func.attr == "get" and isinstance(func.value, ast.Attribute):
                    if func.value.attr == "environ":
                        violations.append(
                            f"{filename}:{node.lineno}: environment access "
                            "via environ.get()"
                        )
        elif isinstance(node, ast.Attribute):
            # os.environ[...] / os.environ.X (any environ attribute access)
            if node.attr == "environ":
                violations.append(
                    f"{filename}:{node.lineno}: environment access via .environ"
                )

    # External URL references anywhere in the text (strings, comments,
    # docstrings). Allowlisted doc URLs pass only outside resource
    # contexts; everything else fails.
    for match in _URL_RE.finditer(source):
        url = match.group(0).rstrip(".,;:")
        line = source.count("\n", 0, match.start()) + 1
        if url not in ALLOWED_DOC_URLS:
            violations.append(
                f"{filename}:{line}: external URL reference {url!r} "
                "(not in ALLOWED_DOC_URLS)"
            )
    for match in _RESOURCE_CONTEXT_RE.finditer(source):
        line = source.count("\n", 0, match.start()) + 1
        violations.append(
            f"{filename}:{line}: external resource load context: "
            f"{match.group(0)!r}"
        )

    return violations


def _src_files() -> list[Path]:
    return sorted(_SRC_DIR.rglob("*.py"))


# ---------------------------------------------------------------------------
# The real tree
# ---------------------------------------------------------------------------


def test_src_tree_is_nonempty() -> None:
    # Guard against the scan silently covering nothing (moved tree etc.).
    files = _src_files()
    assert len(files) >= 10, f"expected the celllineage package, found {files}"


def test_no_network_imports_or_calls_in_src() -> None:
    violations: list[str] = []
    for path in _src_files():
        violations.extend(
            scan_source(path.read_text(encoding="utf-8"), str(path.relative_to(_REPO_ROOT)))
        )
    assert violations == [], "\n".join(violations)


def test_streamlit_config_offline() -> None:
    config = tomllib.loads(_CONFIG_PATH.read_text(encoding="utf-8"))
    assert config["browser"]["gatherUsageStats"] is False
    assert config["server"]["address"] == "127.0.0.1"
    assert config["server"]["headless"] is True
    # Aligned with the 50 MiB CSV cap (celllineage.io.csv.MAX_CSV_BYTES).
    assert config["server"]["maxUploadSize"] == 50
    # No external reference hiding anywhere in the config text.
    assert not _URL_RE.search(_CONFIG_PATH.read_text(encoding="utf-8"))


def test_html_export_has_no_external_reference(tmp_path: Path) -> None:
    rows = [
        {
            "sequence_id": "SYN-PRIV",
            "frame": frame,
            "track_id": "1",
            "x": float(frame),
            "y": 0.0,
        }
        for frame in range(6)
    ]
    report = run_audit(normalize_table(rows, IDENTITY_COLUMN_MAP))
    manifest = export_report(report, tmp_path, formats=("html",))
    page = manifest.files["html"].read_text(encoding="utf-8")
    assert "http://" not in page
    assert "https://" not in page
    assert "<script" not in page
    assert "<link" not in page
    assert "src=" not in page
    assert "href=" not in page


# ---------------------------------------------------------------------------
# The scanner must actually be able to fail (constructed violating samples)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "sample",
    [
        "import requests\nrequests.get('x')\n",
        "from urllib.request import urlopen\nurlopen('x')\n",
        "import urllib.request\n",
        "import socket\nsocket.create_connection(('127.0.0.1', 9))\n",
        "import httpx\nhttpx.get('x')\n",
        "import aiohttp\n",
        "import ftplib\n",
        "import smtplib\n",
        "from http.client import HTTPSConnection\n",
        "import importlib\nimportlib.import_module('requests')\n",
        "__import__('socket')\n",
        "urlopen('x')\n",
    ],
)
def test_scanner_catches_network_samples(sample: str) -> None:
    assert scan_source(sample), f"scanner missed violating sample: {sample!r}"


@pytest.mark.parametrize(
    "sample",
    [
        "CDN = 'https://cdn.example.com/lib.js'\n",
        "# see https://example.com/docs for details\nx = 1\n",
        "html = '<script src=\"https://cdn.example.com/x.js\"></script>'\n",
        "css = '@import url(https://fonts.example.com/f.css);'\n",
    ],
)
def test_scanner_catches_external_url_samples(sample: str) -> None:
    assert scan_source(sample), f"scanner missed URL sample: {sample!r}"


@pytest.mark.parametrize(
    "sample",
    [
        "import os\nkey = os.environ['SOME_API_KEY']\n",
        "import os\nkey = os.getenv('SOME_TOKEN')\n",
        "from os import environ\nkey = environ.get('SOME_SECRET')\n",
        "from os import getenv\nkey = getenv('SOME_PASSWORD')\n",
    ],
)
def test_scanner_catches_environment_secret_samples(sample: str) -> None:
    assert scan_source(sample), f"scanner missed env sample: {sample!r}"


def test_scanner_passes_clean_sample() -> None:
    clean = (
        "import csv\n"
        "import hashlib\n"
        "from pathlib import Path\n\n"
        "def digest(path: Path) -> str:\n"
        "    return hashlib.sha256(path.read_bytes()).hexdigest()\n"
    )
    assert scan_source(clean) == []
