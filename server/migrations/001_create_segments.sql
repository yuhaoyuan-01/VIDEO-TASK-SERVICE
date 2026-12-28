CREATE TABLE IF NOT EXISTS segments (
    id BIGSERIAL PRIMARY KEY,
    task_id VARCHAR(64) NOT NULL,
    video_id VARCHAR(255) NOT NULL,
    chunk_index INTEGER NOT NULL,
    start_sec DOUBLE PRECISION NOT NULL,
    end_sec DOUBLE PRECISION NOT NULL,
    transcript TEXT NOT NULL,
    model_name VARCHAR(128) NOT NULL,
    language VARCHAR(16),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT segments_time_order CHECK (
        start_sec >= 0 AND end_sec >= start_sec
    ),
    CONSTRAINT segments_task_span_key UNIQUE (task_id, start_sec, end_sec)
);

CREATE INDEX IF NOT EXISTS idx_segments_task_id
    ON segments (task_id);

CREATE INDEX IF NOT EXISTS idx_segments_video_id_start
    ON segments (video_id, start_sec);
