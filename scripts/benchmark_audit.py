"""10,000-detection performance runner for CellLineage (P061-T012, anchor A6).

Spec anchor: PROJECT_BOOK.md section 12.2 -- a full audit of 10,000
detections must finish with P95 <= 5 s on the target VM, with the machine
recorded. This runner measures exactly that and reports PASS/FAIL as
measured; it does not tune thresholds or inputs to pass.

Two synthetic scenarios, both exactly 10,000 detections in one sequence,
constant-velocity motion plus Gaussian noise (sigma 0.3 px), positions in a
1000x1000 px field, fixed seed:

- ``typical_lineage``: a three-generation lineage. 40 founder tracklets
  (frames 0-49, ``division_complete``) -> 80 children (frames 50-99, the
  first 40 ``division_complete``) -> 80 grandchildren (frames 100-149).
  200 tracklets, at most 80 simultaneous, parent links declared.
- ``stress_dense``: 250 tracklets all present for frames 0-39 (250
  simultaneous, no parents). This stresses the pairwise ID-swap check,
  whose cost grows as O(T^2 * F) in simultaneous tracklets T and shared
  frames F (see docs/LIMITATIONS.md, "Performance boundaries").

Each timed run is the full pipeline: ``normalize_table`` + ``run_audit``
(default config, swap candidates enabled) + ``export_report`` JSON into a
temporary directory. Row construction is outside the timing. One warm-up
run per scenario is discarded; then ``--runs`` (default 20) timed runs.
P95 is the nearest-rank percentile. A cProfile summary of one extra full
run per scenario is included so a FAIL comes with its hotspot.

Outputs: ``evidence/performance/benchmark-10k.json`` and ``.txt``.
Exit code 0 only if both scenarios meet P95 <= 5 s, else 1.

Usage (repository root): ``uv run python scripts/benchmark_audit.py``

Long runs may be split across invocations with
``--max-runs-per-invocation N``: progress is checkpointed to
``benchmark-checkpoint.json`` in the output directory after every timed
run and resumed on the next invocation (a fresh warm-up is discarded each
invocation); the checkpoint is removed once both scenarios complete and
the final evidence files are written.
"""

from __future__ import annotations

import argparse
import cProfile
import io
import json
import math
import os
import platform
import pstats
import random
import statistics
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from importlib import metadata
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from celllineage.core.audit import run_audit  # noqa: E402
from celllineage.core.normalize import normalize_table  # noqa: E402
from celllineage.core.report import export_report  # noqa: E402
from celllineage.io.csv import IDENTITY_COLUMN_MAP  # noqa: E402

SEED = 20261222
P95_LIMIT_SECONDS = 5.0
NOISE_SIGMA_PX = 0.3
FIELD_PX = 1000.0


def _row(
    frame: int,
    track_id: int,
    x: float,
    y: float,
    parent: int | None = None,
    event: str | None = None,
) -> dict[str, Any]:
    return {
        "sequence_id": "BENCH-10K",
        "frame": frame,
        "track_id": str(track_id),
        "x": x,
        "y": y,
        "parent_track_id": str(parent) if parent is not None else None,
        "event": event,
    }


def _emit_track(
    rows: list[dict[str, Any]],
    rng: random.Random,
    track_id: int,
    start_frame: int,
    n_frames: int,
    start: tuple[float, float],
    velocity: tuple[float, float],
    parent: int | None,
    end_event: str | None,
) -> tuple[float, float]:
    """Append one constant-velocity tracklet; return its clean end position."""
    x0, y0 = start
    vx, vy = velocity
    for offset in range(n_frames):
        event = end_event if offset == n_frames - 1 else None
        rows.append(
            _row(
                start_frame + offset,
                track_id,
                x0 + vx * offset + rng.gauss(0.0, NOISE_SIGMA_PX),
                y0 + vy * offset + rng.gauss(0.0, NOISE_SIGMA_PX),
                parent=parent,
                event=event,
            )
        )
    return (x0 + vx * (n_frames - 1), y0 + vy * (n_frames - 1))


def build_typical_lineage() -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """40 founders -> 80 children -> 80 grandchildren; 10,000 detections."""
    rng = random.Random(SEED)
    rows: list[dict[str, Any]] = []
    next_id = 1
    # Generation 0: 40 founders, frames 0-49, all divide.
    parents: list[tuple[int, tuple[float, float]]] = []
    for _ in range(40):
        start = (rng.uniform(0, FIELD_PX), rng.uniform(0, FIELD_PX))
        velocity = (rng.uniform(-1.5, 1.5), rng.uniform(-1.5, 1.5))
        end = _emit_track(
            rows, rng, next_id, 0, 50, start, velocity, None, "division_complete"
        )
        parents.append((next_id, end))
        next_id += 1
    # Generation 1: 80 children, frames 50-99; first 40 divide again.
    children: list[tuple[int, tuple[float, float]]] = []
    dividing = 0
    for parent_id, parent_end in parents:
        for _ in range(2):
            start = (
                parent_end[0] + rng.uniform(-3, 3),
                parent_end[1] + rng.uniform(-3, 3),
            )
            velocity = (rng.uniform(-1.5, 1.5), rng.uniform(-1.5, 1.5))
            event = "division_complete" if dividing < 40 else None
            end = _emit_track(
                rows, rng, next_id, 50, 50, start, velocity, parent_id, event
            )
            if dividing < 40:
                children.append((next_id, end))
            dividing += 1
            next_id += 1
    # Generation 2: 80 grandchildren, frames 100-149.
    for parent_id, parent_end in children:
        for _ in range(2):
            start = (
                parent_end[0] + rng.uniform(-3, 3),
                parent_end[1] + rng.uniform(-3, 3),
            )
            velocity = (rng.uniform(-1.5, 1.5), rng.uniform(-1.5, 1.5))
            _emit_track(rows, rng, next_id, 100, 50, start, velocity, parent_id, None)
            next_id += 1
    params = {
        "description": (
            "three-generation lineage: 40 founders frames 0-49 "
            "(division_complete) -> 80 children frames 50-99 (first 40 "
            "division_complete) -> 80 grandchildren frames 100-149; "
            "children start within 3 px of the parent end position"
        ),
        "detections": len(rows),
        "tracklets": next_id - 1,
        "frames": 150,
        "max_simultaneous_tracklets": 80,
        "parents_declared": True,
    }
    return rows, params


def build_stress_dense() -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """250 tracklets simultaneous for 40 frames; 10,000 detections."""
    rng = random.Random(SEED + 1)
    rows: list[dict[str, Any]] = []
    for track_id in range(1, 251):
        start = (rng.uniform(0, FIELD_PX), rng.uniform(0, FIELD_PX))
        velocity = (rng.uniform(-2.0, 2.0), rng.uniform(-2.0, 2.0))
        _emit_track(rows, rng, track_id, 0, 40, start, velocity, None, None)
    params = {
        "description": (
            "dense field: 250 tracklets all present frames 0-39, "
            "no declared parents; stresses the pairwise swap check"
        ),
        "detections": len(rows),
        "tracklets": 250,
        "frames": 40,
        "max_simultaneous_tracklets": 250,
        "parents_declared": False,
    }
    return rows, params


def run_pipeline(rows: list[dict[str, Any]]) -> dict[str, float]:
    """One full audit: normalize + run_audit + export JSON. Phase timings."""
    phases: dict[str, float] = {}
    start = time.perf_counter()
    normalized = normalize_table(rows, IDENTITY_COLUMN_MAP)
    phases["normalize_s"] = time.perf_counter() - start
    start = time.perf_counter()
    report = run_audit(normalized)
    phases["audit_s"] = time.perf_counter() - start
    start = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="celllineage-bench-") as staging:
        export_report(report, staging, formats=("json",))
    phases["export_json_s"] = time.perf_counter() - start
    phases["total_s"] = sum(phases.values())
    phases["issues"] = float(len(report.issues))
    phases["detections"] = float(report.summary.detections)
    phases["tracklets"] = float(report.summary.tracklets)
    return phases


def nearest_rank_percentile(values: list[float], percentile: float) -> float:
    ordered = sorted(values)
    rank = max(1, math.ceil(percentile / 100.0 * len(ordered)))
    return ordered[rank - 1]


def profile_summary(rows: list[dict[str, Any]], top: int = 15) -> str:
    profiler = cProfile.Profile()
    profiler.enable()
    run_pipeline(rows)
    profiler.disable()
    buffer = io.StringIO()
    stats = pstats.Stats(profiler, stream=buffer).sort_stats("cumulative")
    stats.print_stats(top)
    return buffer.getvalue().strip()


def machine_info() -> dict[str, Any]:
    cpu_model = "unknown"
    mem_total_kb: int | None = None
    try:
        for line in Path("/proc/cpuinfo").read_text(encoding="utf-8").splitlines():
            if line.startswith("model name"):
                cpu_model = line.split(":", 1)[1].strip()
                break
    except OSError:
        pass
    try:
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            if line.startswith("MemTotal:"):
                mem_total_kb = int(line.split()[1])
                break
    except (OSError, ValueError, IndexError):
        pass
    versions: dict[str, str] = {}
    for package in ("celllineage", "numpy", "pandas", "networkx", "pydantic",
                    "streamlit", "plotly"):
        try:
            versions[package] = metadata.version(package)
        except metadata.PackageNotFoundError:
            versions[package] = "not installed"
    commit = "unknown"
    try:
        commit = subprocess.run(
            ["git", "-C", str(ROOT), "rev-parse", "HEAD"],
            capture_output=True, text=True, check=True, timeout=30,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return {
        "platform": platform.platform(),
        "machine": platform.machine(),
        "cpu_model": cpu_model,
        "cpu_count_logical": os.cpu_count(),
        "mem_total_kb": mem_total_kb,
        "python": sys.version,
        "package_versions": versions,
        "git_head": commit,
        "loadavg_start": list(os.getloadavg()) if hasattr(os, "getloadavg") else None,
    }


def _scenario_result(
    name: str,
    params: dict[str, Any],
    state: dict[str, Any],
    runs: int,
) -> dict[str, Any]:
    results = state["results"]
    totals = [r["total_s"] for r in results]
    median = statistics.median(totals)
    p95 = nearest_rank_percentile(totals, 95)
    return {
        "name": name,
        "construction": {
            **params,
            "seed": SEED,
            "field_px": FIELD_PX,
            "noise_sigma_px": NOISE_SIGMA_PX,
            "motion": "constant velocity per tracklet + Gaussian noise",
            "sequences": 1,
        },
        "pipeline": "normalize_table + run_audit(default config) + export JSON",
        "warmup_totals_s": state["warmups"],
        "runs": runs,
        "run_totals_s": totals,
        "phase_medians_s": {
            phase: statistics.median([r[phase] for r in results])
            for phase in ("normalize_s", "audit_s", "export_json_s")
        },
        "median_s": median,
        "p95_s": p95,
        "min_s": min(totals),
        "max_s": max(totals),
        "p95_limit_s": P95_LIMIT_SECONDS,
        "verdict": "PASS" if p95 <= P95_LIMIT_SECONDS else "FAIL",
        "report_summary_check": {
            "detections": results[0]["detections"],
            "tracklets": results[0]["tracklets"],
            "issues": results[0]["issues"],
        },
        "cprofile_top_cumulative": state["profile"],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=20,
                        help="timed runs per scenario (default 20)")
    parser.add_argument("--max-runs-per-invocation", type=int, default=None,
                        help="cap new timed runs this invocation; rerun to resume")
    parser.add_argument("--scenario", choices=("typical_lineage", "stress_dense"),
                        default=None, help="run only this scenario")
    parser.add_argument("--output-dir", type=Path,
                        default=ROOT / "evidence" / "performance")
    args = parser.parse_args(argv)
    if args.runs < 1:
        parser.error("--runs must be >= 1")
    if args.max_runs_per_invocation is not None and args.max_runs_per_invocation < 1:
        parser.error("--max-runs-per-invocation must be >= 1")

    args.output_dir.mkdir(parents=True, exist_ok=True)
    checkpoint_path = args.output_dir / "benchmark-checkpoint.json"
    checkpoint: dict[str, Any] = {"runs_target": args.runs, "scenarios": {}}
    if checkpoint_path.is_file():
        loaded = json.loads(checkpoint_path.read_text(encoding="utf-8"))
        if loaded.get("runs_target") == args.runs:
            checkpoint = loaded
            print(f"Resuming checkpoint {checkpoint_path}", flush=True)
        else:
            print("Ignoring checkpoint with different --runs target", flush=True)

    def save_checkpoint() -> None:
        checkpoint_path.write_text(
            json.dumps(checkpoint, indent=2) + "\n", encoding="utf-8"
        )

    builders = (("typical_lineage", build_typical_lineage),
                ("stress_dense", build_stress_dense))
    budget = args.max_runs_per_invocation
    for name, builder in builders:
        if args.scenario is not None and name != args.scenario:
            continue
        state = checkpoint["scenarios"].setdefault(
            name, {"warmups": [], "results": [], "profile": None}
        )
        if len(state["results"]) >= args.runs and state["profile"]:
            print(f"[{name}] already complete in checkpoint", flush=True)
            continue
        rows, params = builder()
        assert len(rows) == 10_000, (name, len(rows))
        state["params"] = params
        print(f"[{name}] warm-up ...", flush=True)
        warmup = run_pipeline(rows)
        state["warmups"].append(warmup["total_s"])
        save_checkpoint()
        print(f"[{name}] warm-up total {warmup['total_s']:.3f}s; "
              f"{len(state['results'])}/{args.runs} timed runs done", flush=True)
        while len(state["results"]) < args.runs:
            if budget is not None and budget <= 0:
                save_checkpoint()
                print(f"[{name}] invocation budget spent; rerun to resume",
                      flush=True)
                return 0
            result = run_pipeline(rows)
            state["results"].append(result)
            if budget is not None:
                budget -= 1
            save_checkpoint()
            index = len(state["results"])
            print(f"[{name}] run {index}/{args.runs}: {result['total_s']:.3f}s "
                  f"(normalize {result['normalize_s']:.3f}, "
                  f"audit {result['audit_s']:.3f}, "
                  f"export {result['export_json_s']:.3f})", flush=True)
        totals = [r["total_s"] for r in state["results"]]
        print(f"[{name}] median {statistics.median(totals):.3f}s "
              f"P95 {nearest_rank_percentile(totals, 95):.3f}s "
              f"limit {P95_LIMIT_SECONDS:.1f}s; profiling ...", flush=True)
        state["profile"] = profile_summary(rows)
        save_checkpoint()

    states = checkpoint["scenarios"]
    if not all(
        name in states
        and len(states[name]["results"]) >= args.runs
        and states[name]["profile"]
        for name, _ in builders
    ):
        print("Benchmark incomplete; rerun to resume from checkpoint", flush=True)
        return 0

    machine = machine_info()
    scenarios = [
        _scenario_result(name, states[name]["params"], states[name], args.runs)
        for name, _ in builders
    ]
    overall = "PASS" if all(s["verdict"] == "PASS" for s in scenarios) else "FAIL"
    document = {
        "benchmark": "celllineage 10k detections full audit (P061-T012, A6)",
        "spec_anchor": "PROJECT_BOOK.md section 12.2: P95 <= 5 s on target VM",
        "generated_at_utc": datetime.now(UTC).isoformat(),
        "machine": machine,
        "loadavg_end": list(os.getloadavg()) if hasattr(os, "getloadavg") else None,
        "scenarios": scenarios,
        "overall_verdict": overall,
    }
    json_path = args.output_dir / "benchmark-10k.json"
    txt_path = args.output_dir / "benchmark-10k.txt"
    json_path.write_text(
        json.dumps(document, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )

    lines = [
        "CellLineage 10,000-detection performance benchmark (P061-T012, A6)",
        "Spec: PROJECT_BOOK.md section 12.2 -- full audit P95 <= 5 s, target VM",
        f"Generated (UTC): {document['generated_at_utc']}",
        f"Machine: {machine['platform']} / {machine['machine']}",
        f"CPU: {machine['cpu_model']} (logical CPUs: {machine['cpu_count_logical']})",
        f"Memory total: {machine['mem_total_kb']} kB",
        f"Python: {machine['python']}",
        f"Packages: {machine['package_versions']}",
        f"Git HEAD: {machine['git_head']}",
        f"Load average start: {machine['loadavg_start']}  "
        f"end: {document['loadavg_end']}",
        "",
    ]
    for scenario in scenarios:
        construction = scenario["construction"]
        lines += [
            f"Scenario: {scenario['name']}",
            f"  Construction: {construction['description']}",
            f"  Detections {construction['detections']}, "
            f"tracklets {construction['tracklets']}, "
            f"frames {construction['frames']}, "
            f"max simultaneous {construction['max_simultaneous_tracklets']}, "
            f"seed {construction['seed']}, field {construction['field_px']} px, "
            f"noise sigma {construction['noise_sigma_px']} px",
            f"  Pipeline: {scenario['pipeline']}",
            "  Warm-ups (discarded, one per invocation): "
            + ", ".join(f"{t:.3f}s" for t in scenario["warmup_totals_s"]),
            f"  Timed runs: {scenario['runs']}",
            "  Run totals (s): "
            + ", ".join(f"{t:.3f}" for t in scenario["run_totals_s"]),
            f"  Phase medians (s): normalize "
            f"{scenario['phase_medians_s']['normalize_s']:.3f}, audit "
            f"{scenario['phase_medians_s']['audit_s']:.3f}, export JSON "
            f"{scenario['phase_medians_s']['export_json_s']:.3f}",
            f"  Median {scenario['median_s']:.3f}s  P95 {scenario['p95_s']:.3f}s  "
            f"min {scenario['min_s']:.3f}s  max {scenario['max_s']:.3f}s",
            f"  Report check: {scenario['report_summary_check']}",
            f"  Verdict vs P95 <= {P95_LIMIT_SECONDS:.1f}s: {scenario['verdict']}",
            "",
            f"  cProfile (one extra full run, top cumulative) [{scenario['name']}]:",
            *[f"  {line}" for line in
              scenario["cprofile_top_cumulative"].splitlines()],
            "",
        ]
    lines.append(f"OVERALL: {overall}")
    txt_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    checkpoint_path.unlink(missing_ok=True)
    print(f"Wrote {json_path} and {txt_path}; OVERALL {overall}")
    return 0 if overall == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
