"""Frozen data contract for CellLineage (PROJECT_BOOK sections 9.1, 10.3).

These types are the shared interface between normalization (T002), the
structural rules (T004), the motion rules (T005) and reporting (T006).
Changing a field here is a contract change, not a local refactor.

Design notes:

- IDs are normalized to strings. Trackers disagree on whether track IDs are
  ints or labels; the audit only needs stable identity, and the report schema
  shows ``track_ids`` as strings.
- A missing parent stays missing (``None``). Normalization never guesses a
  parent from spatial proximity (PROJECT_BOOK section 9.1).
- ``source_row`` is the 1-based line number in the input file (header = 1),
  retained on every detection so issues can cite minimal evidence rows.
- Invalid input rows do not raise out of normalization; they become
  ``VALIDATION.*`` issues and are excluded from detections. Duplicate node
  keys are kept as detections *and* reported, so the structural rules can
  still see them.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

REPORT_SCHEMA = "celllineage.report/1"
DEFAULT_SEQUENCE_ID = "default"


class Severity(StrEnum):
    """Issue severity. UNDETERMINED/UNASSESSED are abstentions, not findings."""

    ERROR = "ERROR"
    WARN = "WARN"
    UNDETERMINED = "UNDETERMINED"
    UNASSESSED = "UNASSESSED"
    INFO = "INFO"


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ColumnMap(_Frozen):
    """Mapping from canonical field names to source column names.

    ``frame``, ``track_id``, ``x`` and ``y`` are required. ``sequence_id`` is
    optional: single-sequence exports (including the TrackMate preset) have
    no such column, and those rows are assigned ``DEFAULT_SEQUENCE_ID``.
    Every other field is optional and stays ``None`` when unmapped.
    """

    sequence_id: str | None = None
    frame: str
    track_id: str
    x: str
    y: str
    z: str | None = None
    timestamp: str | None = None
    parent_track_id: str | None = None
    event: str | None = None
    confidence: str | None = None
    area: str | None = None
    mean_intensity: str | None = None
    source_node_id: str | None = None

    def mapped_columns(self) -> dict[str, str]:
        """Return canonical field -> source column for every mapped field."""
        return {
            name: value
            for name, value in self.model_dump().items()
            if isinstance(value, str) and value
        }

    def required_columns(self) -> dict[str, str]:
        """Return canonical field -> source column for the required fields."""
        return {
            "frame": self.frame,
            "track_id": self.track_id,
            "x": self.x,
            "y": self.y,
        }


class Detection(_Frozen):
    """One normalized detection row (PROJECT_BOOK section 9.1)."""

    sequence_id: str
    frame: int
    track_id: str
    x: float
    y: float
    z: float | None = None
    timestamp: float | None = None
    source_row: int
    parent_track_id: str | None = None
    event: str | None = None
    confidence: float | None = None
    area: float | None = None
    mean_intensity: float | None = None
    source_node_id: str | None = None

    @property
    def node_key(self) -> tuple[str, int, str]:
        """Canonical node key ``(sequence_id, frame, track_id)``."""
        return (self.sequence_id, self.frame, self.track_id)

    @property
    def position(self) -> tuple[float, ...]:
        """Coordinates as a tuple; 3D only when ``z`` is present."""
        if self.z is None:
            return (self.x, self.y)
        return (self.x, self.y, self.z)


class Tracklet(_Frozen):
    """All detections of one track within one sequence, frame-sorted.

    ``parent_track_id`` is the single declared parent, or ``None`` when no
    parent is declared or when declarations disagree. All distinct declared
    parents are preserved in ``parent_track_ids`` so the structural rules can
    report inconsistency / multiple parents instead of normalization silently
    picking one. ``end_event`` is the event declared on the last-frame
    detection (for example ``division_complete``); ``events`` keeps every
    distinct declared event.
    """

    sequence_id: str
    track_id: str
    start_frame: int
    end_frame: int
    detections: tuple[Detection, ...]
    parent_track_id: str | None = None
    parent_track_ids: tuple[str, ...] = ()
    end_event: str | None = None
    events: tuple[str, ...] = ()


class ParentChildEdge(_Frozen):
    """One directed parent -> child lineage edge."""

    sequence_id: str
    parent_track_id: str
    child_track_id: str


class LineageGraph(_Frozen):
    """Tracklet nodes and parent-child edges for one sequence."""

    sequence_id: str
    nodes: tuple[Tracklet, ...] = ()
    edges: tuple[ParentChildEdge, ...] = ()


class Issue(_Frozen):
    """One audit finding with its minimal evidence witness (section 9.5)."""

    issue_id: str
    rule_id: str
    severity: Severity
    sequence_id: str
    track_ids: tuple[str, ...] = ()
    frame_range: tuple[int, int] | None = None
    evidence: dict[str, Any] = Field(default_factory=dict)
    explanation: str = ""
    limitations: tuple[str, ...] = ()


class NormalizedSequenceSet(_Frozen):
    """Output of ``normalize_table``: detections, tracklets, validation issues."""

    detections: tuple[Detection, ...] = ()
    tracklets: tuple[Tracklet, ...] = ()
    issues: tuple[Issue, ...] = ()
    coordinate_unit: str = "px"
    frame_interval: float | None = None

    @property
    def sequence_ids(self) -> tuple[str, ...]:
        """Sorted distinct sequence IDs present in the detections."""
        return tuple(sorted({d.sequence_id for d in self.detections}))

    def tracklets_for(self, sequence_id: str) -> tuple[Tracklet, ...]:
        """Tracklets belonging to one sequence, in stored (sorted) order."""
        return tuple(t for t in self.tracklets if t.sequence_id == sequence_id)


class AuditConfig(_Frozen):
    """User-configured audit policy. Defaults never hard-judge biology.

    - ``max_gap_frames``: largest allowed run of missing frames between two
      observations of one tracklet before ``TIME.GAP_EXCEEDED`` fires
      (frame difference > ``max_gap_frames + 1``). WARN unless
      ``strict_continuity`` is set.
    - ``allow_external_parents``: downgrade ``STRUCT.PARENT_NOT_FOUND`` when
      parents may legitimately live outside the exported table.
    - ``absolute_speed_limit``: optional user limit in
      ``coordinate_unit`` per ``time_unit``; ``None`` means no absolute
      speed judgement, only robust relative outliers.
    """

    max_gap_frames: int = 2
    strict_continuity: bool = False
    allow_external_parents: bool = False
    coordinate_unit: str = "px"
    time_unit: str = "frame"
    frame_interval: float | None = None
    absolute_speed_limit: float | None = None
    robust_z_threshold: float = 5.0
    swap_improvement_ratio: float = 0.5
    swap_min_margin: float = 0.0
    enable_swap_candidates: bool = True


class ReportSummary(_Frozen):
    """Counts in the ``celllineage.report/1`` summary block."""

    sequences: int = 0
    detections: int = 0
    tracklets: int = 0
    lineage_components: int = 0
    error_count: int = 0
    warning_count: int = 0
    undetermined_count: int = 0


class GraphNodeRef(_Frozen):
    """Normalized reference to one tracklet node (no raw table embedded)."""

    sequence_id: str
    track_id: str
    start_frame: int
    end_frame: int
    parent_track_id: str | None = None


class ReportGraph(_Frozen):
    """Node/edge references in the report graph block."""

    nodes: tuple[GraphNodeRef, ...] = ()
    edges: tuple[ParentChildEdge, ...] = ()


class AuditReport(_Frozen):
    """Top-level ``celllineage.report/1`` document (PROJECT_BOOK section 10.3).

    Serialize with ``model_dump(by_alias=True)`` so the schema field is named
    ``schema``. ``run_metadata`` may carry generation time; it is excluded
    from the stable result hash by the reporting layer (T006).
    """

    model_config = ConfigDict(frozen=True, extra="forbid", populate_by_name=True)

    schema_: str = Field(default=REPORT_SCHEMA, alias="schema")
    project_version: str = ""
    input_sha256: str = ""
    config_sha256: str = ""
    summary: ReportSummary = Field(default_factory=ReportSummary)
    issues: tuple[Issue, ...] = ()
    graph: ReportGraph = Field(default_factory=ReportGraph)
    run_metadata: dict[str, Any] = Field(default_factory=dict)
