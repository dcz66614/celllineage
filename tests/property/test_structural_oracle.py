"""Structural rules vs the independent oracle on all 500 fixtures (T004).

Spec anchors: PROJECT_BOOK.md 9.2 (hard invariants), 12.1/12.2 (500
fixed-seed fixtures; hard structure 100%). The oracle
(``oracle_fixtures.expected_issues``) re-derives the expected issue set
from the fixture rows independently of the product code; its conventions
are: a duplicate expects both duplicate rule ids, a cycle also expects
``STRUCT.PARENT_TIME_ORDER`` on the closing edge, and a multiple-parents
child also expects ``STRUCT.INCONSISTENT_PARENT``.

Coverage: every generated fixture is checked (not a sample) -- in
particular the hard-rule categories ``duplicate``, ``parent_division``
and ``time_gap`` (gap and timestamp-reversal subtypes) are covered in
full, clean fixtures must produce no
structural issue, and swap fixtures must produce no structural issue
(their expected motion issue belongs to T005 and is filtered out here).
Comparison is exact on (rule_id, track_ids, frame_range, severity).
"""

from __future__ import annotations

import sys
from collections import Counter
from pathlib import Path

import pytest

_HERE = Path(__file__).resolve().parent
_REPO = _HERE.parents[1]
for _path in (str(_REPO / "src"), str(_HERE)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import oracle_fixtures  # noqa: E402

from celllineage.core.normalize import normalize_table  # noqa: E402
from celllineage.core.rules_structural import (  # noqa: E402
    STRUCTURAL_RULE_IDS,
    run_structural_rules,
)
from celllineage.core.types import AuditConfig, ColumnMap  # noqa: E402
from celllineage.synthetic.generator import (  # noqa: E402
    DEFAULT_FIXTURE_COUNT,
    MAX_GAP_FRAMES,
    Fixture,
    generate_fixtures,
)

COLUMN_MAP = ColumnMap(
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

# The oracle's gap expectation assumes this budget; pin the config to it so
# generator, oracle and rules cannot silently drift apart.
CONFIG = AuditConfig(max_gap_frames=MAX_GAP_FRAMES)

HARD_CATEGORIES = ("duplicate", "parent_division", "time_gap")

IssueKey = tuple[str, tuple[str, ...], tuple[int, int], str]


@pytest.fixture(scope="module")
def fixtures() -> list[Fixture]:
    return generate_fixtures()


def predicted_keys(fixture: Fixture) -> set[IssueKey]:
    normalized = normalize_table(list(fixture.rows), COLUMN_MAP)
    issues = run_structural_rules(normalized, CONFIG)
    keys: set[IssueKey] = set()
    for issue in issues:
        assert issue.rule_id in STRUCTURAL_RULE_IDS
        assert issue.sequence_id == fixture.sequence_id
        assert issue.frame_range is not None
        assert issue.evidence["source_rows"]
        assert issue.explanation
        assert issue.limitations
        keys.add(
            (
                issue.rule_id,
                issue.track_ids,
                issue.frame_range,
                str(issue.severity),
            )
        )
    # No duplicate issue may hide inside the set comparison.
    assert len(keys) == len(issues), fixture.fixture_id
    return keys


def expected_keys(fixture: Fixture) -> set[IssueKey]:
    return {
        (e.rule_id, e.track_ids, e.frame_range, e.severity)
        for e in oracle_fixtures.expected_issues(fixture)
        if e.rule_id in STRUCTURAL_RULE_IDS
    }


def test_oracle_and_generator_gap_budgets_agree() -> None:
    assert oracle_fixtures.MAX_GAP_FRAMES == MAX_GAP_FRAMES == CONFIG.max_gap_frames


def test_all_500_fixtures_match_oracle_exactly(fixtures: list[Fixture]) -> None:
    assert len(fixtures) == DEFAULT_FIXTURE_COUNT == 500
    mismatches: list[str] = []
    for fixture in fixtures:
        predicted = predicted_keys(fixture)
        expected = expected_keys(fixture)
        if predicted != expected:
            mismatches.append(
                f"{fixture.fixture_id} ({fixture.category}/{fixture.subtype}): "
                f"extra={sorted(predicted - expected)} "
                f"missing={sorted(expected - predicted)}"
            )
    assert mismatches == [], "\n".join(mismatches[:20])


@pytest.mark.parametrize("category", HARD_CATEGORIES)
def test_hard_categories_fully_covered_and_exact(
    fixtures: list[Fixture], category: str
) -> None:
    selected = [f for f in fixtures if f.category == category]
    # Full coverage of the category, with every subtype represented.
    assert selected, category
    assert {f.subtype for f in selected} == {
        f.subtype for f in fixtures if f.category == category
    }
    for fixture in selected:
        assert predicted_keys(fixture) == expected_keys(fixture), fixture.fixture_id
        assert expected_keys(fixture), fixture.fixture_id


def test_clean_and_swap_fixtures_have_no_structural_issues(
    fixtures: list[Fixture],
) -> None:
    selected = [
        f
        for f in fixtures
        if f.category in ("clean", "observable_swap", "unobservable_swap")
    ]
    assert selected
    for fixture in selected:
        assert predicted_keys(fixture) == set(), fixture.fixture_id


def test_category_and_rule_coverage_counts(fixtures: list[Fixture]) -> None:
    categories = Counter(f.category for f in fixtures)
    for category in HARD_CATEGORIES:
        assert categories[category] > 0
    # Every structural rule id is exercised by at least one fixture.
    seen_rules: Counter[str] = Counter()
    for fixture in fixtures:
        for rule_id, _tracks, _frames, _severity in expected_keys(fixture):
            seen_rules[rule_id] += 1
    assert set(seen_rules) == set(STRUCTURAL_RULE_IDS), dict(seen_rules)


def test_structural_output_is_deterministic(fixtures: list[Fixture]) -> None:
    for fixture in fixtures[::37]:  # spread across categories/splits
        normalized = normalize_table(list(fixture.rows), COLUMN_MAP)
        first = run_structural_rules(normalized, CONFIG)
        second = run_structural_rules(normalized, CONFIG)
        assert [i.model_dump() for i in first] == [
            i.model_dump() for i in second
        ], fixture.fixture_id
        assert len({i.issue_id for i in first}) == len(first)
