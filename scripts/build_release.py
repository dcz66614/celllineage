"""Deterministic source-release builder for CellLineage (P061-T012, A14).

Builds, under ``release/``:

- ``celllineage-<version>-source.zip`` -- the source tree under a
  ``celllineage-<version>/`` prefix, entries sorted by path, zip
  timestamps normalized to 1980-01-01, fixed external attributes, so
  rebuilding from the same tree yields byte-identical output;
- ``source_manifest.csv`` -- ``path,bytes,sha256`` for every file in the
  zip (paths relative to the repository root, sorted);
- ``MANIFEST.json`` -- project, version, git commit, file count, the zip
  path/bytes/SHA-256, and the same per-file list as the CSV;
- ``SHA256SUMS.txt`` -- ``sha256sum -c`` compatible digests (paths
  relative to the repository root) for the zip, both manifests, and
  ``uv.lock``.

File list: git-tracked files plus untracked files that are not
git-ignored (``git ls-files --cached --others --exclude-standard``), so a
release candidate built before the final commit still contains the
scripts and evidence that belong to it. ``release/`` itself, virtualenvs,
caches, build output, and ``*.pyc`` are always excluded. ``MANIFEST.json``
records the HEAD commit and whether the working tree was dirty, so an
RC built from an uncommitted tree is labelled as such; rebuild after
committing for the final bundle (the bytes then differ only if file
contents differ).

No timestamps are embedded anywhere, so two consecutive builds from an
unchanged tree produce identical zip, manifests, and sums.

Usage (repository root): ``uv run python scripts/build_release.py``
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import re
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
ZIP_DATE_TIME = (1980, 1, 1, 0, 0, 0)
FORBIDDEN_PARTS = {
    ".git", ".venv", "__pycache__", ".mypy_cache", ".pytest_cache",
    ".ruff_cache", ".hypothesis", "build", "dist", "release",
}
FORBIDDEN_SUFFIXES = (".pyc", ".pyo", ".whl", ".egg-info")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_version(root: Path) -> str:
    pyproject = (root / "pyproject.toml").read_text(encoding="utf-8")
    match = re.search(r'(?m)^version\s*=\s*"([^"]+)"', pyproject)
    if not match:
        raise SystemExit("build_release: no version in pyproject.toml")
    return match.group(1)


def git_output(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True, text=True, check=True, timeout=60,
    ).stdout


def release_files(root: Path) -> list[str]:
    """Sorted repo-relative paths that belong in the source zip."""
    out = git_output(
        root, "ls-files", "--cached", "--others", "--exclude-standard"
    )
    files = []
    for line in out.splitlines():
        rel = line.strip()
        if not rel:
            continue
        if any(part in FORBIDDEN_PARTS for part in rel.split("/")):
            continue
        if rel.endswith(FORBIDDEN_SUFFIXES):
            continue
        if not (root / rel).is_file():
            continue
        files.append(rel)
    return sorted(set(files))


def build(root: Path, release_dir: Path) -> dict[str, Any]:
    version = read_version(root)
    prefix = f"celllineage-{version}/"
    zip_name = f"celllineage-{version}-source.zip"
    files = release_files(root)
    if not files:
        raise SystemExit("build_release: no files to package")

    entries: list[dict[str, Any]] = []
    payloads: dict[str, bytes] = {}
    for rel in files:
        data = (root / rel).read_bytes()
        payloads[rel] = data
        entries.append(
            {"path": rel, "bytes": len(data), "sha256": sha256_bytes(data)}
        )

    release_dir.mkdir(parents=True, exist_ok=True)
    zip_path = release_dir / zip_name
    buffer = io.BytesIO()
    with zipfile.ZipFile(
        buffer, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9
    ) as archive:
        for rel in files:
            info = zipfile.ZipInfo(prefix + rel, date_time=ZIP_DATE_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = 3  # Unix, regardless of build host
            info.external_attr = 0o644 << 16
            archive.writestr(info, payloads[rel])
    zip_bytes = buffer.getvalue()
    zip_path.write_bytes(zip_bytes)

    csv_buffer = io.StringIO()
    writer = csv.writer(csv_buffer, lineterminator="\n")
    writer.writerow(["path", "bytes", "sha256"])
    for entry in entries:
        writer.writerow([entry["path"], entry["bytes"], entry["sha256"]])
    csv_bytes = csv_buffer.getvalue().encode("utf-8")
    (release_dir / "source_manifest.csv").write_bytes(csv_bytes)

    try:
        commit = git_output(root, "rev-parse", "HEAD").strip()
        dirty = bool(git_output(root, "status", "--porcelain").strip())
    except (OSError, subprocess.SubprocessError):
        commit, dirty = "unknown", True
    manifest = {
        "project": "celllineage",
        "version": version,
        "commit": commit,
        "working_tree_dirty": dirty,
        "file_count": len(entries),
        "zip": {
            "path": f"release/{zip_name}",
            "bytes": len(zip_bytes),
            "sha256": sha256_bytes(zip_bytes),
            "entry_prefix": prefix,
            "entry_timestamps": "1980-01-01T00:00:00 (normalized)",
        },
        "files": entries,
    }
    manifest_bytes = (
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n"
    ).encode("utf-8")
    (release_dir / "MANIFEST.json").write_bytes(manifest_bytes)

    sums_targets = [
        (f"release/{zip_name}", zip_bytes),
        ("release/MANIFEST.json", manifest_bytes),
        ("release/source_manifest.csv", csv_bytes),
        ("uv.lock", (root / "uv.lock").read_bytes()),
    ]
    sums_text = "".join(
        f"{sha256_bytes(data)}  {path}\n" for path, data in sums_targets
    )
    (release_dir / "SHA256SUMS.txt").write_text(sums_text, encoding="utf-8")
    return manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--release-dir", type=Path, default=None,
                        help="default: <root>/release")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    release_dir = (args.release_dir or root / "release").resolve()
    manifest = build(root, release_dir)
    zip_info = manifest["zip"]
    print(f"Built {zip_info['path']}: {manifest['file_count']} files, "
          f"{zip_info['bytes']} bytes, sha256 {zip_info['sha256']}")
    print(f"Commit {manifest['commit']} "
          f"(working tree dirty: {manifest['working_tree_dirty']})")
    print(f"Wrote {release_dir / 'MANIFEST.json'}, "
          f"{release_dir / 'source_manifest.csv'}, "
          f"{release_dir / 'SHA256SUMS.txt'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
