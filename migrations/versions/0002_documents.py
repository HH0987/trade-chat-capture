"""source documents and searchable chunks (pgvector on Postgres)

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-08
"""

import sqlalchemy as sa
from alembic import op

from tradechat.documents import Embedding

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    pg = op.get_bind().dialect.name == "postgresql"
    if pg:
        # RDS and Aurora Postgres ship pgvector; the migration role needs rds_superuser to enable it once.
        op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.create_table(
        "documents",
        sa.Column("doc_id", sa.String(length=60), nullable=False),
        sa.Column("kind", sa.String(length=20), nullable=False),
        sa.Column("trade_date", sa.String(length=10), nullable=False),
        sa.Column("our_trader", sa.String(length=40), nullable=False),
        sa.Column("counterparty", sa.String(length=10), nullable=True),
        sa.Column("messages", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("doc_id"),
    )
    op.create_table(
        "document_chunks",
        sa.Column("chunk_id", sa.String(length=80), nullable=False),
        sa.Column("doc_id", sa.String(length=60), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("embedding", Embedding(), nullable=True),
        sa.Column("embed_model", sa.String(length=80), nullable=True),
        sa.ForeignKeyConstraint(["doc_id"], ["documents.doc_id"]),
        sa.PrimaryKeyConstraint("chunk_id"),
    )
    op.create_index("ix_document_chunks_doc_id", "document_chunks", ["doc_id"], unique=False)
    if pg:
        op.execute(
            "CREATE INDEX ix_chunks_embedding_hnsw ON document_chunks USING hnsw (embedding vector_cosine_ops)"
        )
        op.execute("CREATE INDEX ix_chunks_fts ON document_chunks USING gin (to_tsvector('english', text))")


def downgrade() -> None:
    op.drop_table("document_chunks")
    op.drop_table("documents")
