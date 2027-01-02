"""Bind idempotency keys to media assets for retry-safe uploads.

Revision ID: 0002_media_idempotency_key
Revises: 0001_initial
Create Date: 2026-12-29
"""
from alembic import op
import sqlalchemy as sa

revision = "0002_media_idempotency_key"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("media_assets", sa.Column("idempotency_key", sa.String(128), nullable=True))
    op.create_unique_constraint(
        "uq_media_assets_idempotency_key", "media_assets", ["idempotency_key"]
    )


def downgrade() -> None:
    op.drop_constraint("uq_media_assets_idempotency_key", "media_assets", type_="unique")
    op.drop_column("media_assets", "idempotency_key")
