ALTER TABLE recommendation
    ADD COLUMN IF NOT EXISTS control_mode VARCHAR(40);

ALTER TABLE recommendation
    ADD COLUMN IF NOT EXISTS measured_utilization DOUBLE PRECISION;

ALTER TABLE recommendation
    ALTER COLUMN predicted_utilization DROP NOT NULL;

ALTER TABLE recommendation
    ALTER COLUMN congestion_risk DROP NOT NULL;

ALTER TABLE recommendation
    ALTER COLUMN confidence DROP NOT NULL;

ALTER TABLE recommendation_candidate
    ADD COLUMN IF NOT EXISTS simulated BOOLEAN NOT NULL DEFAULT TRUE;

ALTER TABLE recommendation_candidate
    ALTER COLUMN confidence DROP NOT NULL;
