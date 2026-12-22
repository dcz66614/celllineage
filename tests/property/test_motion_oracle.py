"""Motion rules against the 500-fixture synthetic oracle (P061-T005).

Calibration discipline (PROJECT_BOOK section 12.1, plan section 7.2):
thresholds in ``rules_motion`` were calibrated on the dev split only
(fixture numeric id % 5 != 0).  This test re-checks the dev numbers and
then *reports* the holdout numbers (id % 5 == 0) without tuning on them;
the holdout assertions are the frozen acceptance gates A2 (swap class),
A3 (clean false-positive rate) and A5 (unobservable abstention), not a
calibration loop.

Only the motion rules run here, so ``score_predictions`` macro-F1 over all
four injected classes is not meaningful in this file (structural/time
classes are T004/T007 territory); the swap-class precision/recall/F1,
clean FPR and unobservable abstention rate are the motion-relevant
numbers.  ``MOTION.OUTLIER`` warnings on observable-swap fixtures count
toward the swap class per the oracle convention.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

_HERE = Path(__file__).resolve().parent
_REPO = _HERE.parents[1]
for _path in (str(_REPO / "src"), str(_HERE)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import oracle_fixtures  # noqa: E402

from celllineage.core.normalize import normalize_table  # noqa: E402
from celllineage.core.rules_motion import (  # noqa: E402
    RULE_PAIRWISE_ID_SWAP_CANDIDATE,
    run_motion_rules,
)
from celllineage.core.types import AuditConfig, ColumnMap, Issue, Severity  # noqa: E402
from celllineage.synthetic.generator import Fixture, generate_fixtures  # noqa: E402

score_predictions = oracle_fixtures.score_predictions

_COLUMN_MAP = ColumnMap(
    sequence_id="sequence_id",
    frame="frame",
    track_id="track_id",
    x="x",
    y="y",
    z="z",
    timestamp="timestamp",
    parent_track_id="parent_track_id",
    event="event",
    confidence="confidence",
    area="area",
    mean_intensity="mean_intensity",
)


@pytest.fixture(scope="module")
def benchmark() -> tuple[list[Fixture], dict[str, list[Issue]]]:
    fixtures = generate_fixtures()
    assert len(fixtures) == 500
    predicted: dict[str, list[Issue]] = {}
    for fixture in fixtures:
        normalized = normalize_table(list(fixture.rows), _COLUMN_MAP)
        predicted[fixture.fixture_id] = run_motion_rules(normalized, AuditConfig())
    return fixtures, predicted


def _split_scores(
    benchmark: tuple[list[Fixture], dict[str, list[Issue]]], split: str
) -> dict[str, Any]:
    fixtures, predicted = benchmark
    subset = [fixture for fixture in fixtures if fixture.split == split]
    assert subset
    scores: dict[str, Any] = score_predictions(subset, predicted)
    swap = scores["per_category"]["observable_swap"]
    # Clean-fixture UNDETERMINED abstentions are reported separately: they
    # are not false positives (no ERROR/WARN), but their count must stay
    # visible so widening abstention cannot silently tax clean data.
    clean_undetermined = sum(
        1
        for fixture in subset
        if fixture.category == "clean"
        for issue in predicted[fixture.fixture_id]
        if issue.rule_id == RULE_PAIRWISE_ID_SWAP_CANDIDATE
        and issue.severity is Severity.UNDETERMINED
    )
    print(f"[motion-oracle:{split}] clean_undetermined_issues={clean_undetermined}")
    print(
        f"[motion-oracle:{split}] fixtures={len(subset)} "
        f"swap tp={swap['tp']} fp={swap['fp']} fn={swap['fn']} "
        f"P={swap['precision']:.4f} R={swap['recall']:.4f} F1={swap['f1']:.4f} "
        f"clean_fpr={scores['clean_false_positive']}/{scores['clean_total']} "
        f"={scores['clean_false_positive_rate']:.4f} "
        f"unobservable_abstention={scores['unobservable_abstained']}/"
        f"{scores['unobservable_total']} "
        f"={scores['unobservable_abstention_rate']:.4f} "
        f"extra_issues={scores['extra_issues']}"
    )
    return scores


def test_dev_split_calibration_numbers(
    benchmark: tuple[list[Fixture], dict[str, list[Issue]]],
) -> None:
    scores = _split_scores(benchmark, "dev")
    swap = scores["per_category"]["observable_swap"]
    assert swap["f1"] >= 0.95
    assert scores["clean_false_positive_rate"] <= 0.05
    assert scores["unobservable_abstention_rate"] == 1.0


def test_holdout_split_reported_against_frozen_gates(
    benchmark: tuple[list[Fixture], dict[str, list[Issue]]],
) -> None:
    # Report-only split: thresholds were frozen from dev before this ran.
    scores = _split_scores(benchmark, "holdout")
    swap = scores["per_category"]["observable_swap"]
    assert swap["precision"] >= 0.95
    assert swap["recall"] >= 0.95
    assert swap["f1"] >= 0.95
    assert scores["clean_false_positive_rate"] <= 0.05
    assert scores["unobservable_abstention_rate"] == 1.0


def test_close_crossing_clean_never_warns_swap(
    benchmark: tuple[list[Fixture], dict[str, list[Issue]]],
) -> None:
    fixtures, predicted = benchmark
    checked = 0
    for fixture in fixtures:
        if fixture.category == "clean" and fixture.subtype == "close_crossing_clean":
            checked += 1
            offenders = [
                issue
                for issue in predicted[fixture.fixture_id]
                if issue.rule_id == RULE_PAIRWISE_ID_SWAP_CANDIDATE
                and issue.severity is Severity.WARN
            ]
            assert offenders == [], fixture.fixture_id
    assert checked > 0


def test_unobservable_swap_never_confirmed_and_always_abstains(
    benchmark: tuple[list[Fixture], dict[str, list[Issue]]],
) -> None:
    fixtures, predicted = benchmark
    checked = 0
    for fixture in fixtures:
        if fixture.category != "unobservable_swap":
            continue
        checked += 1
        swaps = [
            issue
            for issue in predicted[fixture.fixture_id]
            if issue.rule_id == RULE_PAIRWISE_ID_SWAP_CANDIDATE
        ]
        assert not any(issue.severity is Severity.WARN for issue in swaps), (
            fixture.fixture_id
        )
        assert any(
            issue.severity is Severity.UNDETERMINED for issue in swaps
        ), fixture.fixture_id
    assert checked > 0
