ALTER TABLE recommendation
    ADD COLUMN IF NOT EXISTS experiment_replay_count INTEGER NOT NULL DEFAULT 0;

ALTER TABLE recommendation
    ADD COLUMN IF NOT EXISTS workload_protocol VARCHAR(8);

ALTER TABLE recommendation
    ADD COLUMN IF NOT EXISTS workload_parallel_streams INTEGER;

ALTER TABLE recommendation
    ADD COLUMN IF NOT EXISTS workload_window_size VARCHAR(8);
