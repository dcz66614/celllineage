"""Property tests for the synthetic generator and oracle (P061-T003).

Covers PROJECT_BOOK 12.1/12.2 fixture requirements: 500 fixed-seed
fixtures, four injected classes, clean negatives, unobservable swaps
with expected abstention, dev/holdout separation by fixture id, and
byte-level determinism.  Tests use plain asserts and no pytest fixtures
so the file also runs directly with ``python3 test_generator.py`` when
pytest is unavailable.
"""

from __future__ import annotations

import json
import math
import sys
from collections import Counter
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_REPO = _HERE.parents[1]
for _path in (str(_REPO / "src"), str(_HERE)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import oracle_fixtures  # noqa: E402

from celllineage.synthetic import generator  # noqa: E402
from celllineage.synthetic.generator import (  # noqa: E402
    BASE_CATEGORY_COUNTS,
    DEFAULT_SEED,
    INJECTED_CATEGORIES,
    MAX_GAP_FRAMES,
    SUBTYPE_WEIGHTS,
    build_manifest,
    canonical_payload,
    generate_fixtures,
    is_holdout_id,
)

_FIXTURES = None


def fixtures():
    global _FIXTURES
    if _FIXTURES is None:
        _FIXTURES = generate_fixtures()
    return _FIXTURES


def test_determinism_byte_identical():
    first = canonical_payload(fixtures())
    second = canonical_payload(generate_fixtures(seed=DEFAULT_SEED, count=500))
    assert first == second
    assert build_manifest(fixtures()) == build_manifest(generate_fixtures())
    # A different seed must actually change the payload.
    assert canonical_payload(generate_fixtures(seed=DEFAULT_SEED + 1)) != first


def test_fixture_count_ids_and_tracklet_bounds():
    all_fixtures = fixtures()
    assert len(all_fixtures) == 500
    ids = [f.fixture_id for f in all_fixtures]
    assert ids == [f"SYN-{i:04d}" for i in range(1, 501)]
    assert len(set(ids)) == 500
    track_counts = [len(f.track_ids) for f in all_fixtures]
    assert min(track_counts) >= 1
    assert max(track_counts) <= 12
    # The 1-12 range is genuinely exercised, not just bounded.
    assert min(track_counts) == 1
    assert max(track_counts) >= 10
    for fixture in all_fixtures:
        assert fixture.sequence_id == fixture.fixture_id
        assert fixture.rows
        for row in fixture.rows:
            assert row["sequence_id"] == fixture.fixture_id
            assert isinstance(row["frame"], int) and row["frame"] >= 0
            assert math.isfinite(row["x"]) and math.isfinite(row["y"])
            assert row["z"] is None or math.isfinite(row["z"])
            assert row["event"] in (None, "division_complete", "division_partial")


def test_category_and_subtype_counts_match_manifest():
    all_fixtures = fixtures()
    manifest = build_manifest(all_fixtures)
    assert manifest["seed"] == DEFAULT_SEED
    assert manifest["fixture_count"] == 500
    assert manifest["max_gap_frames"] == MAX_GAP_FRAMES
    assert manifest["counts_by_category"] == BASE_CATEGORY_COUNTS
    assert manifest["injected_counts"] == {c: BASE_CATEGORY_COUNTS[c] for c in INJECTED_CATEGORIES}
    assert manifest["clean_count"] == BASE_CATEGORY_COUNTS["clean"]
    assert manifest["unobservable_count"] == BASE_CATEGORY_COUNTS["unobservable_swap"]
    expected_subtypes = {
        f"{category}/{subtype}": count
        for category, subtypes in SUBTYPE_WEIGHTS.items()
        for subtype, count in subtypes.items()
    }
    assert manifest["counts_by_subtype"] == expected_subtypes
    counted = Counter(f.category for f in all_fixtures)
    assert dict(counted) == BASE_CATEGORY_COUNTS
    assert len(manifest["sha256"]) == 64
    int(manifest["sha256"], 16)  # hex


def test_dev_holdout_separation_by_id():
    all_fixtures = fixtures()
    manifest = build_manifest(all_fixtures)
    dev_ids = {f.fixture_id for f in all_fixtures if f.split == "dev"}
    holdout_ids = {f.fixture_id for f in all_fixtures if f.split == "holdout"}
    assert dev_ids.isdisjoint(holdout_ids)
    assert dev_ids | holdout_ids == {f.fixture_id for f in all_fixtures}
    assert len(holdout_ids) == 100
    assert len(dev_ids) == 400
    for fixture in all_fixtures:
        assert (fixture.split == "holdout") == is_holdout_id(fixture.fixture_id)
    assert set(manifest["holdout_ids"]) == holdout_ids
    assert set(manifest["dev_ids"]) == dev_ids
    # Every category and subtype is represented in holdout, roughly in
    # proportion, so holdout macro-F1 is measurable per class.
    holdout_by_category = Counter(f.category for f in all_fixtures if f.split == "holdout")
    for category, total in BASE_CATEGORY_COUNTS.items():
        assert holdout_by_category[category] >= max(5, total // 10), category
    holdout_subtypes = {f"{f.category}/{f.subtype}" for f in all_fixtures if f.split == "holdout"}
    all_subtypes = {
        f"{category}/{subtype}"
        for category, subtypes in SUBTYPE_WEIGHTS.items()
        for subtype in subtypes
    }
    assert holdout_subtypes == all_subtypes


def test_clean_negatives_are_structurally_legal():
    clean = [f for f in fixtures() if f.category == "clean"]
    assert len(clean) == BASE_CATEGORY_COUNTS["clean"]
    # All clean subtypes from spec 12.1 are present.
    assert {f.subtype for f in clean} == set(SUBTYPE_WEIGHTS["clean"])
    for fixture in clean:
        # The independent oracle scan must find nothing at all.
        assert oracle_fixtures.expected_issues(fixture) == (), fixture.fixture_id
        assert oracle_fixtures.expected_abstentions(fixture) == ()
        # Explicit self-checks, independent of the oracle scan:
        node_keys = [(row["sequence_id"], row["frame"], row["track_id"]) for row in fixture.rows]
        assert len(node_keys) == len(set(node_keys)), fixture.fixture_id
        by_track: dict[str, list[dict]] = {}
        for row in fixture.rows:
            by_track.setdefault(row["track_id"], []).append(row)
        children: dict[str, set[str]] = {}
        for track_id, rows in by_track.items():
            parents = {r["parent_track_id"] for r in rows if r["parent_track_id"]}
            assert len(parents) <= 1, fixture.fixture_id
            frames = sorted(r["frame"] for r in rows)
            for prev, curr in zip(frames, frames[1:], strict=False):
                assert curr - prev <= MAX_GAP_FRAMES + 1, fixture.fixture_id
            for parent in parents:
                assert parent in by_track, fixture.fixture_id
                parent_end = max(r["frame"] for r in by_track[parent])
                assert parent_end < frames[0], fixture.fixture_id
                children.setdefault(parent, set()).add(track_id)
        for track_id, rows in by_track.items():
            events = {r["event"] for r in rows}
            if "division_complete" in events:
                assert len(children.get(track_id, set())) == 2, fixture.fixture_id
            if "division_partial" in events:
                assert 1 <= len(children.get(track_id, set())) <= 2, fixture.fixture_id


def test_injected_fixtures_match_oracle_category():
    for fixture in fixtures():
        expected = oracle_fixtures.expected_issues(fixture)
        if fixture.category in INJECTED_CATEGORIES:
            assert expected, fixture.fixture_id
            assert {issue.category for issue in expected} == {fixture.category}, (
                fixture.fixture_id,
                expected,
            )
            label = fixture.truth[0]
            assert label.category == fixture.category
            assert label.subtype == fixture.subtype
            assert label.frame_range is not None
            assert label.frame_range[0] <= label.frame_range[1]
        elif fixture.category == "clean":
            assert expected == ()
            assert fixture.truth[0].expected_severity == "NONE"
        elif fixture.category == "unobservable_swap":
            assert expected == ()


def test_parent_division_subtypes_cover_spec_cases():
    subtypes = Counter(f.subtype for f in fixtures() if f.category == "parent_division")
    assert subtypes == Counter(SUBTYPE_WEIGHTS["parent_division"])
    # division_count really includes 0, 1 and 3 child variants.
    child_counts = {
        f.truth[0].details["child_count"] for f in fixtures() if f.subtype == "division_count"
    }
    assert child_counts == {0, 1, 3}
    cycle_lengths = {
        f.truth[0].details["cycle_length"] for f in fixtures() if f.subtype == "lineage_cycle"
    }
    assert cycle_lengths == {2, 3}


def test_timestamp_reversal_subtype_is_injected_and_labelled():
    reversal = [f for f in fixtures() if f.subtype == "timestamp_reversal"]
    assert len(reversal) == SUBTYPE_WEIGHTS["time_gap"]["timestamp_reversal"] == 24
    # Present in both splits, so holdout measures the reversal subtype.
    assert {f.split for f in reversal} == {"dev", "holdout"}
    gap = [f for f in fixtures() if f.category == "time_gap"]
    assert len(gap) == BASE_CATEGORY_COUNTS["time_gap"] == 70
    for fixture in reversal:
        label = fixture.truth[0]
        assert label.category == "time_gap"
        assert label.rule_ids == ("TIME.TIMESTAMP_REVERSAL",)
        assert label.expected_severity == "ERROR"
        (target_id,) = label.track_ids
        rows = sorted(
            (r for r in fixture.rows if r["track_id"] == target_id),
            key=lambda r: r["frame"],
        )
        frames = [r["frame"] for r in rows]
        stamps = [r["timestamp"] for r in rows]
        # Contiguous frames (no gap injection) and a strictly decreasing
        # run after the labelled peak frame.
        assert frames == list(range(frames[0], frames[0] + len(frames)))
        peak = label.details["peak_frame"]
        assert label.frame_range == (peak, frames[-1])
        violating = [
            [a, b]
            for a, b, sa, sb in zip(frames, frames[1:], stamps, stamps[1:], strict=False)
            if sb < sa
        ]
        assert violating == label.details["violating_frame_pairs"]
        assert violating  # non-vacuous
        # The independent oracle expects exactly the reversal issues.
        expected = oracle_fixtures.expected_issues(fixture)
        assert {e.rule_id for e in expected} == {"TIME.TIMESTAMP_REVERSAL"}
        assert len(expected) == len(violating)
        assert all(e.severity == "ERROR" for e in expected)
    # No other fixture carries a non-increasing timestamp run.
    for fixture in fixtures():
        if fixture.subtype == "timestamp_reversal":
            continue
        by_track = {}
        for row in fixture.rows:
            by_track.setdefault(row["track_id"], []).append(row)
        for track_rows in by_track.values():
            # One stamp per frame (duplicate injections repeat a frame).
            stamp_by_frame = {}
            for r in track_rows:
                stamp_by_frame.setdefault(r["frame"], r["timestamp"])
            stamps = [stamp_by_frame[f] for f in sorted(stamp_by_frame)]
            assert all(b > a for a, b in zip(stamps, stamps[1:], strict=False)), (
                fixture.fixture_id
            )


def test_observable_swaps_are_observable():
    swaps = [f for f in fixtures() if f.category == "observable_swap"]
    assert len(swaps) == BASE_CATEGORY_COUNTS["observable_swap"]
    for fixture in swaps:
        costs = oracle_fixtures.swap_costs(fixture)
        assert costs is not None
        same, swap = costs
        # Constant-velocity residual is decisively worse under the same
        # assignment than under the swapped one (spec 9.4).
        assert same >= 8.0, (fixture.fixture_id, same, swap)
        assert same - swap >= 8.0, (fixture.fixture_id, same, swap)
        assert swap <= 1.0, (fixture.fixture_id, same, swap)
        # Oracle recomputation agrees with the generator's recorded costs
        # up to row rounding.
        details = fixture.truth[0].details
        assert abs(details["same_cost"] - same) < 0.05
        assert abs(details["swap_cost"] - swap) < 0.05


def test_unobservable_swaps_expect_abstention():
    unobservable = [f for f in fixtures() if f.category == "unobservable_swap"]
    assert len(unobservable) == BASE_CATEGORY_COUNTS["unobservable_swap"]
    assert {f.subtype for f in unobservable} == set(SUBTYPE_WEIGHTS["unobservable_swap"])
    for fixture in unobservable:
        assert fixture.truth[0].expected_severity == "UNDETERMINED"
        abstentions = oracle_fixtures.expected_abstentions(fixture)
        assert len(abstentions) == 1
        assert abstentions[0].severity == "UNDETERMINED"
        costs = oracle_fixtures.swap_costs(fixture)
        assert costs is not None
        same, swap = costs
        # Within observation noise: no decisive margin either way, so a
        # coordinate-only auditor must abstain rather than confirm.
        assert same <= 1.0, (fixture.fixture_id, same, swap)
        assert same - swap <= 1.0, (fixture.fixture_id, same, swap)


def test_oracle_and_generator_are_independent_of_core_rules():
    oracle_source = (_HERE / "oracle_fixtures.py").read_text(encoding="utf-8")
    generator_source = (_REPO / "src" / "celllineage" / "synthetic" / "generator.py").read_text(
        encoding="utf-8"
    )
    for source in (oracle_source, generator_source):
        assert "celllineage.core" not in source
        assert "rules_structural" not in source
        assert "rules_motion" not in source
    # The oracle must not import the generator either; the shared gap
    # constant is duplicated and checked for agreement here.
    assert "synthetic" not in oracle_source.split('"""', 2)[-1]
    assert oracle_fixtures.MAX_GAP_FRAMES == generator.MAX_GAP_FRAMES


def test_scoring_perfect_and_empty_predictions():
    all_fixtures = fixtures()
    perfect: dict[str, list[dict]] = {}
    for fixture in all_fixtures:
        predicted = [
            {
                "rule_id": issue.rule_id,
                "track_ids": list(issue.track_ids),
                "severity": issue.severity,
            }
            for issue in oracle_fixtures.expected_issues(fixture)
        ]
        predicted += [
            {
                "rule_id": issue.rule_id,
                "track_ids": list(issue.track_ids),
                "severity": issue.severity,
            }
            for issue in oracle_fixtures.expected_abstentions(fixture)
        ]
        perfect[fixture.fixture_id] = predicted
    scores = oracle_fixtures.score_predictions(all_fixtures, perfect)
    assert scores["macro_f1"] == 1.0
    assert scores["clean_false_positive_rate"] == 0.0
    assert scores["unobservable_abstention_rate"] == 1.0
    for category in INJECTED_CATEGORIES:
        assert scores["per_category"][category]["f1"] == 1.0

    empty = oracle_fixtures.score_predictions(all_fixtures, {})
    assert empty["macro_f1"] == 0.0
    assert empty["clean_false_positive_rate"] == 0.0
    assert empty["unobservable_abstention_rate"] == 0.0

    # Confirming every unobservable swap must fail abstention and hurt
    # swap precision; flagging every clean fixture must fail the FPR.
    reckless: dict[str, list[dict]] = {}
    for fixture in all_fixtures:
        if fixture.category in ("clean", "unobservable_swap"):
            reckless[fixture.fixture_id] = [
                {
                    "rule_id": "MOTION.PAIRWISE_ID_SWAP_CANDIDATE",
                    "track_ids": list(fixture.track_ids[:2]),
                    "severity": "WARN",
                }
            ]
    reckless_scores = oracle_fixtures.score_predictions(all_fixtures, reckless)
    assert reckless_scores["clean_false_positive_rate"] == 1.0
    assert reckless_scores["unobservable_abstention_rate"] == 0.0
    assert reckless_scores["per_category"]["observable_swap"]["fp"] > 0


def test_manifest_file_matches_generation():
    manifest_path = _REPO / "evidence" / "synthetic_manifest.json"
    if not manifest_path.exists():
        # The manifest is written by the generator CLI; when tests run
        # before that step there is nothing to compare against.
        return
    on_disk = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert on_disk == build_manifest(fixtures())


def _run_all() -> int:
    tests = [
        (name, obj)
        for name, obj in sorted(globals().items())
        if name.startswith("test_") and callable(obj)
    ]
    failures = 0
    for name, test in tests:
        try:
            test()
        except Exception as exc:  # noqa: BLE001 - report and continue
            failures += 1
            print(f"FAIL {name}: {exc!r}")
        else:
            print(f"PASS {name}")
    print(f"{len(tests) - failures}/{len(tests)} tests passed")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(_run_all())
