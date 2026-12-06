"""Cutoff lines for pre-class spare preparation, learned from past fitting intakes.

Two generations of trainer rails (``classic`` and ``revised``) each receive one
upper bound on the Mahalanobis squared distance recorded when the fitting intake
was opened.  Intakes sharing a revision and an identical distance are admitted as
one group, so a line is only ever placed on a distance that actually occurs.

Among the line pairs that keep the number of failed plus unanswered intakes
within a small budget, the choice first maximises how many past intakes would be
prepared, then the lower of the two per-generation admission rates.  Choices that
improve one objective without worsening the other (Pareto dominance) always win;
remaining ties are broken deterministically.
"""
from datetime import datetime, timezone

from pydantic import BaseModel, Field

from core.errors import DomainError
from domain.assets import Ref

REVISIONS = ("classic", "revised")
ELIGIBLE_BUDGET = 2
# Outcomes that consume the risk budget. A successful trial never blocks a line.
RISKY_OUTCOMES = ("failed", "unanswered")


class PrepPlanInput(BaseModel):
    code: Ref
    frozen_at: datetime | None = None
    eligible_budget: int = Field(default=ELIGIBLE_BUDGET, ge=0, le=99)


def _coerce(ts):
    """Normalise naive timestamps (psycopg may hand back tz-aware values)."""
    if ts is None:
        return None
    if ts.tzinfo is None:
        return ts.replace(tzinfo=timezone.utc)
    return ts


def outcome_for(attempts):
    """Collapse every attempt of one intake into a single counted outcome.

    Retries never duplicate the intake: one successful attempt makes the intake
    a success, attempts without any success are failures, and no attempt at all
    means the workshop never answered.
    """
    if not attempts:
        return "unanswered"
    return "succeeded" if any(attempt["succeeded"] for attempt in attempts) else "failed"


def build_rows(intakes, attempts):
    """Attach distance-at-intake time, revision and cutoff-aware trial outcome."""
    attempts_by_intake = {}
    for attempt in attempts:
        attempts_by_intake.setdefault(attempt["intake_code"], []).append(attempt)

    rows = []
    for ticket in intakes:
        candidates = ticket["candidates"]
        match = next((item for item in candidates if item["spare_code"] == ticket["spare_code"]), None)
        if match is None:
            raise DomainError(409, "Intake candidate is missing from its ranking snapshot")
        rows.append({
            "code": ticket["code"],
            "revision": ticket["revision"],
            "distance_sq": float(match["distance_sq"]),
            "attempts": attempts_by_intake.get(ticket["code"], []),
        })
    return rows


def evaluate(rows, cutoff):
    """Trial outcome for one intake using only attempts no later than the cutoff."""
    cutoff = _coerce(cutoff)
    evaluated = []
    for row in rows:
        visible = [
            attempt for attempt in row["attempts"]
            if cutoff is None or _coerce(attempt["attempted_at"]) <= cutoff
        ]
        item = dict(row)
        item["outcome"] = outcome_for(visible)
        item["visible_attempts"] = len(visible)
        evaluated.append(item)
    return evaluated


def _distance_levels(rows, revision):
    return sorted({row["distance_sq"] for row in rows if row["revision"] == revision})


def _admit(rows, limits):
    admitted = []
    for row in rows:
        line = limits.get(row["revision"])
        if line is not None and row["distance_sq"] <= line:
            admitted.append(row)
    return admitted


def _metrics(rows, admitted):
    def rate(revision):
        total = [row for row in rows if row["revision"] == revision]
        if not total:
            return None
        inside = [row for row in admitted if row["revision"] == revision]
        return len(inside) / len(total)

    classic_rate = rate("classic")
    revised_rate = rate("revised")
    known_rates = [value for value in (classic_rate, revised_rate) if value is not None]
    risky = sum(1 for row in admitted if row["outcome"] in RISKY_OUTCOMES)
    return {
        "admitted_count": len(admitted),
        "risky_count": risky,
        "classic_rate": classic_rate,
        "revised_rate": revised_rate,
        "lower_rate": min(known_rates) if known_rates else None,
    }


def plan_options(rows, budget):
    """Enumerate every feasible line pair and rank it by the workshop goals."""
    levels = {revision: [None, *_distance_levels(rows, revision)] for revision in REVISIONS}
    options = []
    for classic_line in levels["classic"]:
        for revised_line in levels["revised"]:
            limits = {"classic": classic_line, "revised": revised_line}
            admitted = _admit(rows, limits)
            metrics = _metrics(rows, admitted)
            if metrics["risky_count"] > budget:
                continue
            options.append({
                "classic_limit": classic_line,
                "revised_limit": revised_line,
                "admitted_count": metrics["admitted_count"],
                "risky_count": metrics["risky_count"],
                "classic_rate": metrics["classic_rate"],
                "revised_rate": metrics["revised_rate"],
                "lower_rate": metrics["lower_rate"],
                "admitted_codes": [row["code"] for row in admitted],
            })
    if not options:
        raise DomainError(409, "No cutoff pair stays within the failed-or-unanswered budget")

    def dominates(left, right):
        better = (left["admitted_count"] >= right["admitted_count"]
                  and (left["lower_rate"] or 0.0) >= (right["lower_rate"] or 0.0))
        strictly = (left["admitted_count"] > right["admitted_count"]
                    or (left["lower_rate"] or 0.0) > (right["lower_rate"] or 0.0))
        return better and strictly

    frontier = [
        option for option in options
        if not any(dominates(other, option) for other in options)
    ]

    def sort_key(option):
        return (
            -option["admitted_count"],
            -(option["lower_rate"] or 0.0),
            option["classic_limit"] if option["classic_limit"] is not None else float("inf"),
            option["revised_limit"] if option["revised_limit"] is not None else float("inf"),
            option["risky_count"],
        )

    frontier.sort(key=sort_key)
    options.sort(key=sort_key)
    return frontier[0], frontier, options
