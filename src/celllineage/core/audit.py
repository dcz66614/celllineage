"""Audit orchestration: merge rule outputs into one report (P061-T006).

Spec anchors: PROJECT_BOOK.md section 9.5 (minimal evidence witness),
section 10.2 (``run_audit`` interface), section 10.3 (report schema;
same input/config/ruleset -> same canonical issue order and result hash),
FR-10, and acceptance anchors A7/A10 in ``handoff/SPEC_FREEZE.md``.

Entry point::

    run_audit(normalized, ruleset="default-v1", config=None,
              motion_config=None) -> AuditReport

Orchestration: ``normalized.issues`` (the ``VALIDATION.*`` findings from
normalization) + structural rules + motion rules, merged as follows.

- **Deterministic ordering.** Issues are sorted by
  :func:`celllineage.core.report.issue_sort_key`:
  ``(sequence_id, rule_id, track_ids, frame_range, severity, issue_id)``
  with numeric track ids ordered numerically.
- **De-duplication by ``issue_id``.** Exact duplicates (identical
  canonical form) collapse silently. When two *different* issues share an
  ``issue_id`` -- a rule-id collision, not two findings -- exactly one is
  kept, chosen deterministically: most severe first
  (ERROR > WARN > UNDETERMINED > UNASSESSED > INFO), then the
  lexicographically smallest canonical JSON. Evidence is never merged
  across conflicting witnesses (that could pair one finding's observed
  value with another's threshold); instead the kept issue gains a
  limitation naming how many conflicting issues were discarded and their
  rule/severity pairs. Distinct findings that merely describe the same
  rows under different rule ids (for example a duplicate node key seen by
  both validation and the structural rules) have different ``issue_id``
  values and are all kept, per the rule modules' conventions.
- **Summary counts.** ``sequences`` counts distinct sequence ids among
  detections/tracklets (falling back to issue sequence ids when every row
  was invalid); ``detections``/``tracklets`` are the normalized counts;
  ``lineage_components`` sums weakly connected components over each
  sequence's parent-child graph. Severity counts: ``error_count`` =
  ERROR, ``warning_count`` = WARN, and ``undetermined_count`` =
  UNDETERMINED + UNASSESSED (both are abstentions, not findings; INFO
  counts toward none of the three). The full per-severity recount is also
  recorded in ``run_metadata["severity_counts"]``.
- **Graph references.** ``graph.nodes`` is one normalized reference per
  tracklet (sequence, track, frame span, single declared parent or
  ``None``); ``graph.edges`` is every distinct declared parent-child edge,
  including multiple-parent and absent-parent edges -- edges are never
  silently dropped. The raw input table is not copied into the report.
- **Hashes.** ``input_sha256`` is the SHA-256 of the canonical JSON of
  the normalized detections (canonically sorted), the validation issues,
  and the coordinate unit / frame interval -- validation issues are
  included because invalid rows are excluded from detections, so two
  inputs differing only in an invalid row must not share an input hash.
  Tracklets are derived from detections and are not hashed separately.
  ``config_sha256`` hashes the canonical JSON of
  ``{ruleset, audit_config, motion_config}`` with defaults resolved, so
  ``config=None`` and an explicit default config hash identically;
  changing any threshold changes the hash.
- **Run metadata.** Ruleset, package version, Python version, severity
  recount, the undetermined-count basis, and the stable
  ``report_hash``. ``generated_at`` (UTC) is a separate field and, like
  all of ``run_metadata``, is excluded from the stable result hash (A7).

Only ``ruleset="default-v1"`` exists; an unknown ruleset raises
``ValueError`` rather than silently running the default rules under a
wrong label. When ``config`` is omitted, the effective config inherits
``coordinate_unit`` and ``frame_interval`` from the normalized input; an
explicitly passed config is used exactly as given.
"""

from __future__ import annotations

import platform
from collections import Counter
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Any

from celllineage import __version__
from celllineage.core.graph import (
    build_graphs,
    lineage_component_count,
    track_sort_key,
)
from celllineage.core.report import (
    canonical_json,
    issue_sort_key,
    report_hash,
    sha256_canonical,
)
from celllineage.core.rules_motion import MotionConfig, run_motion_rules
from celllineage.core.rules_structural import run_structural_rules
from celllineage.core.types import (
    AuditConfig,
    AuditReport,
    GraphNodeRef,
    Issue,
    NormalizedSequenceSet,
    ReportGraph,
    ReportSummary,
    Severity,
)

__all__ = ["DEFAULT_RULESET", "SUPPORTED_RULESETS", "run_audit"]

DEFAULT_RULESET = "default-v1"
SUPPORTED_RULESETS: tuple[str, ...] = (DEFAULT_RULESET,)

_SEVERITY_RANK = {
    Severity.ERROR: 0,
    Severity.WARN: 1,
    Severity.UNDETERMINED: 2,
    Severity.UNASSESSED: 3,
    Severity.INFO: 4,
}

_UNDETERMINED_BASIS = (
    "undetermined_count counts UNDETERMINED + UNASSESSED issues "
    "(both are abstentions); INFO issues count toward none of "
    "error_count/warning_count/undetermined_count"
)


def _deduplicate(issues: list[Issue]) -> tuple[list[Issue], int]:
    """Collapse duplicate ``issue_id`` values deterministically.

    Returns ``(kept_issues, conflicting_discarded_count)``; see the module
    docstring for the keep rule. Exact duplicates are not counted as
    conflicts.
    """
    by_id: dict[str, list[Issue]] = {}
    for issue in issues:
        by_id.setdefault(issue.issue_id, []).append(issue)

    kept: list[Issue] = []
    conflicts = 0
    for issue_id in sorted(by_id):
        group = by_id[issue_id]
        distinct: dict[str, Issue] = {}
        for issue in group:
            distinct.setdefault(canonical_json(issue), issue)
        candidates = sorted(
            distinct.values(),
            key=lambda issue: (_SEVERITY_RANK[issue.severity], canonical_json(issue)),
        )
        winner = candidates[0]
        discarded = candidates[1:]
        if discarded:
            conflicts += len(discarded)
            discarded_desc = ", ".join(
                sorted(f"{issue.rule_id}/{issue.severity.value}" for issue in discarded)
            )
            note = (
                f"Duplicate issue_id {issue_id!r}: {len(discarded)} conflicting "
                f"issue(s) ({discarded_desc}) shared this id; the most severe "
                f"({winner.rule_id}/{winner.severity.value}) was kept "
                "deterministically and evidence was not merged across "
                "conflicting witnesses."
            )
            if note not in winner.limitations:
                winner = winner.model_copy(update={"limitations": (*winner.limitations, note)})
        kept.append(winner)
    kept.sort(key=issue_sort_key)
    return kept, conflicts


def _input_sha256(normalized: NormalizedSequenceSet) -> str:
    detections = sorted(
        (detection.model_dump() for detection in normalized.detections),
        key=canonical_json,
    )
    validation_issues = sorted(
        (issue.model_dump(by_alias=True) for issue in normalized.issues),
        key=canonical_json,
    )
    return sha256_canonical(
        {
            "coordinate_unit": normalized.coordinate_unit,
            "frame_interval": normalized.frame_interval,
            "detections": detections,
            "validation_issues": validation_issues,
        }
    )


def _config_sha256(ruleset: str, config: AuditConfig, motion_config: MotionConfig) -> str:
    return sha256_canonical(
        {
            "ruleset": ruleset,
            "audit_config": config.model_dump(),
            "motion_config": asdict(motion_config),
        }
    )


def run_audit(
    normalized: NormalizedSequenceSet,
    ruleset: str = DEFAULT_RULESET,
    config: AuditConfig | None = None,
    motion_config: MotionConfig | None = None,
) -> AuditReport:
    """Run the full audit and return a ``celllineage.report/1`` report.

    See the module docstring for ordering, de-duplication, counting and
    hashing semantics. Raises ``ValueError`` for an unknown ``ruleset``
    or invalid rule configuration (propagated from the rule modules).
    """
    if ruleset not in SUPPORTED_RULESETS:
        raise ValueError(
            f"unknown ruleset {ruleset!r}; supported rulesets: {list(SUPPORTED_RULESETS)}"
        )
    effective_config = (
        config
        if config is not None
        else AuditConfig(
            coordinate_unit=normalized.coordinate_unit,
            frame_interval=normalized.frame_interval,
        )
    )
    effective_motion = motion_config if motion_config is not None else MotionConfig()

    merged: list[Issue] = [
        *normalized.issues,
        *run_structural_rules(normalized, effective_config),
        *run_motion_rules(normalized, effective_config, effective_motion),
    ]
    issues, conflicts = _deduplicate(merged)

    graphs = build_graphs(normalized)
    nodes = tuple(
        sorted(
            (
                GraphNodeRef(
                    sequence_id=tracklet.sequence_id,
                    track_id=tracklet.track_id,
                    start_frame=tracklet.start_frame,
                    end_frame=tracklet.end_frame,
                    parent_track_id=tracklet.parent_track_id,
                )
                for tracklet in normalized.tracklets
            ),
            key=lambda node: (node.sequence_id, track_sort_key(node.track_id)),
        )
    )
    edges = tuple(
        sorted(
            (edge for graph in graphs for edge in graph.edges),
            key=lambda edge: (
                edge.sequence_id,
                track_sort_key(edge.parent_track_id),
                track_sort_key(edge.child_track_id),
            ),
        )
    )

    sequence_ids = {d.sequence_id for d in normalized.detections} | {
        t.sequence_id for t in normalized.tracklets
    }
    if not sequence_ids:
        sequence_ids = {issue.sequence_id for issue in issues}
    severity_counts = Counter(issue.severity for issue in issues)
    summary = ReportSummary(
        sequences=len(sequence_ids),
        detections=len(normalized.detections),
        tracklets=len(normalized.tracklets),
        lineage_components=sum(lineage_component_count(graph) for graph in graphs),
        error_count=severity_counts[Severity.ERROR],
        warning_count=severity_counts[Severity.WARN],
        undetermined_count=(
            severity_counts[Severity.UNDETERMINED] + severity_counts[Severity.UNASSESSED]
        ),
    )

    run_metadata: dict[str, Any] = {
        "ruleset": ruleset,
        "package_version": __version__,
        "python_version": platform.python_version(),
        "generated_at": datetime.now(UTC).isoformat(),
        "severity_counts": {severity.value: severity_counts[severity] for severity in Severity},
        "undetermined_count_basis": _UNDETERMINED_BASIS,
        "conflicting_duplicate_issue_ids_discarded": conflicts,
    }
    report = AuditReport(
        project_version=__version__,
        input_sha256=_input_sha256(normalized),
        config_sha256=_config_sha256(ruleset, effective_config, effective_motion),
        summary=summary,
        issues=tuple(issues),
        graph=ReportGraph(nodes=nodes, edges=edges),
        run_metadata=run_metadata,
    )
    # The stable hash excludes run_metadata, so recording it there is not
    # self-referential; it lets a reader verify a re-read report.json.
    return report.model_copy(
        update={"run_metadata": {**run_metadata, "report_hash": report_hash(report)}}
    )
