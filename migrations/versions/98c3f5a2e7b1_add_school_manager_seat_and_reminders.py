"""add school manager seat flag, class_label and reminder flags

Revision ID: 98c3f5a2e7b1
Revises: 97b2e4c1d5a0
Create Date: 2026-12-29 13:50:00.000000

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "98c3f5a2e7b1"
down_revision = "97b2e4c1d5a0"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_tables = set(inspector.get_table_names())

    if "school" in existing_tables:
        school_cols = {c["name"] for c in inspector.get_columns("school")}
        with op.batch_alter_table("school", schema=None) as batch_op:
            if "grace_reminder_sent" not in school_cols:
                batch_op.add_column(
                    sa.Column(
                        "grace_reminder_sent",
                        sa.Boolean(),
                        server_default="0",
                        nullable=False,
                    )
                )
            if "renewal_reminder_sent" not in school_cols:
                batch_op.add_column(
                    sa.Column(
                        "renewal_reminder_sent",
                        sa.Boolean(),
                        server_default="0",
                        nullable=False,
                    )
                )

    if "school_member" in existing_tables:
        member_cols = {c["name"] for c in inspector.get_columns("school_member")}
        with op.batch_alter_table("school_member", schema=None) as batch_op:
            if "occupies_seat" not in member_cols:
                batch_op.add_column(
                    sa.Column(
                        "occupies_seat",
                        sa.Boolean(),
                        server_default="1",
                        nullable=False,
                    )
                )
            if "class_label" not in member_cols:
                batch_op.add_column(
                    sa.Column("class_label", sa.String(length=80), nullable=True)
                )


def downgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_tables = set(inspector.get_table_names())

    if "school_member" in existing_tables:
        member_cols = {c["name"] for c in inspector.get_columns("school_member")}
        with op.batch_alter_table("school_member", schema=None) as batch_op:
            if "class_label" in member_cols:
                batch_op.drop_column("class_label")
            if "occupies_seat" in member_cols:
                batch_op.drop_column("occupies_seat")

    if "school" in existing_tables:
        school_cols = {c["name"] for c in inspector.get_columns("school")}
        with op.batch_alter_table("school", schema=None) as batch_op:
            if "renewal_reminder_sent" in school_cols:
                batch_op.drop_column("renewal_reminder_sent")
            if "grace_reminder_sent" in school_cols:
                batch_op.drop_column("grace_reminder_sent")
