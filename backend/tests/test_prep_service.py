"""Service-layer orchestration tests with an in-memory stand-in for Postgres.

The fake connection answers the exact statements the service modules issue, so
the planning flow, snapshot shape and retry counting are exercised without a
database. SQL dialect itself mirrors the statements already used in the codebase.
"""
import os
from datetime import datetime, timedelta, timezone

import pytest
from psycopg.types.json import Jsonb

os.environ.setdefault("DATABASE_URL", "postgresql://example")
os.environ.setdefault("REDIS_URL", "redis://example")
os.environ.setdefault("PROJECT_ID", "wangxu-test")
os.environ.setdefault("JWT_SECRET", "x" * 32)

from core.errors import DomainError
from domain.prep_planning import PrepPlanInput
from domain.prep_plans import freeze, latest_plan, plan_by_code
from domain.trial_attempts import TrialAttemptInput, list_attempts, record_attempt

UTC = timezone.utc
T0 = datetime(2026, 12, 6, 8, 0, tzinfo=UTC)


def unwrap(value):
    return value.obj if isinstance(value, Jsonb) else value


class FakeResult:
    def __init__(self, rows=None, row=None):
        self._rows, self._row = rows, row

    def fetchall(self):
        return self._rows if self._rows is not None else []

    def fetchone(self):
        return self._row


class FakeConn:
    def __init__(self):
        self.intakes = []
        self.attempts = []
        self.plans = []
        self._plan_seq = 100
        self._try_seq = 1

    def execute(self, sql, params=None):
        s = " ".join(sql.split())
        if s.startswith("SELECT now()"):
            return FakeResult(row={"now": T0})
        if "FROM fitting_intakes i" in s:
            return FakeResult(rows=list(self.intakes))
        if s.startswith("SELECT * FROM fitting_intakes WHERE code"):
            code = params[0]
            return FakeResult(row=next((r for r in self.intakes if r["code"] == code), None))
        if s.startswith("INSERT INTO fit_trial_attempts"):
            row = {
                "id": self._try_seq, "code": params[0], "intake_code": params[1],
                "succeeded": params[2], "recorded_by": params[3], "note": params[4],
                # Attempts happen before class opening unless a test rewinds one later.
                "attempted_at": T0 - timedelta(minutes=self._try_seq),
            }
            self._try_seq += 1
            self.attempts.append(row)
            return FakeResult(row=row)
        if s.startswith("SELECT * FROM fit_trial_attempts WHERE intake_code"):
            return FakeResult(rows=[r for r in self.attempts if r["intake_code"] == params[0]])
        if "FROM fit_trial_attempts ORDER BY" in s:
            return FakeResult(rows=list(self.attempts))
        if s.startswith("INSERT INTO prep_cutoff_plans"):
            self._plan_seq += 1
            row = {
                "id": self._plan_seq, "code": params[0], "frozen_at": params[1],
                "classic_limit": params[2], "revised_limit": params[3],
                "eligible_budget": params[4], "admitted_count": params[5],
                "classic_rate": params[6], "revised_rate": params[7],
                "lower_rate": params[8], "ranked_options": unwrap(params[9]),
                "admitted_intakes": unwrap(params[10]),
                "intake_outcomes": unwrap(params[11]), "created_by": params[12],
            }
            self.plans.append(row)
            return FakeResult(row=row)
        if s.startswith("SELECT * FROM prep_cutoff_plans ORDER BY"):
            return FakeResult(row=self.plans[-1] if self.plans else None)
        if s.startswith("SELECT * FROM prep_cutoff_plans WHERE code"):
            return FakeResult(row=next((r for r in self.plans if r["code"] == params[0]), None))
        raise AssertionError(f"Unhandled statement: {s[:80]}")


def ticket(code, revision, distance, spare):
    return {
        "code": code, "rail_code": f"RAIL-{revision}", "spare_code": spare,
        "revision": revision,
        "candidates": [{"spare_code": spare, "distance_sq": distance}],
    }


def seed(conn):
    conn.intakes = [
        ticket("IN-C1", "classic", 1.0, "SP-C1"),
        ticket("IN-C2", "classic", 4.0, "SP-C2"),
        ticket("IN-R1", "revised", 2.0, "SP-R1"),
        ticket("IN-R2", "revised", 9.0, "SP-R2"),
    ]


def test_full_workflow_retries_count_once_and_late_records_wait():
    conn = FakeConn()
    seed(conn)

    # IN-C1 fails first, then passes on retry: still one successful intake.
    record_attempt(conn, "IN-C1", TrialAttemptInput(code="TRY-1", succeeded=False), "operator")
    record_attempt(conn, "IN-C1", TrialAttemptInput(code="TRY-2", succeeded=True), "operator")
    # IN-C2 fails and stays failed.
    record_attempt(conn, "IN-C2", TrialAttemptInput(code="TRY-3", succeeded=False), "operator")
    # IN-R2's record arrives late, after the class opens.
    record_attempt(conn, "IN-R2", TrialAttemptInput(code="TRY-4", succeeded=True), "operator")
    conn.attempts[-1]["attempted_at"] = T0 + timedelta(hours=2)
    assert len(list_attempts(conn, "IN-C1")) == 2

    plan = freeze(conn, PrepPlanInput(code="PLAN-1", frozen_at=T0), "admin")
    outcomes = {row["code"]: row for row in plan["intake_outcomes"]}
    assert outcomes["IN-C1"]["outcome"] == "succeeded"
    assert outcomes["IN-C1"]["attempt_count"] == 2
    assert outcomes["IN-C2"]["outcome"] == "failed"
    assert outcomes["IN-R1"]["outcome"] == "unanswered"
    # The late record is invisible at freeze time: IN-R2 looks unanswered.
    assert outcomes["IN-R2"]["outcome"] == "unanswered"
    assert outcomes["IN-R2"]["attempt_count"] == 0

    # At freeze time three intakes look risky (IN-C2 failed, IN-R1/IN-R2
    # unanswered), so the widest pair breaks the two-intake budget. Two count-3
    # pairs remain (they trade which generation gives up one intake); both sit on
    # the frontier and the deterministic conservative tie-break chooses one.
    assert plan["admitted_count"] == 3
    assert plan["eligible_budget"] == 2
    admitted = {row["code"] for row in plan["admitted_intakes"]}
    assert admitted == {"IN-C1", "IN-C2", "IN-R1"} or admitted == {"IN-C1", "IN-R1", "IN-R2"}
    assert plan["lower_rate"] == 0.5
    assert plan["revision_summary"]["classic"]["total"] == 2
    assert plan["revision_summary"]["revised"]["total"] == 2
    assert plan["pareto_frontier_size"] >= 1
    # Freezing the same data again yields the identical deterministic choice.
    again = freeze(conn, PrepPlanInput(code="PLAN-1B", frozen_at=T0), "admin")
    assert again["classic_limit"] == plan["classic_limit"]
    assert again["revised_limit"] == plan["revised_limit"]

    # A later freeze sees the late record: IN-R2 becomes a success and the
    # widest pair now fits the budget, so all four intakes are prepared.
    later = freeze(conn, PrepPlanInput(code="PLAN-2", frozen_at=T0 + timedelta(hours=3)), "admin")
    later_outcomes = {row["code"]: row for row in later["intake_outcomes"]}
    assert later_outcomes["IN-R2"]["outcome"] == "succeeded"
    assert later_outcomes["IN-R2"]["attempt_count"] == 1
    assert later["admitted_count"] == 4
    assert later["classic_limit"] == 4.0
    assert later["revised_limit"] == 9.0

    assert latest_plan(conn)["code"] == "PLAN-2"
    assert plan_by_code(conn, "PLAN-1")["code"] == "PLAN-1"
    with pytest.raises(DomainError):
        plan_by_code(conn, "NOPE")


def test_freeze_without_history_is_rejected():
    conn = FakeConn()
    with pytest.raises(DomainError):
        freeze(conn, PrepPlanInput(code="PLAN-X", frozen_at=T0), "admin")


def test_trial_attempt_requires_known_intake():
    conn = FakeConn()
    with pytest.raises(DomainError):
        record_attempt(conn, "GHOST", TrialAttemptInput(code="TRY-9", succeeded=True), "operator")


def test_routes_are_mounted_in_order():
    from main import app

    paths = [getattr(route, "path", "") for route in app.routes]
    assert "/intakes/{code}/trial-attempts" in paths
    assert "/prep-plans" in paths
    assert "/prep-plans/latest" in paths
    assert "/prep-plans/{code}" in paths
    # Static /latest must be registered before the parameterised path.
    assert paths.index("/prep-plans/latest") < paths.index("/prep-plans/{code}")


def test_plan_input_budget_bounds():
    PrepPlanInput(code="PLAN-OK")
    PrepPlanInput(code="PLAN-OK", eligible_budget=0)
    with pytest.raises(Exception):
        PrepPlanInput(code="PLAN-BAD", eligible_budget=-1)
