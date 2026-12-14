"""Answer cache and corpus version. Every statement that writes to `chunks`, from any process, bumps
the version, and cached answers are scoped to it: ingestion invalidates without telling the cache.
"""

from alembic import op

revision = "0004"
down_revision = "0003"


def upgrade() -> None:
    op.execute("""
        CREATE TABLE corpus_version (
            single  boolean PRIMARY KEY DEFAULT true CHECK (single),
            version bigint NOT NULL
        )
    """)
    op.execute("INSERT INTO corpus_version (version) VALUES (0)")
    op.execute("""
        CREATE FUNCTION bump_corpus_version() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            UPDATE corpus_version SET version = version + 1;
            RETURN NULL;
        END $$
    """)
    op.execute("""
        CREATE TRIGGER chunks_bump_corpus_version
        AFTER INSERT OR UPDATE OR DELETE OR TRUNCATE ON chunks
        FOR EACH STATEMENT EXECUTE FUNCTION bump_corpus_version()
    """)
    op.execute("""
        CREATE TABLE answer_cache (
            scope      text NOT NULL,
            key        text NOT NULL,
            embedding  vector,
            entry      jsonb NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (scope, key)
        )
    """)
    op.execute("CREATE INDEX answer_cache_by_time ON answer_cache (created_at)")


def downgrade() -> None:
    op.execute("DROP TABLE answer_cache")
    op.execute("DROP TRIGGER chunks_bump_corpus_version ON chunks")
    op.execute("DROP FUNCTION bump_corpus_version")
    op.execute("DROP TABLE corpus_version")
