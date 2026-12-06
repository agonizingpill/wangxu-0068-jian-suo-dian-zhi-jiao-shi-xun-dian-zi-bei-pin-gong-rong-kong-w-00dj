"""Freeze the two cutoff lines and the trial calculation at class opening."""
from psycopg.types.json import Jsonb

from core.errors import DomainError
from domain.prep_planning import (
    PrepPlanInput,
    REVISIONS,
    _coerce,
    build_rows,
    evaluate,
    plan_options,
)


def _load_history(conn):
    """Past intakes joined with the immutable ranking snapshot they were filed on."""
    intakes = conn.execute(
        "SELECT i.code, i.rail_code, i.spare_code, r.revision, e.candidates "
        "FROM fitting_intakes i "
        "JOIN trainer_rails r ON r.code = i.rail_code "
        "JOIN rail_estimates e ON e.id = i.estimate_id AND e.rail_code = i.rail_code "
        "ORDER BY i.code"
    ).fetchall()
    attempts = conn.execute(
        "SELECT code, intake_code, succeeded, recorded_by, attempted_at "
        "FROM fit_trial_attempts ORDER BY intake_code, id"
    ).fetchall()
    return intakes, attempts


def _outcome_summary(rows):
    summary = {revision: {"total": 0, "admitted": 0} for revision in REVISIONS}
    for row in rows:
        summary[row["revision"]]["total"] += 1
        if row["admitted"]:
            summary[row["revision"]]["admitted"] += 1
    return summary


def freeze(conn, body: PrepPlanInput, actor):
    frozen_at = body.frozen_at or conn.execute("SELECT now() AS now").fetchone()["now"]
    frozen_at = _coerce(frozen_at)

    intakes, attempts = _load_history(conn)
    if not intakes:
        raise DomainError(409, "No past fitting intakes are available to draw the lines")

    rows = evaluate(build_rows(intakes, attempts), frozen_at)
    best, frontier, ranked = plan_options(rows, body.eligible_budget)
    limits = {"classic": best["classic_limit"], "revised": best["revised_limit"]}

    admitted_codes = set(best["admitted_codes"])
    outcome_rows = []
    for row in sorted(rows, key=lambda item: (item["revision"], item["distance_sq"], item["code"])):
        outcome_rows.append({
            "code": row["code"],
            "revision": row["revision"],
            "distance_sq": row["distance_sq"],
            "outcome": row["outcome"],
            "attempt_count": row["visible_attempts"],
            "admitted": row["code"] in admitted_codes,
        })

    admitted_detail = [row for row in outcome_rows if row["admitted"]]
    summary = _outcome_summary(outcome_rows)
    compact_ranked = [
        {key: option[key] for key in (
            "classic_limit", "revised_limit", "admitted_count", "risky_count",
            "classic_rate", "revised_rate", "lower_rate",
        )}
        for option in ranked
    ]

    record = conn.execute(
        "INSERT INTO prep_cutoff_plans(code, frozen_at, classic_limit, revised_limit, "
        "eligible_budget, admitted_count, classic_rate, revised_rate, lower_rate, "
        "ranked_options, admitted_intakes, intake_outcomes, created_by) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *",
        (
            body.code, frozen_at, best["classic_limit"], best["revised_limit"],
            body.eligible_budget, best["admitted_count"], best["classic_rate"],
            best["revised_rate"], best["lower_rate"], Jsonb(compact_ranked),
            Jsonb(admitted_detail), Jsonb(outcome_rows), actor,
        ),
    ).fetchone()
    record["revision_summary"] = summary
    record["pareto_frontier_size"] = len(frontier)
    return record


def latest_plan(conn):
    row = conn.execute(
        "SELECT * FROM prep_cutoff_plans ORDER BY frozen_at DESC, id DESC LIMIT 1"
    ).fetchone()
    if row is None:
        raise DomainError(404, "No cutoff plan has been frozen yet")
    return row


def plan_by_code(conn, code):
    row = conn.execute("SELECT * FROM prep_cutoff_plans WHERE code=%s", (code,)).fetchone()
    if row is None:
        raise DomainError(404, "Cutoff plan not found")
    return row
