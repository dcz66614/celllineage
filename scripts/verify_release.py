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
- every path named by the manifest, ``source_manifest.csv``,
  ``SHA256SUMS.txt`` and the zip is a safe relative path: absolute
  paths, backslashes, empty/``.``/``..`` components are rejected
  outright, and extraction refuses to write outside its staging
  directory (T013 review P2-8 -- a ``../`` entry must never be able to
  escape, however consistent the four listings are);
- the manifest commit is consistent with the repository (P2-8): the
  ``commit`` field records the HEAD the bundle was built from, so it
  need not equal the current HEAD -- committing the bundle itself
  moves HEAD past it. What must hold, when ``root`` is a git checkout:
  the commit exists and is an ancestor-or-equal of HEAD; the bundle
  was built from a clean tree (``working_tree_dirty`` false -- a dirty
  RC is labelled as such by the builder and must be rebuilt after
  committing before it can verify); and every manifest file's blob at
  that commit matches the manifest bytes/SHA-256, proving the commit
  really is the bundle's source. Without a git checkout the commit
  can only be checked for 40-hex shape, which the manifest/disk/zip
  cross-checks still back.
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
verifier catches a one-byte tamper, a truncated zip and a ``../``
traversal entry (all must FAIL) while a pristine copy passes. Corrupt
deflate data surfaces as a problem line, never as a traceback: the
``testzip()`` CRC/decompression pass and every per-entry read convert
``zlib.error``/``EOFError``/``BadZipFile``/``RuntimeError`` into
problems (T013R review P2 -- a mid-zip byte flip used to crash the
tamper leg before the truncation/traversal legs ran). Each self-test
leg is isolated, so all legs always run and report.
Temporary directories honour ``TMPDIR``.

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
import subprocess
import sys
import tempfile
import zipfile
import zlib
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


def unsafe_path_reason(path: str) -> str | None:
    """Why ``path`` is not a safe bundle-relative path, or ``None``.

    Bundle paths are POSIX-style relative paths under the repository
    root (manifest/CSV/sums) or under the zip entry prefix. Anything
    that could escape that root -- absolute paths, drive prefixes,
    backslashes, empty, ``.`` or ``..`` components -- is rejected
    before the path is ever joined onto a directory (P2-8).
    """
    if not path:
        return "empty path"
    if "\\" in path:
        return "backslash in path"
    if path.startswith("/") or re.match(r"^[A-Za-z]:", path):
        return "absolute path"
    for part in path.split("/"):
        if part in ("", ".", ".."):
            return f"{part!r} path component"
    return None


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[bytes] | None:
    try:
        return subprocess.run(
            ["git", "-C", str(root), *args],
            capture_output=True,
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None


def manifest_commit_problems(
    root: Path, manifest: dict[str, object], manifest_map: dict[str, dict[str, object]]
) -> list[str]:
    """Check the manifest commit against the repository (see module docstring).

    No-op beyond the caller's 40-hex shape check when ``root`` is not a
    git checkout or git is unavailable.
    """
    if not (root / ".git").exists():
        return []
    commit = str(manifest.get("commit", ""))
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        return []  # shape already reported by the caller
    problems: list[str] = []
    if manifest.get("working_tree_dirty") is not False:
        problems.append(
            "MANIFEST working_tree_dirty is not false: bundle was built "
            "from an uncommitted tree; commit and rebuild before verifying"
        )
    exists = _git(root, "cat-file", "-e", f"{commit}^{{commit}}")
    if exists is None:
        return problems
    if exists.returncode != 0:
        problems.append(f"MANIFEST commit {commit} is not a commit in this repository")
        return problems
    ancestor = _git(root, "merge-base", "--is-ancestor", commit, "HEAD")
    if ancestor is not None and ancestor.returncode != 0:
        problems.append(
            f"MANIFEST commit {commit} is not an ancestor of HEAD "
            "(bundle was built from a different history than this checkout)"
        )
    if problems:
        return problems
    # Clean build: every manifest file must be byte-identical to its
    # blob at the recorded commit, or the commit is not the source the
    # bundle claims. One `git cat-file --batch` for all paths.
    paths = sorted(manifest_map)
    try:
        batch = subprocess.run(
            ["git", "-C", str(root), "cat-file", "--batch"],
            input="".join(f"{commit}:{path}\n" for path in paths).encode("utf-8"),
            capture_output=True,
            timeout=120,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return problems
    if batch.returncode != 0:
        return problems + [
            f"could not read manifest files at commit {commit} via git cat-file"
        ]
    stream = io.BytesIO(batch.stdout)
    for path in paths:
        header = stream.readline().decode("utf-8", errors="replace").strip()
        parts = header.split(" ")
        if len(parts) != 3 or parts[1] != "blob":
            problems.append(f"manifest file not a blob at commit {commit}: {path}")
            continue
        size = int(parts[2])
        data = stream.read(size)
        stream.read(1)  # trailing newline after each batch object
        entry = manifest_map[path]
        if len(data) != entry["bytes"] or sha256_bytes(data) != entry["sha256"]:
            problems.append(
                f"manifest file differs from commit {commit} blob: {path}"
            )
    return problems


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
        rel_path = str(entry["path"])
        if rel_path in manifest_map:
            problems.append(f"MANIFEST duplicate path: {rel_path}")
        manifest_map[rel_path] = entry
    if [str(e.get("path")) for e in files] != sorted(manifest_map):
        problems.append("MANIFEST files are not sorted by path")
    for rel_path in manifest_map:
        reason = unsafe_path_reason(rel_path)
        if reason is not None:
            problems.append(f"MANIFEST contains unsafe path ({reason}): {rel_path}")
        if any(part in FORBIDDEN_PARTS for part in rel_path.split("/")):
            problems.append(f"MANIFEST contains forbidden path: {rel_path}")
        if rel_path.endswith(FORBIDDEN_SUFFIXES):
            problems.append(f"MANIFEST contains forbidden suffix: {rel_path}")
    problems.extend(manifest_commit_problems(root, manifest, manifest_map))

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
            reason = unsafe_path_reason(row[0])
            if reason is not None:
                problems.append(
                    f"source_manifest.csv contains unsafe path ({reason}): {row[0]}"
                )
            csv_map[row[0]] = (row[1], row[2])
        if set(csv_map) != set(manifest_map):
            problems.append("source_manifest.csv paths != MANIFEST paths")
        for rel_path, entry in manifest_map.items():
            if rel_path in csv_map and csv_map[rel_path] != (
                str(entry["bytes"]), str(entry["sha256"])
            ):
                problems.append(f"source_manifest.csv mismatch for {rel_path}")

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
        reason = unsafe_path_reason(rel)
        if reason is not None:
            problems.append(f"SHA256SUMS.txt contains unsafe path ({reason}): {rel}")
            continue
        target = (
            release_dir / rel[len("release/"):]
            if rel.startswith("release/")
            else root / rel
        )
        if not target.is_file():
            problems.append(f"SHA256SUMS.txt target missing: {rel}")
        elif sha256_bytes(target.read_bytes()) != digest:
            problems.append(f"SHA256SUMS.txt digest mismatch: {rel}")

    # Manifest vs working tree on disk. Unsafe paths were already
    # reported and are never joined onto the root.
    for rel_path, entry in manifest_map.items():
        if unsafe_path_reason(rel_path) is not None:
            continue
        target = root / rel_path
        if not target.is_file():
            problems.append(f"manifest file missing on disk: {rel_path}")
            continue
        data = target.read_bytes()
        if len(data) != entry["bytes"] or sha256_bytes(data) != entry["sha256"]:
            problems.append(
                f"disk file differs from manifest (rebuild needed): {rel_path}"
            )

    # Zip contents vs manifest; extraction + key files + spec literals.
    try:
        archive = zipfile.ZipFile(io.BytesIO(zip_bytes))
    except (zipfile.BadZipFile, EOFError, OSError, RuntimeError, zlib.error) as exc:
        return problems + [f"zip does not open (truncated/corrupt): {exc}"]
    with archive:
        try:
            bad = archive.testzip()
        except (
            zipfile.BadZipFile,
            EOFError,
            OSError,
            RuntimeError,
            NotImplementedError,
            zlib.error,
        ) as exc:
            # A tampered deflate stream raises zlib.error here rather
            # than returning a bad-entry name (T013R P2). That is a
            # verification failure to report, not a crash; the
            # per-entry reads below will name the unreadable entries.
            problems.append(f"zip CRC/decompression failure: {exc}")
        else:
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
            reason = unsafe_path_reason(info.filename) or unsafe_path_reason(rel)
            if reason is not None:
                problems.append(
                    f"zip contains unsafe path ({reason}): {info.filename}"
                )
                continue
            if any(part in FORBIDDEN_PARTS for part in rel.split("/")):
                problems.append(f"zip contains forbidden path: {info.filename}")
            try:
                data = archive.read(info.filename)
            except (
                KeyError,
                RuntimeError,
                zipfile.BadZipFile,
                EOFError,
                OSError,
                NotImplementedError,
                zlib.error,
            ) as exc:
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
            # Defence in depth: unsafe entries were rejected above and
            # never reach `extracted`, but extraction still refuses to
            # write outside the staging directory.
            if unsafe_path_reason(rel) is not None:
                problems.append(f"refusing to extract unsafe path: {rel}")
                continue
            target = (extract_root / rel).resolve()
            if not target.is_relative_to(extract_root.resolve()):
                problems.append(f"refusing to extract outside staging: {rel}")
                continue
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


def _verify_leg(root: Path, release_dir: Path) -> tuple[list[str], str | None]:
    """Run verify() for one self-test leg without letting it abort the rest.

    Returns (problems, raised). A raised exception is a self-test
    failure in its own right -- verify() must report corrupt bundles
    as problem lines, never crash on them (T013R P2) -- but it must
    not stop the remaining legs from running.
    """
    try:
        return verify(root, release_dir), None
    except Exception as exc:  # noqa: BLE001 -- leg isolation, reported below
        return [], f"{type(exc).__name__}: {exc}"


def self_test(root: Path, release_dir: Path) -> list[str]:
    """Prove tamper/truncation/traversal are caught; return failures.

    All four legs (pristine, one-byte tamper, truncated zip, ``../``
    traversal entry) always run, even if an earlier leg fails or the
    verifier raises on a corrupt copy.
    """
    failures: list[str] = []
    version = read_version(root) or ""
    zip_name = f"celllineage-{version}-source.zip"
    with tempfile.TemporaryDirectory(prefix="celllineage-selftest-") as staging:
        base = Path(staging)

        pristine = base / "pristine"
        shutil.copytree(release_dir, pristine)
        problems, raised = _verify_leg(root, pristine)
        if raised is not None:
            print(f"self-test pristine copy: FAIL verifier raised {raised}")
            failures.append(f"pristine copy verifier raised {raised}")
        else:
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
        problems, raised = _verify_leg(root, tampered)
        if raised is not None:
            print(f"self-test one-byte tamper: FAIL verifier raised {raised}")
            failures.append(f"one-byte tamper verifier raised {raised}")
        else:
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
        zip_data = zip_path.read_bytes()
        zip_path.write_bytes(zip_data[: len(zip_data) // 2])
        problems, raised = _verify_leg(root, truncated)
        if raised is not None:
            print(f"self-test truncated zip: FAIL verifier raised {raised}")
            failures.append(f"truncated zip verifier raised {raised}")
        else:
            print(f"self-test truncated zip: "
                  f"{'correctly FAIL' if problems else 'NOT CAUGHT'} "
                  f"({len(problems)} problem(s))")
            for problem in problems:
                print(f"  - {problem}")
            if not problems:
                failures.append("truncated zip was not caught")

        traversal = base / "traversal"
        shutil.copytree(release_dir, traversal)
        zip_path = traversal / zip_name
        try:
            with zipfile.ZipFile(io.BytesIO(zip_path.read_bytes())) as source:
                entries = [
                    (info, source.read(info.filename))
                    for info in source.infolist()
                ]
            buffer = io.BytesIO()
            with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
                for info, entry_data in entries:
                    archive.writestr(info, entry_data)
                evil = zipfile.ZipInfo(
                    f"celllineage-{version}/../../evil.txt",
                    date_time=ZIP_DATE_TIME,
                )
                archive.writestr(evil, b"escape")
            zip_path.write_bytes(buffer.getvalue())
        except Exception as exc:  # noqa: BLE001 -- leg isolation
            raised = f"{type(exc).__name__}: {exc}"
            print(f"self-test ../ traversal entry: FAIL setup raised {raised}")
            failures.append(f"../ traversal setup raised {raised}")
            return failures
        problems, raised = _verify_leg(root, traversal)
        if raised is not None:
            print(f"self-test ../ traversal entry: FAIL verifier raised {raised}")
            failures.append(f"../ traversal verifier raised {raised}")
        else:
            caught = any("unsafe path" in problem for problem in problems)
            print(f"self-test ../ traversal entry: "
                  f"{'correctly FAIL' if caught else 'NOT CAUGHT'} "
                  f"({len(problems)} problem(s))")
            for problem in problems:
                print(f"  - {problem}")
            if not caught:
                failures.append("../ traversal entry was not caught as unsafe")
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
    else:
        print(f"VERIFY PASS: {release_dir} matches manifest, disk, "
              "and spec literals")
    failures: list[str] = []
    if args.self_test:
        # Run every leg even when the bundle itself fails verification
        # (for example disk files edited since the build): the
        # tamper/truncation/traversal legs are evidence about the
        # verifier, and skipping them would hide exactly the crash
        # class the self-test exists to expose. The exit code still
        # reflects both results.
        failures = self_test(root, release_dir)
        if failures:
            print(f"SELF-TEST FAIL: {failures}")
        else:
            print("SELF-TEST PASS: pristine verifies; tamper, truncation and "
                  "traversal caught")
    return 1 if problems or failures else 0


if __name__ == "__main__":
    sys.exit(main())
