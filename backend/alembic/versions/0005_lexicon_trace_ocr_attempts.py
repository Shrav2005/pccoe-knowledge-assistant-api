"""Corpus lexicon for spelling correction, per-question diagnostic traces, OCR attempt tracking.

Revision ID: 0005
Revises: 0004
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "lexicon",
        sa.Column("word", sa.String(80), primary_key=True),
        sa.Column("ndoc", sa.Integer, nullable=False, server_default="0"),
    )
    op.execute("CREATE INDEX ix_lexicon_word_trgm ON lexicon USING gin (word gin_trgm_ops)")
    op.add_column("query_logs", sa.Column("trace", postgresql.JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")))
    op.add_column("document_units", sa.Column("error", sa.Text, nullable=True))
    op.add_column("document_units", sa.Column("attempts", sa.Integer, nullable=False, server_default="0"))


def downgrade() -> None:
    op.drop_column("document_units", "attempts")
    op.drop_column("document_units", "error")
    op.drop_column("query_logs", "trace")
    op.execute("DROP INDEX IF EXISTS ix_lexicon_word_trgm")
    op.drop_table("lexicon")
