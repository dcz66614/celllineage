# How to reproduce CellLineage 0.1.0

Every number below was measured on 2026-12-22 on the build VM recorded
in `evidence/environment.txt`. Timings vary with machine load; pass/fail
outcomes and counts should not.

## Environment

- Python 3.12 (pinned `>=3.12,<3.13` in `pyproject.toml`); measured on
  CPython 3.12.3, Linux x86_64 (kernel 7.0.0-58-generic), 4 logical
  CPUs, about 8 GiB RAM.
- [uv](https://docs.astral.sh/uv/) 0.13.15 for the locked environment
  (`uv.lock`). Locked key versions: numpy 2.5.5, pandas 3.1.2,
  networkx 3.7, pydantic 2.14.4, streamlit 1.69.0, plotly 7.2.0;
  dev: pytest 9.2.0, hypothesis 6.177.3, ruff 0.17.8, mypy 2.5.0.
- No GPU, account, API key, or paid service. Everything runs locally
  and offline; the only network use is uv/pip fetching packages during
  install.
- Windows is **not tested** (`WINDOWS_NOT_TESTED` in
  `evidence/environment.txt`). The commands below are the Linux ones
  that were actually run.

## Install

From the repository root (or from the extracted release zip):

```bash
uv sync
uv run celllineage --version
```

Expected: `celllineage 0.1.0`, exit code 0.

Without uv, into your own Python 3.12 environment (versions then come
from the package index, not `uv.lock`):

```bash
pip install -e .
celllineage --version
```

## Tests, lint, types

```bash
uv run ruff check .
uv run mypy src
uv run mypy src scripts
uv run pytest -q
```

Expected (2026-12-22, this VM):

- ruff: `All checks passed!`, exit 0.
- mypy: `Success: no issues found in 19 source files` (`src`), and
  `22 source files` with `scripts` included, exit 0.
- pytest: **315 passed** (about 21 s here), exit 0. The suite covers
  unit rules, property/oracle tests over the synthetic fixtures,
  CLI/UI integration (Streamlit AppTest), and the offline-privacy scan.

If `/tmp` is small on your machine, point `TMPDIR` at a roomy
directory before running pytest; the suite uses temporary directories
for report and release-bundle fixtures.

## Synthetic gate (week-1 metrics)

```bash
uv run python tests/integration/test_week1_gate.py \
    --output evidence/week1-metrics.json
```

Expected: exit 0 and `P061-T007 week-1 gate: PASS`, with seed
20261129, 500 fixtures (dev 400 / holdout 100), and these holdout
results — the same numbers archived in `evidence/week1-metrics.json`
and `evidence/test-logs/week1-gate.txt`:

| Gate | Result | Threshold |
|---|---|---|
| Holdout macro-F1, 4 observable classes (duplicate 15, parent/division 19, time gap 16, observable swap 17) | 1.0000 (precision/recall 1.0000 each) | >= 0.95 |
| Holdout clean-fixture false-positive rate | 0.0000 (0/26; 0/140 overall) | <= 0.05 |
| Hard structural invariants, exact oracle match | 500/500 | == 1.0 |
| Unobservable-swap abstention (`UNDETERMINED`) | 7/7 holdout, 50/50 overall | == 1.0 |
| Determinism sample (same input/config, same report hash) | 24/24 | == 1.0 |

The evaluator rewrites `evidence/week1-metrics.json`; its `commit`
field records the current git HEAD and `generated_at` the run time, so
those two fields change between runs while the metrics should not.

**Boundary:** these numbers cover only this project's synthetic fault
model (generated fixtures with injected faults of known kinds). They
are not accuracy on real microscopy data and do not show that all real
ID switches are identifiable. See `docs/LIMITATIONS.md`.

## Performance benchmark (10,000 detections)

```bash
uv run python scripts/benchmark_audit.py --output-dir build/benchmark
```

Two scenarios, 10,000 detections each, 20 timed runs each after a
warm-up; the gate is P95 <= 5 s for normalize + audit + JSON export.
Expected: exit 0 and `OVERALL PASS` in
`build/benchmark/benchmark-10k.txt`. Measured here on 2026-12-22:
`typical_lineage` median 0.706 s / P95 1.089 s; `stress_dense`
(250 simultaneous tracklets) median 0.711 s / P95 0.841 s. The archived
run in `evidence/performance/` (median 0.654 s / P95 0.709 s and
0.733 s / 1.057 s) differs only by machine load. Without
`--output-dir` the script writes into `evidence/performance/` and
overwrites the archived evidence.

## Release bundle: build and verify

```bash
uv run python scripts/build_release.py
uv run python scripts/verify_release.py
uv run python scripts/verify_release.py --self-test
```

`build_release.py` writes `release/celllineage-0.1.0-source.zip`,
`release/MANIFEST.json`, `release/source_manifest.csv`, and
`release/SHA256SUMS.txt`. The zip is deterministic: sorted entries,
timestamps normalized to 1980-01-01, so rebuilding from the same tree
produces byte-identical output.

Order matters, and the first build after a source change is a
two-step: commit the source, build (the manifest records
`working_tree_dirty: true`, because the build itself just rewrote the
tracked `release/` files), commit `release/`, then build again — the
second build rewrites a byte-identical zip/CSV from a clean tree, so
the manifest records `working_tree_dirty: false` — and only then
verify. Commit the regenerated `MANIFEST.json`/`SHA256SUMS.txt`
afterwards.
`verify_release.py` is fail-closed: it cross-checks the manifest, zip,
CSV, and sums against each other, against the files on disk, and
against the manifest commit's blobs, and checks frozen-spec literals
(report schema name, synthetic-boundary and `UNDETERMINED` statements,
loopback bind, disabled usage stats, MIT license). Editing any
packaged file after building therefore makes verification FAIL with
`disk file differs from manifest (rebuild needed)` until you commit
and rebuild — that is the intended behaviour, not a bug.

Expected on a clean build: exit 0, `VERIFY PASS: ... matches manifest,
disk, and spec literals`. With `--self-test` it additionally proves
detection on copies and prints all four legs:

```text
self-test pristine copy: PASS (no problems)
self-test one-byte tamper: correctly FAIL (...)
self-test truncated zip: correctly FAIL (...)
self-test ../ traversal entry: correctly FAIL (...)
SELF-TEST PASS: pristine verifies; tamper, truncation and traversal caught
```

To check an extracted bundle instead, unzip
`celllineage-0.1.0-source.zip` into a fresh directory, `uv sync`
there, and rerun the test and CLI commands above; `SHA256SUMS.txt`
can be checked with `sha256sum -c` from the repository root.

## CLI reproduction

Generate the fixed synthetic fixtures and demo table, audit the demo,
and validate the report:

```bash
uv run celllineage synthetic --seed 20261129 --fixtures 500 \
    --output build/synthetic
uv run celllineage audit build/synthetic/demo.csv --output build/audit
uv run celllineage validate-report build/audit/report.json
```

Expected:

- `synthetic` exits 0 and prints `fixtures=500 dev=400 holdout=100`
  with manifest `sha256=e9225323...` and
  `demo_sha256=2af27e37...`; it writes `fixtures.jsonl`,
  `manifest.json`, and `demo.csv`. All data is synthetic.
- `audit` exits **1 on purpose**: the demo contains hard errors. It
  prints `sequences=1 detections=41 tracklets=4 errors=3 warnings=1
  undetermined=1` plus `input_file_sha256=2af27e37...` (the raw file
  hash; the report's top-level `input_sha256` hashes the normalized
  input instead) and writes `report.json`, `issues.csv`, and
  `report.html` into the output directory.
- `validate-report` exits 0 and prints
  `valid: ... (celllineage.report/1, issues=5)`.

A clean-input check using the shipped smoke fixture:

```bash
uv run celllineage audit tests/fixtures/smoke.csv --output build/smoke
```

Expected: exit 0, `detections=7 tracklets=3 errors=0 warnings=0
undetermined=3` (the short tracklets abstain on motion/swap checks;
`UNDETERMINED` alone does not fail the audit).

Exit codes: `audit` 0 = no `ERROR`, 1 = at least one `ERROR`, 2 =
input/usage error. For a TrackMate spots-in-tracks export use
`--map trackmate`; for other column names pass a JSON mapping file to
`--map` (see `docs/INPUT_SCHEMA.md`).

## Local UI reproduction

```bash
uv run streamlit run src/celllineage/ui/app.py \
    --server.address 127.0.0.1 --server.headless true
```

Open the printed local address in a browser. The server binds to
`127.0.0.1` only and usage stats are disabled in
`.streamlit/config.toml`. Load the built-in synthetic demo (one hard
error, one swap candidate, one `UNDETERMINED` case, one clean
division), run the audit, click a node or an abnormal edge in the
lineage graph to locate the corresponding issue, inspect tracks and
issue evidence, and export JSON/CSV/HTML.

Honest status: the click-to-locate behaviour is covered by function
tests and Streamlit AppTest session-state injection in the test suite;
it was not verified with a real browser click during this release's
evidence run. See `RELEASE_NOTES.md` known limitations.
