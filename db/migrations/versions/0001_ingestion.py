"""Chunks (pgvector + tsvector) and the ingestion job queue."""

from alembic import op

revision = "0001"
down_revision = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.execute("""
        CREATE TABLE chunks (
            collection  text NOT NULL,
            doc_id      text NOT NULL,
            chunk_hash  text NOT NULL,
            ordinal     integer NOT NULL,
            text        text NOT NULL,
            parent_text text,
            metadata    jsonb NOT NULL DEFAULT '{}',
            embedding   vector(1024) NOT NULL,
            -- keyword side of hybrid search (slice 2); kept in sync by Postgres itself
            tsv tsvector GENERATED ALWAYS AS (to_tsvector('english', text)) STORED,
            PRIMARY KEY (collection, doc_id, chunk_hash)
        )
    """)
    op.execute(
        "CREATE INDEX chunks_embedding_hnsw ON chunks USING hnsw (embedding vector_cosine_ops)"
    )
    op.execute("CREATE INDEX chunks_tsv_gin ON chunks USING gin (tsv)")
    op.execute("CREATE INDEX chunks_domain ON chunks (collection, (metadata->>'domain'))")
    op.execute("""
        CREATE TABLE jobs (
            id         bigserial PRIMARY KEY,
            queue      text NOT NULL,
            payload    jsonb NOT NULL,
            status     text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'running')),
            attempts   integer NOT NULL DEFAULT 0,
            locked_at  timestamptz,
            created_at timestamptz NOT NULL DEFAULT now()
        )
    """)
    op.execute("CREATE INDEX jobs_ready ON jobs (queue, id)")


def downgrade() -> None:
    op.execute("DROP TABLE jobs")
    op.execute("DROP TABLE chunks")
