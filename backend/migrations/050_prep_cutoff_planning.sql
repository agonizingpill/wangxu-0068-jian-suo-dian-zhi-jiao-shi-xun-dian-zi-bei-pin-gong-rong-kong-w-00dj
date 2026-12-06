CREATE TABLE fit_trial_attempts (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    code text NOT NULL UNIQUE,
    intake_code text NOT NULL REFERENCES fitting_intakes(code),
    succeeded boolean NOT NULL,
    recorded_by text NOT NULL REFERENCES users(username),
    note text,
    attempted_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX fit_trial_attempts_intake ON fit_trial_attempts(intake_code, attempted_at);

CREATE TABLE prep_cutoff_plans (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    code text NOT NULL UNIQUE,
    frozen_at timestamptz NOT NULL,
    classic_limit float,
    revised_limit float,
    eligible_budget int NOT NULL CHECK (eligible_budget >= 0),
    admitted_count int NOT NULL,
    classic_rate float,
    revised_rate float,
    lower_rate float,
    ranked_options jsonb NOT NULL,
    admitted_intakes jsonb NOT NULL,
    intake_outcomes jsonb NOT NULL,
    created_by text NOT NULL REFERENCES users(username),
    created_at timestamptz NOT NULL DEFAULT now()
);
