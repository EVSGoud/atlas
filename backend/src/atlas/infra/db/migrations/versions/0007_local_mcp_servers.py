"""MCP servers that are programs on this computer: their command and (encrypted) environment

Revision ID: 0007
Revises: 0006
Create Date: 2026-11-28 12:00:00
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: Union[str, None] = "0006"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("mcp_servers") as t:
        t.add_column(sa.Column("command", sa.JSON(), nullable=True))
        t.add_column(sa.Column("env_enc", sa.Text(), nullable=False, server_default=""))


def downgrade() -> None:
    with op.batch_alter_table("mcp_servers") as t:
        t.drop_column("env_enc")
        t.drop_column("command")
