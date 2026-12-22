# CellLineage 0.1.0 — release notes

First release, 2026-12-22. MIT-licensed. Python 3.12, local and
offline; no GPU, account, API key, or paid service.

CellLineage is a post-hoc quality gate for cell-tracking output: it
audits an exported trajectory CSV before that table enters migration,
cell-cycle, division-lineage, or phenotype analysis. It is not a
tracker, not a lineage editor, and not a general lineage-analysis
library. It never modifies your input file and never rewrites tracks.

## What is in 0.1.0

- **Input:** one UTF-8 CSV per audit (comma- or tab-delimited, at most
  50 MiB), canonical column names or a JSON column mapping, plus a
  built-in TrackMate spots-in-tracks preset (`--map trackmate`). IDs
  are kept verbatim as strings. Row-level data problems become
  `VALIDATION.*` issues citing the source row instead of aborting.
- **Hard structural rules (`ERROR`):** duplicate detections/track-frames,
  inconsistent or multiple parents (fusion reported as
  `UNSUPPORTED_FUSION`, never silently dropped), missing parents,
  parent/child time-order violations, lineage cycles, and explicit
  `division_complete` child-count errors. `division_partial` allows
  one or two children; undeclared divisions are not hard errors.
- **Time rules:** frame gaps (`TIME.GAP_EXCEEDED`, `WARN` by default,
  `ERROR` with `--strict-continuity`) and within-tracklet timestamp
  reversal (`TIME.TIMESTAMP_REVERSAL`, `ERROR` on a decrease, `WARN`
  on a repeat; rows without timestamps are skipped, never imputed).
- **Motion rules (`WARN`/`UNASSESSED`):** robust median/MAD
  speed/acceleration outliers relative to the tracklet itself, with
  materiality gates. There is no default absolute speed threshold; an
  absolute limit exists only if you configure one with units, and
  exceeding it is `WARN`, never `ERROR`. Too-short tracklets report
  `UNASSESSED` rather than passing silently.
- **Pairwise ID-swap candidates (`WARN`/`UNDETERMINED`):**
  same-vs-swapped constant-velocity residual comparison for adjacent
  tracklet pairs. A candidate is a prompt for human review, never
  proof of an identity exchange. Where coordinates cannot decide —
  close encounters, ambiguous improvement, insufficient-history
  approaches, division/fusion context — the result is `UNDETERMINED`,
  an abstention that is neither a pass nor a detection.
- **Evidence and reports:** every issue carries a minimal witness
  (rule, track IDs, frame range, source rows, observed values, and
  the threshold or comparison used). Outputs are a deterministic
  `celllineage.report/1` JSON report (same input/config, same issue
  ordering and canonical report hash), an issues CSV, and a standalone
  HTML report with embedded CSS and no external references.
- **CLI:** `audit`, `synthetic`, and `validate-report` (plus
  `version`), with CI-friendly exit codes (audit: 0 no `ERROR`,
  1 at least one `ERROR`, 2 input/usage error).
- **Local UI:** Streamlit app for import, column mapping, audit
  configuration, summary overview, lineage graph with abnormal edges
  (clicking a node or edge locates the corresponding issue), track
  inspector with same-vs-swapped costs, issue evidence, and
  JSON/CSV/HTML export. Binds to `127.0.0.1` only; usage stats
  disabled; no telemetry, uploads, or external resources.
- **Synthetic benchmark:** 500 fixed-seed fixtures (seed 20261129,
  dev 400 / holdout 100) with injected duplicate, parent/division,
  time-gap (including timestamp-reversal), and observable-swap faults,
  plus clean negatives and unobservable swaps, scored against an
  independent oracle.
- **Release bundle:** deterministic source zip with manifest and
  SHA-256 sums, plus a fail-closed verifier whose `--self-test`
  proves a pristine copy passes while a one-byte tamper, a truncated
  zip, and a `../` traversal entry are all caught.

Reproduction commands and expected outputs: `docs/HOW_TO_REPRODUCE.md`.
Rule definitions: `docs/RULE_CATALOG.md`. Input contract:
`docs/INPUT_SCHEMA.md`.

## Measured results — synthetic boundary first

> **Boundary:** every number below covers only this project's own
> synthetic fault model — generated fixtures with injected faults of
> known kinds. They are **not** accuracy on real microscopy data, they
> do not show that all real ID switches are identifiable, and the
> unobservable-swap family is precisely the part that must abstain.
> No real-data accuracy or commercial value is claimed.

Holdout results (100 fixtures; thresholds calibrated on the dev split
only; full record in `evidence/week1-metrics.json`):

| Metric | Result | Gate |
|---|---|---|
| Observable injected anomalies, macro-F1 (4 classes) | 1.0000 (duplicate 15, parent/division 19, time gap 16, observable swap 17; precision/recall 1.0000 each) | >= 0.95 |
| Clean-fixture false-positive rate | 0.0000 (0/26 holdout, 0/140 overall) | <= 0.05 |
| Hard structural invariants, exact oracle match | 500/500 fixtures | 100% |
| Unobservable-swap abstention (`UNDETERMINED`) | 100% (7/7 holdout, 50/50 overall) | 100% |
| Determinism (same input/config, same report hash) | 24/24 sampled fixtures | 100% |

Performance on the build VM (Linux x86_64, Python 3.12.3, 4 logical
CPUs): 10,000-detection audits, 20 timed runs per scenario, P95
1.089 s (`typical_lineage`, median 0.706 s) and 0.841 s
(`stress_dense`, median 0.711 s) against a 5 s limit. Single-machine
figures under whatever load the VM had; see
`evidence/performance/benchmark-10k.txt` for the archived run.

Verification at release: 315 tests passed, ruff clean, mypy clean
(`src`, and `src scripts`), synthetic gate PASS, release verifier
PASS including the tamper/truncation/traversal self-test. Independent
review found no unresolved P0/P1 (`evidence/review/`).

## Known limitations

- **Synthetic-only validation.** No real microscopy data was used in
  development or validation. Real tracker failure modes outside the
  injected families — merged/split segmentations, systematic drift,
  annotation-convention differences — are not covered by the benchmark
  and may pass silently or be flagged for the wrong reason.
- **Identity limits.** Coordinates and IDs alone cannot distinguish a
  smooth identity exchange from a true crossing. Such cases abstain
  (`UNDETERMINED`) where they present a close encounter, ambiguous
  improvement, insufficient-history approach, or division/fusion
  context. A pair that never meets or approaches and shows no swap
  improvement produces no swap issue at all; that silence is a scope
  decision and does not claim a signature-free exchange did not happen.
  Swap checks are pairwise and adjacent-frame only; three-way
  rotations and swaps across a gap frame are not modelled. Appearance,
  masks, and ground truth are not used.
- **Motion findings are warnings.** A genuine rapid movement, a
  segmentation jump, and an identity error can produce the same
  signature; human review against the images is required. Thresholds
  were calibrated on the dev split of the synthetic model, so their
  transfer to any particular real dataset is unmeasured.
- **Format scope.** CSV only (comma/tab, <= 50 MiB, one sequence table
  per audit). No GEFF/XML/CTC native import, no image segmentation, no
  re-tracking, no automatic repair.
- **UI click path not verified in a real browser.** Node/edge
  click-to-locate is covered by function tests and Streamlit AppTest
  session-state injection; no real-browser click test was run for this
  release's evidence.
- **Windows not tested.** Built and measured on Linux x86_64 only
  (`WINDOWS_NOT_TESTED`). Python is pinned to `>=3.12,<3.13`.
- **`colorama` license UNKNOWN.** The dev-only, win32-only transitive
  dependency `colorama` 0.4.6 (via pytest) is not installed in the
  Linux build environment, so its license could not be read from
  package metadata and is marked UNKNOWN in `THIRD_PARTY_NOTICES.md`;
  it must be verified before any Windows distribution.
- **Declared-but-unused dependencies.** `pandas` and `networkx` are
  declared (frozen stack) but not imported by the current code;
  installing them is presently dead weight, recorded in
  `THIRD_PARTY_NOTICES.md`. The dependency tree also contains
  network-capable transitive libraries of Streamlit that CellLineage
  code never imports; the offline guarantee covers this project's code
  and configuration.
- **Holdout independence** rests on the frozen fixture-ID split and
  dev-only calibration as recorded in the evidence; it cannot be
  re-proven from the repository history alone.

Full list with spec anchors: `docs/LIMITATIONS.md`.
