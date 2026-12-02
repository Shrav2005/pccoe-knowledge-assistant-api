"""Remove zero-width characters from already-indexed text (they split words and break full-text search).

Revision ID: 0004
Revises: 0003
"""
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

CHARS = "'[' || chr(8203) || chr(8204) || chr(8205) || chr(8288) || chr(65279) || chr(173) || chr(6158) || ']'"


def upgrade() -> None:
    op.execute(f"""
        UPDATE chunks SET
            content = regexp_replace(content, {CHARS}, '', 'g'),
            heading = regexp_replace(heading, {CHARS}, '', 'g'),
            title = regexp_replace(title, {CHARS}, '', 'g'),
            content_hash = encode(sha256(convert_to(regexp_replace(content, {CHARS}, '', 'g'), 'UTF8')), 'hex'),
            embedding_status = CASE WHEN embedding_status = 'done' THEN 'pending' ELSE embedding_status END
        WHERE content ~ ({CHARS}) OR heading ~ ({CHARS}) OR title ~ ({CHARS})
    """)
    op.execute(f"UPDATE document_units SET text = regexp_replace(text, {CHARS}, '', 'g'), "
               f"blocks = regexp_replace(blocks::text, {CHARS}, '', 'g')::jsonb WHERE text ~ ({CHARS})")
    op.execute(f"UPDATE documents SET title = regexp_replace(title, {CHARS}, '', 'g') WHERE title ~ ({CHARS})")
    op.execute("UPDATE settings SET value = (value::int + 1)::text WHERE key = 'kb_version'")


def downgrade() -> None:
    pass  # cleaning is not reversible (and never needs to be)
