# Input schema and column mapping

CellLineage reads one trajectory table per audit: a UTF-8 CSV (comma- or
tab-delimited, at most 50 MiB) exported by your tracking tool. The file is
read locally and never modified. This document is the frozen input contract
(PROJECT_BOOK sections 9.1 and 10.1, FR-01/FR-02).

## Canonical fields

| Field | Required | Type | Meaning |
|---|---|---|---|
| `sequence_id` | no* | string | Sequence/movie identifier. *Required in effect for multi-sequence files; single-sequence exports without the column are assigned `default`. |
| `frame` | yes | non-negative integer | Frame index of the detection. |
| `track_id` | yes | string, preserved verbatim | Tracklet identity within the sequence. String IDs never pass through a float: `001`, `1`, `1.0`, `+1`, `1e3` and `9007199254740993` are distinct IDs. Only numeric-typed cells (from a DataFrame-like input) are canonicalized, so `10` and `10.0` both become `10`. A parent declared as `10.0` therefore does not match a track exported as `10`. |
| `x`, `y` | yes | finite number | Coordinates in the declared unit (default `px`). |
| `z` | no | finite number | Third coordinate; presence makes positions 3D. |
| `timestamp` | no | finite number | Acquisition time, if the export carries one. Within a tracklet it must strictly increase with `frame` (`TIME.TIMESTAMP_REVERSAL`: decrease = ERROR, repeat across frames = WARN; missing timestamps are skipped). |
| `parent_track_id` | no | string | Declared parent tracklet. Absent stays absent — a parent is never guessed from proximity. |
| `event` | no | string | Declared event, e.g. `division_complete` / `division_partial` on a parent's last row. |
| `confidence` | no | finite number | Tracker confidence/quality, carried as evidence only. |
| `area` | no | finite number | Detection area, carried as evidence only. |
| `mean_intensity` | no | finite number | Mean intensity, carried as evidence only. |
| `source_node_id` | no | string | The export's own detection ID, preserved verbatim for string cells (no stripping, no numeric reinterpretation); only the missing-value markers below count as absent. |

The canonical node key is `(sequence_id, frame, track_id)`. Every normalized
detection also retains `source_row`, the 1-based line number in the input
file (header = line 1), so each issue can cite its evidence rows.

Example (also `tests/fixtures/smoke.csv`, synthetic):

```csv
sequence_id,frame,track_id,x,y,parent_track_id,event,area,mean_intensity
SYN-001,0,10,10.0,5.0,,,25.0,0.80
SYN-001,1,10,11.0,5.2,,,26.0,0.82
SYN-001,2,10,12.0,5.5,,division_complete,48.0,0.81
SYN-001,3,11,11.1,6.0,10,,24.0,0.78
SYN-001,3,12,13.0,5.8,10,,23.0,0.79
```

## Column mapping

If your export already uses the canonical names, no mapping is needed.
Otherwise map each canonical field to your column name:

```python
from celllineage.io.csv import load_csv

normalized = load_csv(
    "tracks.csv",
    column_map={"frame": "Frame", "track_id": "Track", "x": "X", "y": "Y",
                "parent_track_id": "Parent"},
    coordinate_unit="um",
    frame_interval=30.0,  # seconds per frame, if known
)
```

An explicit mapping is strict: every named column must exist, otherwise a
readable error lists the missing mappings and the available columns. One
source column also may not feed several canonical fields — mapping both
`x` and `y` to column `x` is an error, not a silent duplication of the
values into diagonal coordinates.

### TrackMate preset

`load_csv("spots.csv", preset="trackmate")` maps the TrackMate
spots-in-tracks export: `FRAME`, `TRACK_ID`, `POSITION_X/Y/Z`, `POSITION_T`,
`QUALITY` → confidence, `MEAN_INTENSITY_CH1` → mean_intensity, `ID` →
source_node_id. Optional columns missing from a given export are skipped;
required ones must be present. That export has no parent or event column, so
parent/division rules report nothing for it rather than inventing parents —
merge parent information into the table yourself if you need those checks.

## What happens to bad rows

Header-level problems (empty file, blank or duplicated column names, missing
mapped columns, wrong field count, non-UTF-8 bytes, file over 50 MiB) raise
a readable `CsvInputError`. Row-level data problems never raise; they become
validation issues in the normalized result, each citing its source row:

| Rule ID | Trigger | Row kept? |
|---|---|---|
| `VALIDATION.MISSING_TRACK_ID` | empty/missing `track_id` | no |
| `VALIDATION.ILLEGAL_FRAME` | frame not a non-negative integer | no |
| `VALIDATION.NON_FINITE_COORDINATE` | `x`/`y` empty, non-numeric, NaN or infinite | no |
| `VALIDATION.INVALID_OPTIONAL_VALUE` | optional numeric field non-numeric/non-finite | yes, field treated as absent |
| `VALIDATION.DUPLICATE_NODE_KEY` | same `(sequence_id, frame, track_id)` twice | yes, all rows kept for structural rules |

Empty cells and the strings `nan`, `none`, `null`, `na`, `n/a`
(case-insensitive) count as missing for optional fields. Each validation
issue carries the section 9.5 witness: `evidence.source_rows`,
`evidence.observed`, `evidence.threshold` and non-empty `limitations`.

## Normalization guarantees

- Deterministic ordering: detections by `(sequence_id, track_id, frame,
  source_row)`, tracklets by `(sequence_id, track_id)`.
- A tracklet's `parent_track_id` is set only when exactly one distinct
  parent is declared; all declared parents remain available in
  `parent_track_ids` for the structural rules.
- `end_event` is the event on the tracklet's last-frame detection.
- No parent, event, or coordinate is ever imputed.
