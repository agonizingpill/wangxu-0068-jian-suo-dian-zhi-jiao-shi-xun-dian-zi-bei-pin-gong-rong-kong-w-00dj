"""Expose trial mount attempts and the frozen pre-class cutoff plan."""
from fastapi import APIRouter, Depends

from core.access import allow
from core.db import transaction
from domain.prep_planning import PrepPlanInput
from domain.prep_plans import freeze, latest_plan, plan_by_code
from domain.trial_attempts import TrialAttemptInput, list_attempts, record_attempt

router = APIRouter(tags=["Pre-class preparation"])


@router.post("/intakes/{code}/trial-attempts", status_code=201)
def register_trial(code: str, body: TrialAttemptInput, actor=Depends(allow("operator", "admin"))):
    with transaction() as conn:
        return record_attempt(conn, code, body, actor["username"])


@router.get("/intakes/{code}/trial-attempts")
def trials(code: str, _actor=Depends(allow())):
    with transaction() as conn:
        return list_attempts(conn, code)


@router.post("/prep-plans", status_code=201)
def open_class(body: PrepPlanInput, actor=Depends(allow("admin", "operator"))):
    with transaction() as conn:
        return freeze(conn, body, actor["username"])


@router.get("/prep-plans/latest")
def current_plan(_actor=Depends(allow())):
    with transaction() as conn:
        return latest_plan(conn)


@router.get("/prep-plans/{code}")
def plan(code: str, _actor=Depends(allow())):
    with transaction() as conn:
        return plan_by_code(conn, code)
