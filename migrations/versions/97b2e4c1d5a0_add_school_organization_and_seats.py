"""add school organization, seats, invitations and library transfer log

Revision ID: 97b2e4c1d5a0
Revises: a3d9f1c2b801
Create Date: 2026-12-29 12:55:00.000000

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "97b2e4c1d5a0"
down_revision = "a3d9f1c2b801"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_tables = set(inspector.get_table_names())

    if "school" not in existing_tables:
        op.create_table(
            "school",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("name", sa.String(length=255), nullable=False),
            sa.Column("city", sa.String(length=120), nullable=True),
            sa.Column(
                "country", sa.String(length=10), server_default="FR", nullable=False
            ),
            sa.Column("address", sa.Text(), nullable=True),
            sa.Column("billing_email", sa.String(length=120), nullable=True),
            sa.Column("siret_or_tax_id", sa.String(length=50), nullable=True),
            sa.Column("max_seats", sa.Integer(), server_default="5", nullable=False),
            sa.Column("subscription_expires_at", sa.DateTime(), nullable=True),
            sa.Column("stripe_customer_id", sa.String(length=120), nullable=True),
            sa.Column("stripe_subscription_id", sa.String(length=120), nullable=True),
            sa.Column(
                "status", sa.String(length=30), server_default="active", nullable=False
            ),
            sa.Column("created_by_user_id", sa.Integer(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(
                ["created_by_user_id"], ["user.id"], ondelete="SET NULL"
            ),
            sa.PrimaryKeyConstraint("id"),
        )
        with op.batch_alter_table("school", schema=None) as batch_op:
            batch_op.create_index(
                batch_op.f("ix_school_stripe_customer_id"),
                ["stripe_customer_id"],
                unique=False,
            )
            batch_op.create_index(
                batch_op.f("ix_school_stripe_subscription_id"),
                ["stripe_subscription_id"],
                unique=False,
            )

    if "school_member" not in existing_tables:
        op.create_table(
            "school_member",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("school_id", sa.Integer(), nullable=False),
            sa.Column("user_id", sa.Integer(), nullable=False),
            sa.Column(
                "role", sa.String(length=20), server_default="teacher", nullable=False
            ),
            sa.Column("joined_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(["school_id"], ["school.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["user_id"], ["user.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint(
                "school_id", "user_id", name="uq_school_member_school_user"
            ),
        )
        with op.batch_alter_table("school_member", schema=None) as batch_op:
            batch_op.create_index(
                batch_op.f("ix_school_member_school_id"), ["school_id"], unique=False
            )
            batch_op.create_index(
                batch_op.f("ix_school_member_user_id"), ["user_id"], unique=False
            )

    if "school_invitation" not in existing_tables:
        op.create_table(
            "school_invitation",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("school_id", sa.Integer(), nullable=False),
            sa.Column("email", sa.String(length=120), nullable=False),
            sa.Column("token", sa.String(length=255), nullable=False),
            sa.Column(
                "role", sa.String(length=20), server_default="teacher", nullable=False
            ),
            sa.Column("invited_by_user_id", sa.Integer(), nullable=True),
            sa.Column("expires_at", sa.DateTime(), nullable=False),
            sa.Column("accepted_at", sa.DateTime(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(["school_id"], ["school.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(
                ["invited_by_user_id"], ["user.id"], ondelete="SET NULL"
            ),
            sa.PrimaryKeyConstraint("id"),
        )
        with op.batch_alter_table("school_invitation", schema=None) as batch_op:
            batch_op.create_index(
                batch_op.f("ix_school_invitation_email"), ["email"], unique=False
            )
            batch_op.create_index(
                batch_op.f("ix_school_invitation_school_id"),
                ["school_id"],
                unique=False,
            )
            batch_op.create_index(
                batch_op.f("ix_school_invitation_token"), ["token"], unique=True
            )

    if "library_transfer_log" not in existing_tables:
        op.create_table(
            "library_transfer_log",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("school_id", sa.Integer(), nullable=False),
            sa.Column("from_user_id", sa.Integer(), nullable=True),
            sa.Column("to_user_id", sa.Integer(), nullable=True),
            sa.Column("performed_by_user_id", sa.Integer(), nullable=True),
            sa.Column("from_user_email", sa.String(length=120), nullable=False),
            sa.Column("to_user_email", sa.String(length=120), nullable=False),
            sa.Column("books_transferred", sa.Integer(), nullable=False),
            sa.Column("tags_transferred", sa.Integer(), nullable=False),
            sa.Column("note", sa.String(length=255), nullable=True),
            sa.Column("transferred_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(["school_id"], ["school.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["from_user_id"], ["user.id"], ondelete="SET NULL"),
            sa.ForeignKeyConstraint(["to_user_id"], ["user.id"], ondelete="SET NULL"),
            sa.ForeignKeyConstraint(
                ["performed_by_user_id"], ["user.id"], ondelete="SET NULL"
            ),
            sa.PrimaryKeyConstraint("id"),
        )
        with op.batch_alter_table("library_transfer_log", schema=None) as batch_op:
            batch_op.create_index(
                batch_op.f("ix_library_transfer_log_school_id"),
                ["school_id"],
                unique=False,
            )

    # Extension de school_invoice pour lier aux établissements et supporter les licences multi-classes
    if "school_invoice" in existing_tables:
        inv_cols = {c["name"] for c in inspector.get_columns("school_invoice")}
        with op.batch_alter_table("school_invoice", schema=None) as batch_op:
            if "school_id" not in inv_cols:
                batch_op.add_column(sa.Column("school_id", sa.Integer(), nullable=True))
                batch_op.create_foreign_key(
                    "fk_school_invoice_school_id",
                    "school",
                    ["school_id"],
                    ["id"],
                    ondelete="SET NULL",
                )
                batch_op.create_index(
                    batch_op.f("ix_school_invoice_school_id"),
                    ["school_id"],
                    unique=False,
                )
            if "seats" not in inv_cols:
                batch_op.add_column(
                    sa.Column("seats", sa.Integer(), server_default="1", nullable=False)
                )


def downgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_tables = set(inspector.get_table_names())

    if "school_invoice" in existing_tables:
        inv_cols = {c["name"] for c in inspector.get_columns("school_invoice")}
        with op.batch_alter_table("school_invoice", schema=None) as batch_op:
            if "seats" in inv_cols:
                batch_op.drop_column("seats")
            if "school_id" in inv_cols:
                batch_op.drop_index(batch_op.f("ix_school_invoice_school_id"))
                batch_op.drop_constraint(
                    "fk_school_invoice_school_id", type_="foreignkey"
                )
                batch_op.drop_column("school_id")

    if "library_transfer_log" in existing_tables:
        with op.batch_alter_table("library_transfer_log", schema=None) as batch_op:
            batch_op.drop_index(batch_op.f("ix_library_transfer_log_school_id"))
        op.drop_table("library_transfer_log")

    if "school_invitation" in existing_tables:
        with op.batch_alter_table("school_invitation", schema=None) as batch_op:
            batch_op.drop_index(batch_op.f("ix_school_invitation_token"))
            batch_op.drop_index(batch_op.f("ix_school_invitation_school_id"))
            batch_op.drop_index(batch_op.f("ix_school_invitation_email"))
        op.drop_table("school_invitation")

    if "school_member" in existing_tables:
        with op.batch_alter_table("school_member", schema=None) as batch_op:
            batch_op.drop_index(batch_op.f("ix_school_member_user_id"))
            batch_op.drop_index(batch_op.f("ix_school_member_school_id"))
        op.drop_table("school_member")

    if "school" in existing_tables:
        with op.batch_alter_table("school", schema=None) as batch_op:
            batch_op.drop_index(batch_op.f("ix_school_stripe_subscription_id"))
            batch_op.drop_index(batch_op.f("ix_school_stripe_customer_id"))
        op.drop_table("school")
