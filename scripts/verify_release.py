"""Fail-closed verification of the CellLineage release bundle (P061-T012, A14).

Checks the bundle built by ``scripts/build_release.py`` and exits non-zero,
printing one line per problem, on *any* mismatch:

- ``release/`` contains the zip, ``MANIFEST.json``, ``source_manifest.csv``
  and ``SHA256SUMS.txt``; the manifest parses and its version agrees with
  ``pyproject.toml`` and ``celllineage.__version__`` (read as text);
- the zip's byte count and SHA-256 match the manifest, its entries are
  sorted, duplicate-free, timestamp-normalized, free of forbidden paths
  (``.venv``, caches, ``release/`` itself, ``*.pyc``), and every entry's
  bytes/SHA-256 match the manifest file list;
- ``source_manifest.csv`` rows equal the manifest file list;
- ``SHA256SUMS.txt`` lists exactly the expected paths and every digest
  matches the file on disk;
- every manifest file still matches the working tree on disk (so evidence
  edited after the build fails verification until a rebuild);
- the zip extracts to a fresh temporary directory with all key files
  present and hash-identical to the manifest;
- specification literals hold in the extracted tree: the
  ``celllineage.report/1`` schema string, the README synthetic-boundary
  statement (PROJECT_BOOK section 12.3) and ``UNDETERMINED`` honesty
  boundary, the loopback bind and disabled usage stats in
  ``.streamlit/config.toml`` (section 11 / A8), and the MIT license.

``--self-test`` copies the bundle to a temporary directory and proves the
verifier catches a one-byte tamper and a truncated zip (both must FAIL)
while a pristine copy passes. Temporary directories honour ``TMPDIR``.

Usage (repository root):
    uv run python scripts/verify_release.py [--self-test]
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import re
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ZIP_DATE_TIME = (1980, 1, 1, 0, 0, 0)
FORBIDDEN_PARTS = {
    ".git", ".venv", "__pycache__", ".mypy_cache", ".pytest_cache",
    ".ruff_cache", ".hypothesis", "build", "dist", "release",
}
FORBIDDEN_SUFFIXES = (".pyc", ".pyo", ".whl")
KEY_FILES = (
    "README.md",
    "LICENSE",
    "THIRD_PARTY_NOTICES.md",
    "pyproject.toml",
    "uv.lock",
    ".streamlit/config.toml",
    "presets/trackmate_csv.json",
    "docs/LIMITATIONS.md",
    "docs/RULE_CATALOG.md",
    "docs/INPUT_SCHEMA.md",
    "src/celllineage/__init__.py",
    "src/celllineage/cli.py",
    "src/celllineage/core/types.py",
    "src/celllineage/core/normalize.py",
    "src/celllineage/core/audit.py",
    "src/celllineage/core/report.py",
    "src/celllineage/ui/app.py",
    "scripts/benchmark_audit.py",
    "scripts/build_release.py",
    "scripts/verify_release.py",
    "evidence/performance/benchmark-10k.json",
    "evidence/performance/benchmark-10k.txt",
)
# (relative path, literal that must appear) -- frozen-spec strings, so a
# bundle that silently drops the schema name or the honesty/privacy
# boundaries fails verification instead of shipping.
SPEC_LITERALS = (
    ("src/celllineage/core/types.py", 'REPORT_SCHEMA = "celllineage.report/1"'),
    ("src/celllineage/core/report.py", "celllineage.report/1"),
    ("README.md", "celllineage.report/1"),
    ("README.md", "Synthetic-only validation"),
    ("README.md", "not** accuracy on real microscopy"),
    ("README.md", "UNDETERMINED"),
    ("README.md", "127.0.0.1"),
    (".streamlit/config.toml", "gatherUsageStats = false"),
    (".streamlit/config.toml", 'address = "127.0.0.1"'),
    ("LICENSE", "MIT License"),
)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_version(root: Path) -> str | None:
    try:
        pyproject = (root / "pyproject.toml").read_text(encoding="utf-8")
    except OSError:
        return None
    match = re.search(r'(?m)^version\s*=\s*"([^"]+)"', pyproject)
    return match.group(1) if match else None


def read_package_version(root: Path) -> str | None:
    try:
        init = (root / "src" / "celllineage" / "__init__.py").read_text(
            encoding="utf-8"
        )
    except OSError:
        return None
    match = re.search(r'(?m)^__version__\s*=\s*"([^"]+)"', init)
    return match.group(1) if match else None


def expected_sums_paths(version: str) -> list[str]:
    return [
        f"release/celllineage-{version}-source.zip",
        "release/MANIFEST.json",
        "release/source_manifest.csv",
        "uv.lock",
    ]


def verify(root: Path, release_dir: Path) -> list[str]:
    """Return a list of problems; empty means the bundle verifies."""
    problems: list[str] = []
    version = read_version(root)
    if version is None:
        return ["pyproject.toml missing or has no version"]
    package_version = read_package_version(root)
    if package_version != version:
        problems.append(
            f"version mismatch: pyproject {version!r} != "
            f"celllineage.__version__ {package_version!r}"
        )
    zip_name = f"celllineage-{version}-source.zip"
    prefix = f"celllineage-{version}/"
    zip_path = release_dir / zip_name
    manifest_path = release_dir / "MANIFEST.json"
    csv_path = release_dir / "source_manifest.csv"
    sums_path = release_dir / "SHA256SUMS.txt"
    for path in (zip_path, manifest_path, csv_path, sums_path):
        if not path.is_file():
            problems.append(f"missing release file: {path}")
    if problems:
        return problems

    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return problems + [f"MANIFEST.json does not parse: {exc}"]
    if manifest.get("project") != "celllineage":
        problems.append(f"MANIFEST project {manifest.get('project')!r} != 'celllineage'")
    if manifest.get("version") != version:
        problems.append(
            f"MANIFEST version {manifest.get('version')!r} != pyproject {version!r}"
        )
    if not re.fullmatch(r"[0-9a-f]{40}", str(manifest.get("commit", ""))):
        problems.append("MANIFEST commit is not a 40-hex git SHA")
    files = manifest.get("files")
    if not isinstance(files, list) or not files:
        return problems + ["MANIFEST files list missing or empty"]
    if manifest.get("file_count") != len(files):
        problems.append(
            f"MANIFEST file_count {manifest.get('file_count')} != {len(files)} files"
        )
    manifest_map: dict[str, dict[str, object]] = {}
    for entry in files:
        if not isinstance(entry, dict) or not {"path", "bytes", "sha256"} <= set(entry):
            problems.append(f"MANIFEST file entry malformed: {entry!r}")
            continue
        path = str(entry["path"])
        if path in manifest_map:
            problems.append(f"MANIFEST duplicate path: {path}")
        manifest_map[path] = entry
    if [str(e.get("path")) for e in files] != sorted(manifest_map):
        problems.append("MANIFEST files are not sorted by path")
    for path in manifest_map:
        if any(part in FORBIDDEN_PARTS for part in path.split("/")):
            problems.append(f"MANIFEST contains forbidden path: {path}")
        if path.endswith(FORBIDDEN_SUFFIXES):
            problems.append(f"MANIFEST contains forbidden suffix: {path}")

    # Zip bytes vs manifest.
    zip_bytes = zip_path.read_bytes()
    zip_info = manifest.get("zip") or {}
    if zip_info.get("path") != f"release/{zip_name}":
        problems.append(f"MANIFEST zip path {zip_info.get('path')!r} unexpected")
    if zip_info.get("bytes") != len(zip_bytes):
        problems.append(
            f"zip bytes {len(zip_bytes)} != MANIFEST {zip_info.get('bytes')}"
        )
    if zip_info.get("sha256") != sha256_bytes(zip_bytes):
        problems.append("zip SHA-256 does not match MANIFEST (tampered or stale)")
    if zip_info.get("entry_prefix") != prefix:
        problems.append(f"MANIFEST entry_prefix {zip_info.get('entry_prefix')!r} "
                        f"!= {prefix!r}")

    # source_manifest.csv vs manifest.
    try:
        rows = list(csv.reader(io.StringIO(csv_path.read_text(encoding="utf-8"))))
    except OSError as exc:
        rows = []
        problems.append(f"source_manifest.csv unreadable: {exc}")
    if not rows or rows[0] != ["path", "bytes", "sha256"]:
        problems.append("source_manifest.csv header is not path,bytes,sha256")
    else:
        csv_map = {}
        for row in rows[1:]:
            if len(row) != 3:
                problems.append(f"source_manifest.csv malformed row: {row!r}")
                continue
            csv_map[row[0]] = (row[1], row[2])
        if set(csv_map) != set(manifest_map):
            problems.append("source_manifest.csv paths != MANIFEST paths")
        for path, entry in manifest_map.items():
            if path in csv_map and csv_map[path] != (
                str(entry["bytes"]), str(entry["sha256"])
            ):
                problems.append(f"source_manifest.csv mismatch for {path}")

    # SHA256SUMS.txt: exact expected set, digests match disk.
    sums_seen: dict[str, str] = {}
    for line in sums_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        match = re.fullmatch(r"([0-9a-f]{64})  (.+)", line)
        if not match:
            problems.append(f"SHA256SUMS.txt malformed line: {line!r}")
            continue
        if match.group(2) in sums_seen:
            problems.append(f"SHA256SUMS.txt duplicate path: {match.group(2)}")
        sums_seen[match.group(2)] = match.group(1)
    if sorted(sums_seen) != sorted(expected_sums_paths(version)):
        problems.append(
            f"SHA256SUMS.txt paths {sorted(sums_seen)} != expected "
            f"{sorted(expected_sums_paths(version))}"
        )
    for rel, digest in sums_seen.items():
        target = (
            release_dir / rel[len("release/"):]
            if rel.startswith("release/")
            else root / rel
        )
        if not target.is_file():
            problems.append(f"SHA256SUMS.txt target missing: {rel}")
        elif sha256_bytes(target.read_bytes()) != digest:
            problems.append(f"SHA256SUMS.txt digest mismatch: {rel}")

    # Manifest vs working tree on disk.
    for path, entry in manifest_map.items():
        target = root / path
        if not target.is_file():
            problems.append(f"manifest file missing on disk: {path}")
            continue
        data = target.read_bytes()
        if len(data) != entry["bytes"] or sha256_bytes(data) != entry["sha256"]:
            problems.append(
                f"disk file differs from manifest (rebuild needed): {path}"
            )

    # Zip contents vs manifest; extraction + key files + spec literals.
    try:
        archive = zipfile.ZipFile(io.BytesIO(zip_bytes))
    except zipfile.BadZipFile as exc:
        return problems + [f"zip does not open (truncated/corrupt): {exc}"]
    with archive:
        bad = archive.testzip()
        if bad is not None:
            problems.append(f"zip CRC failure at entry: {bad}")
        names = archive.namelist()
        if names != sorted(names):
            problems.append("zip entries are not sorted")
        if len(names) != len(set(names)):
            problems.append("zip contains duplicate entries")
        expected_names = sorted(prefix + path for path in manifest_map)
        if names != expected_names:
            problems.append(
                "zip entry set != manifest file set "
                f"(zip {len(names)} entries, manifest {len(expected_names)})"
            )
        extracted: dict[str, bytes] = {}
        for info in archive.infolist():
            if info.date_time != ZIP_DATE_TIME:
                problems.append(
                    f"zip entry timestamp not normalized: {info.filename} "
                    f"{info.date_time}"
                )
            rel = info.filename[len(prefix):] if info.filename.startswith(prefix) \
                else info.filename
            if any(part in FORBIDDEN_PARTS for part in rel.split("/")):
                problems.append(f"zip contains forbidden path: {info.filename}")
            try:
                data = archive.read(info.filename)
            except (KeyError, RuntimeError, zipfile.BadZipFile) as exc:
                problems.append(f"zip entry unreadable: {info.filename}: {exc}")
                continue
            extracted[rel] = data
            entry = manifest_map.get(rel)
            if entry is not None and (
                len(data) != entry["bytes"]
                or sha256_bytes(data) != entry["sha256"]
            ):
                problems.append(f"zip entry differs from manifest: {rel}")

    with tempfile.TemporaryDirectory(prefix="celllineage-verify-") as staging:
        extract_root = Path(staging) / f"celllineage-{version}"
        for rel, data in extracted.items():
            target = extract_root / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        for key_file in KEY_FILES:
            if not (extract_root / key_file).is_file():
                problems.append(f"key file missing after extraction: {key_file}")
        for rel, literal in SPEC_LITERALS:
            target = extract_root / rel
            if not target.is_file():
                problems.append(f"spec-literal file missing: {rel}")
            elif literal not in target.read_text(encoding="utf-8", errors="replace"):
                problems.append(f"spec literal missing in {rel}: {literal!r}")
    return problems


def self_test(root: Path, release_dir: Path) -> list[str]:
    """Prove tamper/truncation are caught; return self-test failures."""
    failures: list[str] = []
    version = read_version(root) or ""
    zip_name = f"celllineage-{version}-source.zip"
    with tempfile.TemporaryDirectory(prefix="celllineage-selftest-") as staging:
        base = Path(staging)

        pristine = base / "pristine"
        shutil.copytree(release_dir, pristine)
        problems = verify(root, pristine)
        print(f"self-test pristine copy: "
              f"{'PASS (no problems)' if not problems else 'FAIL ' + str(problems)}")
        if problems:
            failures.append("pristine copy did not verify")

        tampered = base / "tampered"
        shutil.copytree(release_dir, tampered)
        zip_path = tampered / zip_name
        data = bytearray(zip_path.read_bytes())
        data[len(data) // 2] ^= 0xFF  # flip every bit of one byte
        zip_path.write_bytes(bytes(data))
        problems = verify(root, tampered)
        print(f"self-test one-byte tamper: "
              f"{'correctly FAIL' if problems else 'NOT CAUGHT'} "
              f"({len(problems)} problem(s))")
        for problem in problems:
            print(f"  - {problem}")
        if not problems:
            failures.append("one-byte tamper was not caught")

        truncated = base / "truncated"
        shutil.copytree(release_dir, truncated)
        zip_path = truncated / zip_name
        data = zip_path.read_bytes()
        zip_path.write_bytes(data[: len(data) // 2])
        problems = verify(root, truncated)
        print(f"self-test truncated zip: "
              f"{'correctly FAIL' if problems else 'NOT CAUGHT'} "
              f"({len(problems)} problem(s))")
        for problem in problems:
            print(f"  - {problem}")
        if not problems:
            failures.append("truncated zip was not caught")
    return failures


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--release-dir", type=Path, default=None,
                        help="default: <root>/release")
    parser.add_argument("--self-test", action="store_true",
                        help="also prove tamper/truncation detection on copies")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    release_dir = (args.release_dir or root / "release").resolve()

    problems = verify(root, release_dir)
    if problems:
        print(f"VERIFY FAIL: {len(problems)} problem(s)")
        for problem in problems:
            print(f"  - {problem}")
        return 1
    print(f"VERIFY PASS: {release_dir} matches manifest, disk, and spec literals")
    if args.self_test:
        failures = self_test(root, release_dir)
        if failures:
            print(f"SELF-TEST FAIL: {failures}")
            return 1
        print("SELF-TEST PASS: pristine verifies; tamper and truncation caught")
    return 0


if __name__ == "__main__":
    sys.exit(main())
