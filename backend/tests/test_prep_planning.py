"""Unit tests for the cutoff planning rules; no database required.

Run from the backend directory:  python -m pytest tests/test_prep_planning.py
"""
from datetime import datetime, timedelta, timezone

import pytest

from core.errors import DomainError
from domain.prep_planning import (
    RISKY_OUTCOMES,
    _coerce,
    build_rows,
    evaluate,
    outcome_for,
    plan_options,
)

UTC = timezone.utc
T0 = datetime(2026, 12, 6, 0, 0, tzinfo=UTC)


def attempt(intake_code, succeeded, minutes=0, code=None):
    return {
        "code": code or f"TRY-{intake_code}-{minutes}",
        "intake_code": intake_code,
        "succeeded": succeeded,
        "recorded_by": "operator",
        "attempted_at": T0 + timedelta(minutes=minutes),
    }


def intake(code, revision, distance, spare=None):
    spare = spare or f"SP-{code}"
    return {
        "code": code,
        "rail_code": f"RAIL-{revision}",
        "spare_code": spare,
        "revision": revision,
        "candidates": [{"spare_code": spare, "distance_sq": distance, "geometry_fit": True}],
    }


def rows_with_outcomes(spec):
    """spec: list of (code, revision, distance, attempts) -> evaluated rows."""
    intakes = [intake(code, revision, distance) for code, revision, distance, _ in spec]
    attempts = [item for _, _, _, items in spec for item in items]
    return evaluate(build_rows(intakes, attempts), None)


def test_outcome_collapses_retries_without_duplicate_count():
    assert outcome_for([]) == "unanswered"
    assert outcome_for([attempt("A", False)]) == "failed"
    # Fail then pass: one intake, one success, not two orders.
    assert outcome_for([attempt("A", False, 1), attempt("A", True, 2)]) == "succeeded"
    assert outcome_for([attempt("A", True, 1), attempt("A", False, 2)]) == "succeeded"


def test_naive_timestamp_treated_as_utc():
    naive = datetime(2026, 12, 6, 0, 0)
    assert _coerce(naive) == T0


def test_late_attempts_are_excluded_until_next_class():
    spec = [("IN-1", "classic", 1.0, [attempt("IN-1", False, minutes=30)])]
    rows = rows_with_outcomes(spec)
    # Before the late record arrives the intake is unanswered.
    before = evaluate(build_rows(
        [intake("IN-1", "classic", 1.0)],
        [attempt("IN-1", False, minutes=30)],
    ), T0 + timedelta(minutes=10))
    assert before[0]["outcome"] == "unanswered"
    assert before[0]["visible_attempts"] == 0
    # After the cutoff the same intake is a visible failure.
    after = evaluate(build_rows(
        [intake("IN-1", "classic", 1.0)],
        [attempt("IN-1", False, minutes=30)],
    ), T0 + timedelta(minutes=60))
    assert after[0]["outcome"] == "failed"
    assert rows[0]["outcome"] == "failed"


def test_equal_distance_group_never_split():
    # Three classic intakes share distance 4.0; two are risky. With budget 2 the
    # whole group must enter together or stay out together.
    spec = [
        ("C-1", "classic", 4.0, [attempt("C-1", True)]),
        ("C-2", "classic", 4.0, []),
        ("C-3", "classic", 4.0, [attempt("C-3", False)]),
        ("R-1", "revised", 9.0, [attempt("R-1", True)]),
    ]
    rows = rows_with_outcomes(spec)
    best, frontier, _ = plan_options(rows, budget=2)
    assert set(best["admitted_codes"]) == {"C-1", "C-2", "C-3", "R-1"}
    assert best["risky_count"] == 2
    # Every frontier option admits the tied group atomically.
    for option in frontier:
        codes = set(option["admitted_codes"])
        assert ("C-2" in codes) == ("C-3" in codes)


def test_budget_violating_pairs_are_rejected():
    spec = [
        ("C-1", "classic", 1.0, []),
        ("C-2", "classic", 2.0, [attempt("C-2", False)]),
        ("C-3", "classic", 3.0, [attempt("C-3", True)]),
    ]
    rows = rows_with_outcomes(spec)
    best, _, ranked = plan_options(rows, budget=2)
    # All three would mean 2 risky (allowed); every listed pair respects budget.
    assert best["admitted_count"] == 3
    assert best["risky_count"] == 2
    assert all(option["risky_count"] <= 2 for option in ranked)
    # With no risk allowance the empty pair still works but admits nothing.
    strict, _, strict_ranked = plan_options(rows, budget=0)
    assert strict["admitted_count"] == 0
    assert all(option["risky_count"] == 0 for option in strict_ranked)


def test_maximize_count_then_lower_rate_without_squeezing_the_other():
    # Classic: 4 intakes, distances 1,1,5,5; revised: 2 intakes, distances 2,8.
    # Risk is arranged so several pairs are feasible; the chosen pair must first
    # maximise total admitted, then lift the weaker generation's rate.
    spec = [
        ("C-1", "classic", 1.0, [attempt("C-1", True)]),
        ("C-2", "classic", 1.0, [attempt("C-2", True)]),
        ("C-3", "classic", 5.0, []),
        ("C-4", "classic", 5.0, [attempt("C-4", True)]),
        ("R-1", "revised", 2.0, [attempt("R-1", True)]),
        ("R-2", "revised", 8.0, [attempt("R-2", False)]),
    ]
    rows = rows_with_outcomes(spec)
    best, frontier, _ = plan_options(rows, budget=2)
    # Full admission = 6 intakes, risky = 2 (C-3 unanswered, R-2 failed).
    assert best["admitted_count"] == 6
    assert best["classic_rate"] == 1.0
    assert best["revised_rate"] == 1.0
    assert best["lower_rate"] == 1.0

    # Now make full admission infeasible: three risky at the widest pair.
    spec[4] = ("R-1", "revised", 2.0, [])  # unanswered
    spec[5] = ("R-2", "revised", 8.0, [])  # unanswered
    rows = rows_with_outcomes(spec)
    best, _, _ = plan_options(rows, budget=2)
    # Widest pair carries 3 risky intakes (C-3, R-1, R-2) and is rejected;
    # dropping R-2 keeps 5 intakes within the two-intake budget.
    assert "R-2" not in best["admitted_codes"]
    assert best["admitted_count"] == 5
    assert best["risky_count"] == 2
    # Weaker generation (revised 1/2 = 0.5) is reported honestly.
    assert best["revised_rate"] == 0.5
    assert best["lower_rate"] == 0.5


def test_pareto_dominance_prefers_free_improvement():
    # Two feasible options with the same count but different lower rates: the
    # higher lower-rate option dominates and must win.
    spec = [
        ("C-1", "classic", 1.0, [attempt("C-1", True)]),
        ("C-2", "classic", 4.0, [attempt("C-2", True)]),
        ("R-1", "revised", 1.0, []),
        ("R-2", "revised", 4.0, [attempt("R-2", False)]),
    ]
    rows = rows_with_outcomes(spec)
    best, frontier, _ = plan_options(rows, budget=2)
    # Widest pair admits all four with exactly two risky intakes and rate 1.0.
    assert best["admitted_count"] == 4
    assert best["lower_rate"] == 1.0
    # A narrower pair is dominated and therefore absent from the frontier.
    assert all(
        not (option["admitted_count"] == 4 and option["lower_rate"] < 1.0)
        for option in frontier
    )


def test_risky_outcomes_constant():
    assert set(RISKY_OUTCOMES) == {"failed", "unanswered"}


def test_missing_candidate_in_snapshot_raises():
    bad = [{
        "code": "X-1", "revision": "classic", "spare_code": "GHOST",
        "candidates": [{"spare_code": "OTHER", "distance_sq": 1.0}],
    }]
    with pytest.raises(DomainError):
        build_rows(bad, [])


def test_lines_only_take_observed_distances_and_none_means_empty():
    spec = [
        ("C-1", "classic", 2.5, [attempt("C-1", True)]),
        ("R-1", "revised", 7.5, [attempt("R-1", True)]),
    ]
    rows = rows_with_outcomes(spec)
    best, _, ranked = plan_options(rows, budget=2)
    observed_classic = {option["classic_limit"] for option in ranked}
    observed_revised = {option["revised_limit"] for option in ranked}
    assert observed_classic <= {None, 2.5}
    assert observed_revised <= {None, 7.5}
    # The empty pair is always feasible and admits nothing; rates are honest 0.0.
    empty = next(o for o in ranked if o["classic_limit"] is None and o["revised_limit"] is None)
    assert empty["admitted_count"] == 0
    assert empty["classic_rate"] == 0.0
    assert empty["revised_rate"] == 0.0
    assert empty["lower_rate"] == 0.0


def test_deterministic_tie_break_keeps_stable_choice():
    # Symmetric data: several frontier options tie on count and rate; the
    # smallest limits (conservative, deterministic) must be selected.
    spec = [
        ("C-1", "classic", 1.0, [attempt("C-1", True)]),
        ("C-2", "classic", 2.0, [attempt("C-2", True)]),
        ("R-1", "revised", 1.0, [attempt("R-1", True)]),
        ("R-2", "revised", 2.0, [attempt("R-2", True)]),
    ]
    rows = rows_with_outcomes(spec)
    first, _, _ = plan_options(rows, budget=2)
    second, _, _ = plan_options(rows, budget=2)
    assert first == second
    assert first["classic_limit"] == 2.0
    assert first["revised_limit"] == 2.0
