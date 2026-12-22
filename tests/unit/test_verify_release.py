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


def _write_minimal_bundle(root: Path) -> Path:
    """A minimal tree + release/ bundle that verify() accepts.

    Non-git root, so the manifest commit is shape-checked only; every
    KEY_FILES entry and SPEC_LITERALS string is present, and the zip /
    MANIFEST.json / source_manifest.csv / SHA256SUMS.txt listings all
    agree with the files on disk. A large repetitive file keeps the
    zip big enough that self_test()'s mid-zip byte flip lands in
    deflate data (the T013R zlib.error crash site), not only in
    headers.
    """
    import csv
    import io
    import json
    import zipfile

    contents: dict[str, bytes] = {
        rel: b"# fixture\n" for rel in verify_release.KEY_FILES
    }
    contents.update(
        {
            "pyproject.toml": b'[project]\nname = "celllineage"\nversion = "0.1.0"\n',
            "src/celllineage/__init__.py": b'__version__ = "0.1.0"\n',
            "README.md": (
                b"celllineage.report/1\nSynthetic-only validation; "
                b"not** accuracy on real microscopy.\nUNDETERMINED\n127.0.0.1\n"
            ),
            ".streamlit/config.toml": (
                b'[browser]\ngatherUsageStats = false\n'
                b'[server]\naddress = "127.0.0.1"\n'
            ),
            "LICENSE": b"MIT License\n",
            "src/celllineage/core/types.py": (
                b'REPORT_SCHEMA = "celllineage.report/1"\n'
            ),
            "src/celllineage/core/report.py": b"# celllineage.report/1\n",
            "uv.lock": b"# lock fixture\n",
            "docs/LIMITATIONS.md": (b"repetitive fixture line\n" * 4000),
        }
    )
    for rel, data in contents.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)

    files = [
        {
            "path": rel,
            "bytes": len(contents[rel]),
            "sha256": hashlib.sha256(contents[rel]).hexdigest(),
        }
        for rel in sorted(contents)
    ]
    release_dir = root / "release"
    release_dir.mkdir(parents=True, exist_ok=True)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for entry in files:
            info = zipfile.ZipInfo(
                f"celllineage-0.1.0/{entry['path']}",
                date_time=verify_release.ZIP_DATE_TIME,
            )
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, contents[str(entry["path"])])
    zip_bytes = buffer.getvalue()
    (release_dir / "celllineage-0.1.0-source.zip").write_bytes(zip_bytes)

    manifest = {
        "project": "celllineage",
        "version": "0.1.0",
        "commit": "a" * 40,
        "working_tree_dirty": False,
        "file_count": len(files),
        "files": files,
        "zip": {
            "path": "release/celllineage-0.1.0-source.zip",
            "bytes": len(zip_bytes),
            "sha256": hashlib.sha256(zip_bytes).hexdigest(),
            "entry_prefix": "celllineage-0.1.0/",
        },
    }
    manifest_bytes = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode()
    (release_dir / "MANIFEST.json").write_bytes(manifest_bytes)

    csv_buffer = io.StringIO()
    writer = csv.writer(csv_buffer, lineterminator="\n")
    writer.writerow(["path", "bytes", "sha256"])
    for entry in files:
        writer.writerow([entry["path"], entry["bytes"], entry["sha256"]])
    csv_bytes = csv_buffer.getvalue().encode()
    (release_dir / "source_manifest.csv").write_bytes(csv_bytes)

    sums = {
        "release/celllineage-0.1.0-source.zip": hashlib.sha256(zip_bytes).hexdigest(),
        "release/MANIFEST.json": hashlib.sha256(manifest_bytes).hexdigest(),
        "release/source_manifest.csv": hashlib.sha256(csv_bytes).hexdigest(),
        "uv.lock": hashlib.sha256(contents["uv.lock"]).hexdigest(),
    }
    (release_dir / "SHA256SUMS.txt").write_text(
        "".join(f"{digest}  {rel}\n" for rel, digest in sorted(sums.items())),
        encoding="utf-8",
    )
    return release_dir


def test_self_test_all_legs_run_and_pass(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """T013R P2 regression: self_test() must not crash on the tamper leg.

    The mid-zip byte flip corrupts deflate data, so verify() meets
    zlib.error in testzip()/entry reads; it must report problems and
    the truncation and traversal legs must still run.
    """
    root = tmp_path / "repo"
    root.mkdir()
    release_dir = _write_minimal_bundle(root)
    assert verify_release.verify(root, release_dir) == []

    failures = verify_release.self_test(root, release_dir)

    assert failures == []
    out = capsys.readouterr().out
    assert "self-test pristine copy: PASS" in out
    assert "self-test one-byte tamper: correctly FAIL" in out
    assert "self-test truncated zip: correctly FAIL" in out
    assert "self-test ../ traversal entry: correctly FAIL" in out


def test_main_self_test_exit_zero_on_clean_bundle(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    release_dir = _write_minimal_bundle(root)

    exit_code = verify_release.main(
        ["--root", str(root), "--release-dir", str(release_dir), "--self-test"]
    )

    assert exit_code == 0
    out = capsys.readouterr().out
    assert "VERIFY PASS" in out
    assert "SELF-TEST PASS" in out
