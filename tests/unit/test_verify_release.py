"""P2-8 tests: verify_release path safety and manifest-commit rules.

The manifest commit records the HEAD the bundle was built from; it
need not equal the current HEAD (committing the bundle moves HEAD),
but it must exist in this repository, be an ancestor-or-equal of
HEAD, come from a clean tree, and match the manifest file blobs.
Paths named by the bundle must never escape the repository/staging
root (``../``, absolute, backslash).
"""

from __future__ import annotations

import hashlib
import importlib.util
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

_REPO = Path(__file__).resolve().parents[2]


def _load_verify() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "verify_release", _REPO / "scripts" / "verify_release.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


verify_release = _load_verify()


@pytest.mark.parametrize(
    "path",
    [
        "../evil.txt",
        "a/../../evil.txt",
        "celllineage-0.1.0/../../evil.txt",
        "/abs/evil.txt",
        "C:/evil.txt",
        "a\\evil.txt",
        "a//b.txt",
        "./a.txt",
        "a/./b.txt",
        "",
    ],
)
def test_unsafe_paths_rejected(path: str) -> None:
    assert verify_release.unsafe_path_reason(path) is not None


@pytest.mark.parametrize(
    "path",
    ["README.md", "src/celllineage/cli.py", "release/MANIFEST.json", ".gitignore"],
)
def test_safe_paths_accepted(path: str) -> None:
    assert verify_release.unsafe_path_reason(path) is None


def _git(root: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip()


@pytest.fixture()
def git_root(tmp_path: Path) -> tuple[Path, str, dict[str, dict[str, object]]]:
    """A two-commit repo; manifest describes the first commit's tree."""
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "test@example.invalid")
    _git(root, "config", "user.name", "Test")
    payload = b"hello\n"
    (root / "a.txt").write_bytes(payload)
    _git(root, "add", "a.txt")
    _git(root, "commit", "-q", "-m", "first")
    first = _git(root, "rev-parse", "HEAD")
    (root / "b.txt").write_bytes(b"second\n")
    _git(root, "add", "b.txt")
    _git(root, "commit", "-q", "-m", "second")
    manifest_map: dict[str, dict[str, object]] = {
        "a.txt": {
            "path": "a.txt",
            "bytes": len(payload),
            "sha256": hashlib.sha256(payload).hexdigest(),
        }
    }
    return root, first, manifest_map


def test_manifest_commit_ancestor_of_head_passes(
    git_root: tuple[Path, str, dict[str, dict[str, object]]],
) -> None:
    root, first, manifest_map = git_root
    manifest: dict[str, object] = {"commit": first, "working_tree_dirty": False}
    assert verify_release.manifest_commit_problems(root, manifest, manifest_map) == []


def test_manifest_commit_dirty_build_fails(
    git_root: tuple[Path, str, dict[str, dict[str, object]]],
) -> None:
    root, first, manifest_map = git_root
    manifest: dict[str, object] = {"commit": first, "working_tree_dirty": True}
    problems = verify_release.manifest_commit_problems(root, manifest, manifest_map)
    assert any("working_tree_dirty" in problem for problem in problems)


def test_manifest_commit_unknown_or_foreign_fails(
    git_root: tuple[Path, str, dict[str, dict[str, object]]],
) -> None:
    root, _first, manifest_map = git_root
    manifest: dict[str, object] = {
        "commit": "0" * 40,
        "working_tree_dirty": False,
    }
    problems = verify_release.manifest_commit_problems(root, manifest, manifest_map)
    assert any("not a commit" in problem for problem in problems)


def test_manifest_commit_blob_mismatch_fails(
    git_root: tuple[Path, str, dict[str, dict[str, object]]],
) -> None:
    root, first, manifest_map = git_root
    manifest_map["a.txt"] = {
        "path": "a.txt",
        "bytes": 6,
        "sha256": hashlib.sha256(b"tamper").hexdigest(),
    }
    manifest: dict[str, object] = {"commit": first, "working_tree_dirty": False}
    problems = verify_release.manifest_commit_problems(root, manifest, manifest_map)
    assert any("differs from commit" in problem for problem in problems)


def test_manifest_commit_non_git_root_is_shape_only(tmp_path: Path) -> None:
    manifest: dict[str, object] = {
        "commit": "a" * 40,
        "working_tree_dirty": True,
    }
    assert verify_release.manifest_commit_problems(tmp_path, manifest, {}) == []
