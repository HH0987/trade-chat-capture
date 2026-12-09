"""topic tags on conversations, which have been checked, and our company on threads

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-09
"""

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Kept so a stored thread can be rebuilt exactly as the model saw it (for tagging later).
    with op.batch_alter_table("documents") as batch:
        batch.add_column(sa.Column("our_company", sa.String(length=80), nullable=True))
    op.create_table(
        "document_tags",
        sa.Column("doc_id", sa.String(length=60), nullable=False),
        sa.Column("topic", sa.String(length=30), nullable=False),
        sa.Column("quote", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(["doc_id"], ["documents.doc_id"]),
        sa.PrimaryKeyConstraint("doc_id", "topic"),
    )
    op.create_index("ix_document_tags_topic", "document_tags", ["topic"], unique=False)
    op.create_table(
        "document_tag_runs",
        sa.Column("doc_id", sa.String(length=60), nullable=False),
        sa.Column("tagger", sa.String(length=80), nullable=False),
        sa.Column("tagged_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["doc_id"], ["documents.doc_id"]),
        sa.PrimaryKeyConstraint("doc_id"),
    )


def downgrade() -> None:
    op.drop_table("document_tag_runs")
    op.drop_table("document_tags")
    with op.batch_alter_table("documents") as batch:
        batch.drop_column("our_company")
