# Competitor boundary

Why CellLineage exists next to tools that already handle cell lineages,
and exactly where it stops. This document is the Day-1 boundary record
required by IMPLEMENTATION_PLAN §10. It is written **only** from the
already-verified material in PROJECT_BOOK §1.2 and §2 (retrieval date
2026-11-29, recorded there); no new web research was done for this file,
and capabilities, licenses, or activity of the projects below may have
changed since. External projects are behaviour/interface precedents
only: no code from any of them is used, copied, or depended on
(PROJECT_BOOK §11).

## The one-sentence position

CellLineage is a **post-hoc tracking-output linter / forensic auditor**:
it treats an exported trajectory table as an artefact to be audited,
applies a configurable, deterministic rule set (hard structural
invariants, assumption-bound motion warnings, pairwise ID-swap
candidates, explicit abstentions), and emits minimal-evidence,
machine-readable reports. It is not a tracker, not a lineage editor, and
not a general lineage-analysis library.

## What already exists, what is not copied, what the increment is

| Project / standard | Already exists (verified in PROJECT_BOOK §1.2/§2) | CellLineage does not copy | CellLineage increment relative to it |
|---|---|---|---|
| **Pycellin** | Graph-based lineage analysis framework; reads/writes lineages from TrackMate XML, GEFF, CTC, and trackpy; provides morphology, motion, time, and topology properties. The closest open-source precedent — computing speeds or drawing a lineage graph is not original. | No general lineage-analysis API, no property enrichment, no multi-format lineage I/O; Pycellin is not a runtime dependency and its code is not used. | A quality *gate* over the table rather than analysis of the lineage: deterministic pass/warn/abstain rules with per-issue evidence witnesses, a synthetic fault-injection benchmark, and a stable report schema for pipelines/CI. |
| **TrackMate / TrackScheme** | Tracking itself, lineage (TrackScheme) display, split/merge/gap-closing events, and manual track editing. Existing tools already cover lineage visualisation and manual correction. | No tracker, no GUI editor, no split/merge/gap-closing repair; no claim that existing tools lack lineage graphs or editing. | Tool-independent audit of the *exported* table (including a TrackMate CSV column-mapping preset), with reproducible issue records instead of in-editor visual inspection; findings are reported, never auto-fixed. |
| **GEFF** | A tracking-graph interchange standard defining tracklet and lineage-ID attributes and their semantics. | No new file standard, no claim to be more general than GEFF, and no native GEFF import in the MVP (a GEFF adapter is a possible future addition). Tracklet/lineage terminology is aligned with, not redefined. | Auditing semantics on top of whatever table the user exports (generic CSV mapping), rather than interchange semantics. |
| **traccuracy / CTC** | Ground-truth-based tracking evaluation (TRA, LNK, division/link measures) when a reference annotation exists. | No ground-truth requirement and no TRA/LNK-style benchmark score; CellLineage does not present itself as a tracking-accuracy tool. Graph/division evaluation *concepts* informed the synthetic tests only. | Reference-free checking: structural invariants and motion/identity *candidates* with abstention where identity is unobservable from coordinates, usable on tables that have no ground truth. |
| **Cellpose** | Cell segmentation with flow/dynamics. A verified issue report (2026-08-04) describes neighbouring cells perturbing flow generation — a problem clue for the segmentation/tracking chain, not direct evidence of ID switches in all versions. | No segmentation, training, flow generation, or mask repair. | Downstream of segmentation/tracking entirely: audits the resulting trajectory table. |
| **SAM2-based cell tracking** | Mask propagation, linking, and mitosis detection built on SAM2. | No SAM2 execution, mask propagation, or tracking inference. | Same downstream position: the exported table is the input, whatever produced it. |
| **NIST Lineage Mapper** | Overlap-based tracking handling collisions, division, and fusion while building lineages — evidence that existing trackers already handle complex cell behaviour. | No new overlap-based (or any) tracking algorithm; fusion is explicitly unsupported in the MVP and reported, not modelled. | Auditing only; complex behaviour in the input is checked against declared semantics, not re-derived. |

## The defining difference

Each comparator either *produces* tracks (TrackMate, SAM2-based tracking,
Lineage Mapper, Cellpose upstream), *analyses* lineages (Pycellin),
*standardises* their interchange (GEFF), or *scores* them against ground
truth (traccuracy/CTC). CellLineage's increment is the missing
quality-gate step between production and analysis:

1. **Deterministic rules with abstention.** Hard invariants are
   `ERROR`; motion findings are `WARN` under stated assumptions;
   unobservable identity is `UNDETERMINED` and unevaluable motion is
   `UNASSESSED`. Abstention is a first-class outcome, not a silent pass
   and not a guessed detection.
2. **Minimal evidence witnesses.** Every issue binds rule, track IDs,
   frame range, source rows, observed values, and the threshold or
   comparison used, so a finding can be re-checked without re-running
   the tracker or trusting a colour on a plot.
3. **Reproducible machine-readable reports.** `celllineage.report/1`
   JSON (plus issues CSV and standalone HTML) with input/config hashes
   and stable ordering, designed to sit in a local pipeline or CI job.
4. **Synthetic fault-injection benchmark.** 500 fixed-seed fixtures with
   known injected faults and clean negatives, scored on a held-out split,
   with the synthetic-only boundary stated next to every number
   (PROJECT_BOOK §12.3). This validates the rule set against its own
   fault model; it is not a real-data accuracy claim and not a
   traccuracy-style score.

## Boundary enforcement

- If a feature would turn CellLineage into a general lineage-analysis
  library (Pycellin territory), a tracker/editor (TrackMate territory),
  an interchange standard (GEFF territory), or a ground-truth benchmark
  (traccuracy territory), it is out of scope by the frozen specification
  (PROJECT_BOOK §0.1, §3.2), however useful it might be.
- Marketing/README language must not claim existing tools lack lineage
  graphs, editing, or evaluation, and must not present speed computation
  or lineage drawing as original features.
- Before any public release, the comparator capabilities and licenses
  summarised here should be re-verified against current upstream
  documentation, since this file intentionally relies on the
  2026-11-29 verification recorded in the project book.
