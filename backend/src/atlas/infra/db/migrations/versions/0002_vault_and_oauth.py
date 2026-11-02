"""user vault: credential status, expiry and refresh tokens; OAuth sign-in states and providers

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-01 10:00:00
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: Union[str, None] = "0001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("connections") as t:
        t.add_column(sa.Column("label", sa.String(length=100), nullable=False, server_default=""))
        t.add_column(sa.Column("refresh_enc", sa.Text(), nullable=False, server_default=""))
        t.add_column(sa.Column("expires_at", sa.Float(), nullable=True))
        t.add_column(sa.Column("scopes", sa.Text(), nullable=False, server_default=""))
        t.add_column(sa.Column("status", sa.String(length=16), nullable=False, server_default="active"))
        t.add_column(sa.Column("last_error", sa.Text(), nullable=False, server_default=""))
        t.add_column(sa.Column("last_used_at", sa.Float(), nullable=True))
        t.add_column(sa.Column("updated_at", sa.Float(), nullable=False, server_default="0"))
    op.create_table(
        "oauth_states",
        sa.Column("state", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.String(length=32), nullable=False),
        sa.Column("auth_ref", sa.String(length=100), nullable=False),
        sa.Column("verifier", sa.String(length=128), nullable=False),
        sa.Column("scopes", sa.Text(), nullable=False),
        sa.Column("created_at", sa.Float(), nullable=False),
        sa.Column("used", sa.Boolean(), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("state"),
    )
    op.create_index("ix_oauth_states_user_id", "oauth_states", ["user_id"])
    op.create_table(
        "oauth_providers",
        sa.Column("auth_ref", sa.String(length=100), nullable=False),
        sa.Column("display_name", sa.String(length=100), nullable=False),
        sa.Column("authorize_url", sa.Text(), nullable=False),
        sa.Column("token_url", sa.Text(), nullable=False),
        sa.Column("refresh_url", sa.Text(), nullable=False),
        sa.Column("scopes", sa.Text(), nullable=False),
        sa.Column("client_id", sa.String(length=300), nullable=False),
        sa.Column("client_secret_enc", sa.Text(), nullable=False),
        sa.Column("extra", sa.JSON(), nullable=False),
        sa.Column("updated_at", sa.Float(), nullable=False),
        sa.PrimaryKeyConstraint("auth_ref"),
    )


def downgrade() -> None:
    op.drop_table("oauth_providers")
    op.drop_index("ix_oauth_states_user_id", table_name="oauth_states")
    op.drop_table("oauth_states")
    with op.batch_alter_table("connections") as t:
        for col in ("updated_at", "last_used_at", "last_error", "status", "scopes", "expires_at", "refresh_enc", "label"):
            t.drop_column(col)
