"""conversations (title, rolling summary), an audit trail, and encrypted columns

Encrypted columns hold text. SQLite stores whatever it's given, so only Postgres needs its JSON columns changed.
Rows already there are encrypted when the app next starts, since a migration doesn't have the key.

Revision ID: 0005
Revises: 0004
Create Date: 2026-11-05 10:00:00
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: Union[str, None] = "0004"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

JSON_TO_TEXT = (("runs", "snapshot"), ("memories", "value"), ("audit_log", "reasons"))


def upgrade() -> None:
    with op.batch_alter_table("sessions") as t:
        t.add_column(sa.Column("title", sa.Text(), nullable=True))
        t.add_column(sa.Column("summary", sa.Text(), nullable=True))
        t.add_column(sa.Column("summarized_until", sa.Float(), nullable=False, server_default="0"))
    op.create_table(
        "audit_events",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("user_id", sa.String(32), nullable=False, index=True),
        sa.Column("run_id", sa.String(32), nullable=True, index=True),
        sa.Column("session_id", sa.String(64), nullable=True),
        sa.Column("event", sa.String(40), nullable=False),
        sa.Column("tool", sa.String(160), nullable=True),
        sa.Column("detail", sa.Text(), nullable=False),
        sa.Column("created_at", sa.Float(), nullable=False, index=True),
    )
    if op.get_bind().dialect.name == "postgresql":
        for table, column in JSON_TO_TEXT:
            op.alter_column(table, column, type_=sa.Text(), postgresql_using=f"{column}::text")


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        for table, column in JSON_TO_TEXT:
            op.alter_column(table, column, type_=sa.JSON(), postgresql_using=f"{column}::json")
    op.drop_table("audit_events")
    with op.batch_alter_table("sessions") as t:
        t.drop_column("summarized_until")
        t.drop_column("summary")
        t.drop_column("title")
