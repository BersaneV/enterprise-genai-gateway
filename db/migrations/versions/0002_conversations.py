"""Conversation history (one row per message, with the prompt version that produced it)."""

from alembic import op

revision = "0002"
down_revision = "0001"


def upgrade() -> None:
    op.execute("""
        CREATE TABLE conversation_messages (
            id              bigserial PRIMARY KEY,
            conversation_id text NOT NULL,
            role            text NOT NULL CHECK (role IN ('user', 'assistant')),
            content         text NOT NULL,
            prompt          text,
            created_at      timestamptz NOT NULL DEFAULT now()
        )
    """)
    op.execute(
        "CREATE INDEX conversation_messages_by_id ON conversation_messages (conversation_id, id)"
    )


def downgrade() -> None:
    op.execute("DROP TABLE conversation_messages")
