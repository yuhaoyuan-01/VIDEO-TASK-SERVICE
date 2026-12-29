CREATE EXTENSION IF NOT EXISTS vector;

ALTER TABLE segments
    ADD COLUMN IF NOT EXISTS embedding vector(384);

ALTER TABLE segments
    ADD COLUMN IF NOT EXISTS search_vector tsvector
    GENERATED ALWAYS AS (to_tsvector('english', coalesce(transcript, ''))) STORED;

CREATE INDEX IF NOT EXISTS idx_segments_embedding_hnsw
    ON segments USING hnsw (embedding vector_cosine_ops);

CREATE INDEX IF NOT EXISTS idx_segments_search_vector_gin
    ON segments USING gin (search_vector);
