"""Register each supervised trial mount attempt; retries stay separate rows.

Statistics count distinct intakes, so a spare that fails once and passes on the
retry still counts as one successful intake rather than two orders.
"""
from pydantic import BaseModel, Field

from domain.assets import Ref
from domain.intakes import intake


class TrialAttemptInput(BaseModel):
    code: Ref
    succeeded: bool
    note: str | None = Field(default=None, max_length=200)


def record_attempt(conn, intake_code, body, actor):
    intake(conn, intake_code, lock=True)
    return conn.execute(
        "INSERT INTO fit_trial_attempts(code, intake_code, succeeded, recorded_by, note) "
        "VALUES (%s,%s,%s,%s,%s) RETURNING *",
        (body.code, intake_code, body.succeeded, actor, body.note),
    ).fetchone()


def list_attempts(conn, intake_code):
    intake(conn, intake_code)
    return conn.execute(
        "SELECT * FROM fit_trial_attempts WHERE intake_code=%s ORDER BY id",
        (intake_code,),
    ).fetchall()
