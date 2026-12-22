"""P061-T007 independent week-1 algorithm gate (500 synthetic fixtures).

Spec anchors: PROJECT_BOOK.md section 12.1/12.2 (500 fixed-seed fixtures,
dev/holdout split, four injected classes), section 12.3 (metrics describe
the synthetic fault model only, not real-data accuracy), plan section 7.2
(per-class F1, fixture-level clean FPR, abstention counted separately) and
handoff/SPEC_FREEZE.md anchors A1-A5/A7.

Independence: this file was written by the T007 reviewer, who did not
implement T001-T006.  It only calls the public pipeline
``normalize_table`` -> ``run_audit`` with the *default* configuration and
scores the result with the T003 oracle (``score_predictions``); it does
not import rule internals except the structural rule-id tuple that
defines the A4 exact-match set.  No threshold here is tuned: the gates
below are copied from the frozen spec, and a failure must be reported as
a blocker, never absorbed by editing this file's thresholds.

Gates asserted (exactly the spec wording, not a narrower proxy):

- A2: holdout macro-F1 over duplicate / parent_division / time_gap /
  observable_swap >= 0.95, with per-class precision/recall/F1 reported
  for dev and holdout separately.
- A3: holdout clean false-positive rate (fixture unit, ERROR or WARN)
  <= 0.05.
- A4: hard invariants exact on all 500 fixtures: the predicted
  STRUCT.*/TIME.* set (rule_id, track_ids, frame_range, severity),
  including TIME.TIMESTAMP_REVERSAL, equals the oracle's independently
  scanned expected set.  The time_gap class covers both gap and
  timestamp-reversal subtypes (section 12.1 time break / reversal).
- A5: unobservable-swap abstention 100%: every such fixture (dev and
  holdout) yields an UNDETERMINED swap candidate overlapping the
  labelled tracks and no confirmed (WARN) swap candidate.
- A7 (sample): re-auditing a stratified sample (>= 20 fixtures, every
  category) reproduces the identical ``report_hash``.

The same module is the fixed holdout evaluator::

    uv run python tests/integration/test_week1_gate.py \
        --output evidence/week1-metrics.json

It prints the dev/holdout table, writes the metrics JSON (per-class
P/R/F1, macro-F1, clean FPR, abstention, seed, manifest SHA-256, commit,
generation time, precise failure lists) and exits 0 only if every gate
passes; on failure it still writes the metrics and exits 1.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import time
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

_HERE = Path(__file__).resolve().parent
_REPO = _HERE.parents[1]
for _path in (str(_REPO / "src"), str(_REPO / "tests" / "property")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import oracle_fixtures  # noqa: E402

from celllineage.core.audit import run_audit  # noqa: E402
from celllineage.core.normalize import normalize_table  # noqa: E402
from celllineage.core.report import report_hash  # noqa: E402
from celllineage.core.rules_structural import STRUCTURAL_RULE_IDS  # noqa: E402
from celllineage.core.types import AuditReport, Issue  # noqa: E402
from celllineage.io.csv import IDENTITY_COLUMN_MAP  # noqa: E402
from celllineage.synthetic.generator import (  # noqa: E402
    DEFAULT_FIXTURE_COUNT,
    DEFAULT_SEED,
    GENERATOR_VERSION,
    Fixture,
    build_manifest,
    generate_fixtures,
    payload_sha256,
)

# Frozen thresholds (PROJECT_BOOK 12.2 / SPEC_FREEZE A2-A5).  Do not tune.
MACRO_F1_MIN = 0.95
CLEAN_FPR_MAX = 0.05
HARD_INVARIANT_RATE_MIN = 1.0
ABSTENTION_RATE_MIN = 1.0

INJECTED = oracle_fixtures.INJECTED_CATEGORIES
CATEGORIES = (*INJECTED, "clean", "unobservable_swap")
FLAGGED_SEVERITIES = ("ERROR", "WARN")

# The one flagged issue the oracle counts as "extra" by design: normalize
# and the structural rules both witness the same duplicate node key under
# different rule ids (see oracle_fixtures docstring / audit docstring).
# Any other unexplained flagged issue is a review failure, listed below.
_EXPLAINED_EXTRA_RULE = "VALIDATION.DUPLICATE_NODE_KEY"


@dataclass
class Benchmark:
    fixtures: list[Fixture]
    reports: dict[str, AuditReport]
    predicted: dict[str, list[Issue]]
    audit_seconds: float
    determinism: dict[str, Any]


def _audit_fixture(fixture: Fixture) -> AuditReport:
    """Public pipeline with default config: normalize -> run_audit."""
    normalized = normalize_table(list(fixture.rows), IDENTITY_COLUMN_MAP)
    return run_audit(normalized)


def _determinism_sample(fixtures: list[Fixture]) -> list[Fixture]:
    """First 4 fixtures of every category (24 total, both splits hit)."""
    sample: list[Fixture] = []
    for category in CATEGORIES:
        selected = [f for f in fixtures if f.category == category][:4]
        assert len(selected) == 4, category
        sample.extend(selected)
    return sample


def _run_benchmark() -> Benchmark:
    fixtures = generate_fixtures(seed=DEFAULT_SEED, count=DEFAULT_FIXTURE_COUNT)
    started = time.perf_counter()
    reports = {f.fixture_id: _audit_fixture(f) for f in fixtures}
    audit_seconds = time.perf_counter() - started
    predicted = {fid: list(report.issues) for fid, report in reports.items()}

    sample = _determinism_sample(fixtures)
    mismatches: list[dict[str, Any]] = []
    for fixture in sample:
        again = _audit_fixture(fixture)
        first_hash = report_hash(reports[fixture.fixture_id])
        second_hash = report_hash(again)
        recorded = reports[fixture.fixture_id].run_metadata.get("report_hash")
        if first_hash != second_hash or recorded != first_hash:
            mismatches.append(
                {
                    "fixture_id": fixture.fixture_id,
                    "category": fixture.category,
                    "first_report_hash": first_hash,
                    "second_report_hash": second_hash,
                    "recorded_report_hash": recorded,
                }
            )
    determinism = {
        "sampled_fixtures": len(sample),
        "sampled_ids": [f.fixture_id for f in sample],
        "categories_covered": sorted({f.category for f in sample}),
        "splits_covered": sorted({f.split for f in sample}),
        "mismatches": mismatches,
        "rate": 1.0 - len(mismatches) / len(sample) if sample else 0.0,
    }
    return Benchmark(fixtures, reports, predicted, audit_seconds, determinism)


@pytest.fixture(scope="module")
def benchmark() -> Benchmark:
    return _run_benchmark()


def _split_fixtures(bench: Benchmark, split: str) -> list[Fixture]:
    if split == "all":
        return bench.fixtures
    return [f for f in bench.fixtures if f.split == split]


def _scores(bench: Benchmark, split: str) -> dict[str, Any]:
    subset = _split_fixtures(bench, split)
    return oracle_fixtures.score_predictions(subset, bench.predicted)


def _issue_summary(issue: Issue) -> dict[str, Any]:
    return {
        "rule_id": issue.rule_id,
        "severity": str(issue.severity),
        "track_ids": list(issue.track_ids),
        "frame_range": list(issue.frame_range) if issue.frame_range else None,
    }


def _diagnose(bench: Benchmark) -> dict[str, Any]:
    """Per-fixture failure lists, mirroring score_predictions semantics.

    Every false negative / false positive / clean false positive /
    abstention failure is named with its fixture id, split, subtype and
    expected-vs-actual issues, so a gate failure is a precise blocker
    (plan T007 failure fallback), not just a dropped average.
    """
    failures: dict[str, list[dict[str, Any]]] = {
        "false_negatives": [],
        "false_positives": [],
        "clean_false_positives": [],
        "abstention_failures": [],
        "unexplained_extra_flagged": [],
    }
    explained_extra: Counter[str] = Counter()
    for fixture in bench.fixtures:
        predicted = bench.predicted[fixture.fixture_id]
        flagged = [i for i in predicted if str(i.severity) in FLAGGED_SEVERITIES]
        expected = oracle_fixtures.expected_issues(fixture)
        expected_tracks: dict[str, set[str]] = {}
        for issue in expected:
            expected_tracks.setdefault(issue.category, set()).update(issue.track_ids)

        matched: set[str] = set()
        for issue in flagged:
            pred_category = oracle_fixtures.category_of_rule(issue.rule_id)
            overlaps_swap = bool(
                set(issue.track_ids) & expected_tracks.get("observable_swap", set())
            )
            if pred_category == "motion_outlier" and fixture.category == "observable_swap":
                if overlaps_swap:
                    pred_category = "observable_swap"
            if pred_category in INJECTED:
                overlaps = bool(
                    set(issue.track_ids) & expected_tracks.get(pred_category, set())
                )
                if fixture.category == pred_category and overlaps:
                    matched.add(pred_category)
                elif fixture.category != pred_category:
                    matched.add(f"fp:{pred_category}")
                else:
                    failures["unexplained_extra_flagged"].append(
                        {
                            "fixture_id": fixture.fixture_id,
                            "split": fixture.split,
                            "category": fixture.category,
                            "subtype": fixture.subtype,
                            "reason": "injected-category rule on unexpected tracks",
                            "issue": _issue_summary(issue),
                        }
                    )
            elif (
                issue.rule_id == _EXPLAINED_EXTRA_RULE
                and fixture.category == "duplicate"
                and set(issue.track_ids) & expected_tracks.get("duplicate", set())
            ):
                explained_extra[issue.rule_id] += 1
            else:
                failures["unexplained_extra_flagged"].append(
                    {
                        "fixture_id": fixture.fixture_id,
                        "split": fixture.split,
                        "category": fixture.category,
                        "subtype": fixture.subtype,
                        "reason": "flagged issue maps to no injected category",
                        "issue": _issue_summary(issue),
                    }
                )

        base = {
            "fixture_id": fixture.fixture_id,
            "split": fixture.split,
            "category": fixture.category,
            "subtype": fixture.subtype,
        }
        if fixture.category in INJECTED and fixture.category not in matched:
            failures["false_negatives"].append(
                {
                    **base,
                    "expected": [e.to_dict() for e in expected],
                    "predicted_flagged": [_issue_summary(i) for i in flagged],
                }
            )
        for injected in INJECTED:
            if f"fp:{injected}" in matched:
                failures["false_positives"].append(
                    {
                        **base,
                        "false_positive_category": injected,
                        "predicted_flagged": [_issue_summary(i) for i in flagged],
                    }
                )
        if fixture.category == "clean" and flagged:
            failures["clean_false_positives"].append(
                {**base, "predicted_flagged": [_issue_summary(i) for i in flagged]}
            )
        if fixture.category == "unobservable_swap":
            abstentions = oracle_fixtures.expected_abstentions(fixture)
            expected_tracks_abstain = set(abstentions[0].track_ids) if abstentions else set()
            confirmed = [
                i
                for i in flagged
                if i.rule_id == "MOTION.PAIRWISE_ID_SWAP_CANDIDATE"
            ]
            abstained = [
                i
                for i in predicted
                if i.rule_id == "MOTION.PAIRWISE_ID_SWAP_CANDIDATE"
                and str(i.severity) == "UNDETERMINED"
                and set(i.track_ids) & expected_tracks_abstain
            ]
            if confirmed or not abstained:
                failures["abstention_failures"].append(
                    {
                        **base,
                        "expected_abstention_tracks": sorted(expected_tracks_abstain),
                        "confirmed_swap_issues": [_issue_summary(i) for i in confirmed],
                        "predicted": [_issue_summary(i) for i in predicted],
                    }
                )
    return {"failures": failures, "explained_extra_flagged": dict(explained_extra)}


def _hard_invariants(bench: Benchmark) -> dict[str, Any]:
    """A4: exact structural/time agreement with the oracle, all fixtures."""
    mismatches: list[dict[str, Any]] = []
    for fixture in bench.fixtures:
        predicted = {
            (i.rule_id, i.track_ids, i.frame_range, str(i.severity))
            for i in bench.predicted[fixture.fixture_id]
            if i.rule_id in STRUCTURAL_RULE_IDS
        }
        expected = {
            (e.rule_id, e.track_ids, e.frame_range, e.severity)
            for e in oracle_fixtures.expected_issues(fixture)
            if e.rule_id in STRUCTURAL_RULE_IDS
        }
        if predicted != expected:
            mismatches.append(
                {
                    "fixture_id": fixture.fixture_id,
                    "split": fixture.split,
                    "category": fixture.category,
                    "subtype": fixture.subtype,
                    "extra": [list(map(str, key)) for key in sorted(predicted - expected)],
                    "missing": [list(map(str, key)) for key in sorted(expected - predicted)],
                }
            )
    checked = len(bench.fixtures)
    return {
        "fixtures_checked": checked,
        "exact_matches": checked - len(mismatches),
        "rate": (checked - len(mismatches)) / checked if checked else 0.0,
        "compared_fields": ["rule_id", "track_ids", "frame_range", "severity"],
        "rule_ids": list(STRUCTURAL_RULE_IDS),
        "mismatches": mismatches,
    }


def _abstention(bench: Benchmark, split: str) -> dict[str, Any]:
    subset = [
        f for f in _split_fixtures(bench, split) if f.category == "unobservable_swap"
    ]
    abstained = 0
    for fixture in subset:
        predicted = bench.predicted[fixture.fixture_id]
        expected = oracle_fixtures.expected_abstentions(fixture)
        tracks = set(expected[0].track_ids) if expected else set()
        confirmed = any(
            i.rule_id == "MOTION.PAIRWISE_ID_SWAP_CANDIDATE"
            and str(i.severity) in FLAGGED_SEVERITIES
            for i in predicted
        )
        abstention = any(
            i.rule_id == "MOTION.PAIRWISE_ID_SWAP_CANDIDATE"
            and str(i.severity) == "UNDETERMINED"
            and set(i.track_ids) & tracks
            for i in predicted
        )
        if abstention and not confirmed:
            abstained += 1
    return {
        "total": len(subset),
        "abstained": abstained,
        "rate": abstained / len(subset) if subset else 0.0,
    }


def _git_commit() -> str:
    try:
        result = subprocess.run(
            ["git", "-C", str(_REPO), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    commit = result.stdout.strip()
    return commit if result.returncode == 0 and commit else "unknown"


def build_metrics(bench: Benchmark) -> dict[str, Any]:
    """Assemble the week1-metrics document from one benchmark run."""
    splits: dict[str, Any] = {}
    for split in ("dev", "holdout", "all"):
        scores = _scores(bench, split)
        splits[split] = {
            "fixtures": len(_split_fixtures(bench, split)),
            "per_category": scores["per_category"],
            "macro_f1": scores["macro_f1"],
            "clean": {
                "total": scores["clean_total"],
                "false_positive_fixtures": scores["clean_false_positive"],
                "false_positive_rate": scores["clean_false_positive_rate"],
            },
            "unobservable_swap": _abstention(bench, split),
            "oracle_extra_issues": scores["extra_issues"],
        }
    hard = _hard_invariants(bench)
    diagnosis = _diagnose(bench)
    manifest = build_manifest(bench.fixtures, seed=DEFAULT_SEED)
    manifest_path = _REPO / "evidence" / "synthetic_manifest.json"
    manifest_file_sha256 = None
    manifest_file_payload_sha256 = None
    if manifest_path.is_file():
        raw = manifest_path.read_bytes()
        manifest_file_sha256 = hashlib.sha256(raw).hexdigest()
        manifest_file_payload_sha256 = json.loads(raw.decode("utf-8")).get("sha256")

    gates = {
        "A2_holdout_macro_f1": {
            "threshold": f">= {MACRO_F1_MIN}",
            "value": splits["holdout"]["macro_f1"],
            "pass": splits["holdout"]["macro_f1"] >= MACRO_F1_MIN,
        },
        "A3_holdout_clean_fpr": {
            "threshold": f"<= {CLEAN_FPR_MAX}",
            "value": splits["holdout"]["clean"]["false_positive_rate"],
            "pass": splits["holdout"]["clean"]["false_positive_rate"] <= CLEAN_FPR_MAX,
        },
        "A4_hard_invariants_exact": {
            "threshold": f"== {HARD_INVARIANT_RATE_MIN}",
            "value": hard["rate"],
            "pass": hard["rate"] >= HARD_INVARIANT_RATE_MIN,
        },
        "A5_unobservable_abstention": {
            "threshold": f"== {ABSTENTION_RATE_MIN}",
            "value": splits["all"]["unobservable_swap"]["rate"],
            "holdout_value": splits["holdout"]["unobservable_swap"]["rate"],
            "pass": (
                splits["all"]["unobservable_swap"]["rate"] >= ABSTENTION_RATE_MIN
                and splits["holdout"]["unobservable_swap"]["rate"] >= ABSTENTION_RATE_MIN
            ),
        },
        "A7_determinism_sample": {
            "threshold": "== 1.0",
            "value": bench.determinism["rate"],
            "pass": bench.determinism["rate"] == 1.0,
        },
    }
    overall_pass = all(gate["pass"] for gate in gates.values()) and not any(
        diagnosis["failures"].values()
    )
    return {
        "schema": "celllineage.week1_metrics/1",
        "task": "P061-T007",
        "generated_at": datetime.now(UTC).isoformat(),
        "commit": _git_commit(),
        "seed": DEFAULT_SEED,
        "fixture_count": len(bench.fixtures),
        "generator_version": GENERATOR_VERSION,
        "manifest": {
            "payload_sha256": payload_sha256(bench.fixtures, seed=DEFAULT_SEED),
            "manifest_file": "evidence/synthetic_manifest.json",
            "manifest_file_sha256": manifest_file_sha256,
            "manifest_file_payload_sha256": manifest_file_payload_sha256,
            "payload_matches_manifest_file": (
                manifest_file_payload_sha256 == manifest["sha256"]
            ),
            "counts_by_category": manifest["counts_by_category"],
            "counts_by_split_category": manifest["counts_by_split_category"],
        },
        "config": {
            "pipeline": "normalize_table(IDENTITY_COLUMN_MAP) -> run_audit() defaults",
            "ruleset": "default-v1",
            "max_gap_frames_default": 2,
            "audit_seconds_for_500_fixtures": round(bench.audit_seconds, 3),
        },
        "splits": splits,
        "hard_invariants": hard,
        "determinism": bench.determinism,
        "explained_extra_flagged": diagnosis["explained_extra_flagged"],
        "failures": diagnosis["failures"],
        "gates": gates,
        "overall": "PASS" if overall_pass else "FAIL",
        "limitations": (
            "PROJECT_BOOK 12.3: these metrics cover only the synthetic fault "
            "model generated for P061; they are not real-microscopy accuracy "
            "and do not imply all real ID switches are identifiable. "
            "Unobservable swaps must remain UNDETERMINED."
        ),
    }


def _print_table(metrics: dict[str, Any]) -> None:
    print(f"P061-T007 week-1 gate: {metrics['overall']}")
    print(
        f"seed={metrics['seed']} fixtures={metrics['fixture_count']} "
        f"commit={metrics['commit']} generated_at={metrics['generated_at']}"
    )
    print(f"manifest payload sha256={metrics['manifest']['payload_sha256']}")
    for split in ("dev", "holdout", "all"):
        data = metrics["splits"][split]
        print(f"[{split}] fixtures={data['fixtures']} macro_f1={data['macro_f1']:.4f}")
        for category in INJECTED:
            stats = data["per_category"][category]
            print(
                f"  {category:<18} tp={stats['tp']} fp={stats['fp']} fn={stats['fn']} "
                f"P={stats['precision']:.4f} R={stats['recall']:.4f} F1={stats['f1']:.4f}"
            )
        clean = data["clean"]
        abstain = data["unobservable_swap"]
        print(
            f"  clean_fpr={clean['false_positive_fixtures']}/{clean['total']} "
            f"={clean['false_positive_rate']:.4f}  "
            f"abstention={abstain['abstained']}/{abstain['total']}={abstain['rate']:.4f}  "
            f"oracle_extra_issues={data['oracle_extra_issues']}"
        )
    hard = metrics["hard_invariants"]
    det = metrics["determinism"]
    print(
        f"hard_invariants exact={hard['exact_matches']}/{hard['fixtures_checked']} "
        f"rate={hard['rate']:.4f}"
    )
    print(
        f"determinism sampled={det['sampled_fixtures']} "
        f"categories={','.join(det['categories_covered'])} rate={det['rate']:.4f}"
    )
    for name, gate in metrics["gates"].items():
        print(f"gate {name}: value={gate['value']:.4f} {gate['threshold']} "
              f"{'PASS' if gate['pass'] else 'FAIL'}")
    for kind, items in metrics["failures"].items():
        if items:
            print(f"FAILURES {kind}: {len(items)} (see metrics JSON for fixture ids)")


# ---------------------------------------------------------------------------
# Gate tests
# ---------------------------------------------------------------------------


def test_fixture_set_is_the_frozen_500(benchmark: Benchmark) -> None:
    """A1: 500 fixed-seed fixtures, dev/holdout split, manifest agreement."""
    fixtures = benchmark.fixtures
    assert len(fixtures) == DEFAULT_FIXTURE_COUNT == 500
    assert Counter(f.split for f in fixtures) == {"dev": 400, "holdout": 100}
    manifest = build_manifest(fixtures, seed=DEFAULT_SEED)
    assert manifest["seed"] == DEFAULT_SEED
    assert manifest["sha256"] == payload_sha256(fixtures, seed=DEFAULT_SEED)
    manifest_path = _REPO / "evidence" / "synthetic_manifest.json"
    on_disk = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert on_disk["sha256"] == manifest["sha256"], "fixture payload drifted from manifest"
    assert on_disk["counts_by_category"] == manifest["counts_by_category"]
    assert on_disk["counts_by_split_category"] == manifest["counts_by_split_category"]
    # Every category and subtype is present in holdout (no silent narrowing).
    holdout = [f for f in fixtures if f.split == "holdout"]
    assert {f.category for f in holdout} == set(CATEGORIES)
    for category in CATEGORIES:
        assert {f.subtype for f in holdout if f.category == category}, category


def test_holdout_macro_f1_gate_a2(benchmark: Benchmark) -> None:
    """A2: holdout macro-F1 >= 0.95 over the four injected classes."""
    metrics = build_metrics(benchmark)
    _print_table(metrics)
    holdout = metrics["splits"]["holdout"]
    assert holdout["macro_f1"] >= MACRO_F1_MIN, json.dumps(
        metrics["failures"], indent=2, sort_keys=True
    )
    # Dev is reported separately and held to the same bar as a regression
    # guard; the frozen acceptance gate itself is the holdout number.
    assert metrics["splits"]["dev"]["macro_f1"] >= MACRO_F1_MIN
    for split in ("dev", "holdout"):
        for category in INJECTED:
            stats = metrics["splits"][split]["per_category"][category]
            assert stats["tp"] + stats["fn"] > 0, (split, category)


def test_clean_false_positive_rate_gate_a3(benchmark: Benchmark) -> None:
    """A3: clean-fixture false-positive rate <= 5% (fixture unit)."""
    for split in ("holdout", "dev", "all"):
        scores = _scores(benchmark, split)
        assert scores["clean_total"] > 0, split
        assert scores["clean_false_positive_rate"] <= CLEAN_FPR_MAX, (
            split,
            scores["clean_false_positive"],
            scores["clean_total"],
        )


def test_hard_invariants_exact_gate_a4(benchmark: Benchmark) -> None:
    """A4: structural/time issues match the oracle exactly on all 500."""
    hard = _hard_invariants(benchmark)
    assert hard["fixtures_checked"] == 500
    assert hard["rate"] >= HARD_INVARIANT_RATE_MIN, json.dumps(
        hard["mismatches"][:10], indent=2, sort_keys=True
    )
    # Non-vacuous: every hard-category fixture expects >= 1 structural
    # issue, every structural rule id is exercised somewhere, and the
    # timestamp-reversal subtype is present in both splits.
    reversal_splits = {
        f.split for f in benchmark.fixtures if f.subtype == "timestamp_reversal"
    }
    assert reversal_splits == {"dev", "holdout"}
    seen_rules: Counter[str] = Counter()
    for fixture in benchmark.fixtures:
        expected = [
            e
            for e in oracle_fixtures.expected_issues(fixture)
            if e.rule_id in STRUCTURAL_RULE_IDS
        ]
        if fixture.category in ("duplicate", "parent_division", "time_gap"):
            assert expected, fixture.fixture_id
        seen_rules.update(e.rule_id for e in expected)
    assert set(seen_rules) == set(STRUCTURAL_RULE_IDS), dict(seen_rules)


def test_unobservable_abstention_gate_a5(benchmark: Benchmark) -> None:
    """A5: unobservable swaps abstain (UNDETERMINED), never confirm."""
    for split in ("holdout", "dev", "all"):
        stats = _abstention(benchmark, split)
        assert stats["total"] > 0, split
        assert stats["rate"] >= ABSTENTION_RATE_MIN, (split, stats)
    # Stronger honesty check: no ERROR/WARN of any rule on these fixtures.
    for fixture in benchmark.fixtures:
        if fixture.category != "unobservable_swap":
            continue
        flagged = [
            i
            for i in benchmark.predicted[fixture.fixture_id]
            if str(i.severity) in FLAGGED_SEVERITIES
        ]
        assert flagged == [], (fixture.fixture_id, [_issue_summary(i) for i in flagged])


def test_determinism_report_hash_sample(benchmark: Benchmark) -> None:
    """A7 sample: >= 20 fixtures across all categories, identical hash."""
    det = benchmark.determinism
    assert det["sampled_fixtures"] >= 20
    assert set(det["categories_covered"]) == set(CATEGORIES)
    assert det["mismatches"] == []
    assert det["rate"] == 1.0


def test_no_unexplained_flagged_issues(benchmark: Benchmark) -> None:
    """Review guard: every flagged issue maps to an injected category.

    The single explained exception is VALIDATION.DUPLICATE_NODE_KEY on
    duplicate fixtures (normalize + structural double witness).  This
    catches warning noise that per-class F1 alone could hide.
    """
    diagnosis = _diagnose(benchmark)
    assert diagnosis["failures"]["unexplained_extra_flagged"] == [], json.dumps(
        diagnosis["failures"]["unexplained_extra_flagged"][:10], indent=2, sort_keys=True
    )
    assert diagnosis["failures"]["false_negatives"] == []
    assert diagnosis["failures"]["false_positives"] == []
    assert diagnosis["failures"]["clean_false_positives"] == []
    assert diagnosis["failures"]["abstention_failures"] == []
    # Diagnosis counts reconcile with the oracle scorer per split.
    for split in ("dev", "holdout", "all"):
        scores = _scores(benchmark, split)
        subset_ids = {f.fixture_id for f in _split_fixtures(benchmark, split)}
        fn = sum(
            1
            for item in diagnosis["failures"]["false_negatives"]
            if item["fixture_id"] in subset_ids
        )
        fp = sum(
            1
            for item in diagnosis["failures"]["false_positives"]
            if item["fixture_id"] in subset_ids
        )
        assert fn == sum(s["fn"] for s in scores["per_category"].values()), split
        assert fp == sum(s["fp"] for s in scores["per_category"].values()), split


def test_metrics_document_shape(benchmark: Benchmark) -> None:
    """Metrics JSON carries every field the T007 evidence contract needs."""
    metrics = build_metrics(benchmark)
    assert metrics["schema"] == "celllineage.week1_metrics/1"
    assert metrics["seed"] == DEFAULT_SEED
    assert metrics["fixture_count"] == 500
    assert metrics["generated_at"]
    assert metrics["commit"]
    assert len(metrics["manifest"]["payload_sha256"]) == 64
    assert metrics["manifest"]["payload_matches_manifest_file"] is True
    for split in ("dev", "holdout"):
        data = metrics["splits"][split]
        assert set(data["per_category"]) == set(INJECTED)
        for stats in data["per_category"].values():
            assert {"tp", "fp", "fn", "precision", "recall", "f1"} <= set(stats)
        assert "macro_f1" in data
        assert "false_positive_rate" in data["clean"]
        assert "rate" in data["unobservable_swap"]
    assert metrics["overall"] in ("PASS", "FAIL")
    assert metrics["overall"] == (
        "PASS" if all(g["pass"] for g in metrics["gates"].values()) else "FAIL"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="P061-T007 week-1 gate evaluator")
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="write week1-metrics JSON to this path (default: print only)",
    )
    args = parser.parse_args(argv)
    metrics = build_metrics(_run_benchmark())
    _print_table(metrics)
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps(metrics, sort_keys=True, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        print(f"metrics written to {args.output}")
    return 0 if metrics["overall"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
