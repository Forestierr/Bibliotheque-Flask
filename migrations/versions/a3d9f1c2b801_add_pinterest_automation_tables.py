"""add pinterest automation tables

Revision ID: a3d9f1c2b801
Revises: d1987f16b05e
Create Date: 2026-12-10 11:30:00.000000

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "a3d9f1c2b801"
down_revision = "d1987f16b05e"
branch_labels = None
depends_on = None


def upgrade():
    existing_tables = set(sa.inspect(op.get_bind()).get_table_names())

    if "pinterest_config" not in existing_tables:
        op.create_table(
            "pinterest_config",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("account_name", sa.String(length=120), nullable=True),
            sa.Column("access_token_enc", sa.Text(), nullable=True),
            sa.Column("refresh_token_enc", sa.Text(), nullable=True),
            sa.Column("token_expires_at", sa.DateTime(), nullable=True),
            sa.Column("use_sandbox", sa.Boolean(), server_default="1", nullable=False),
            sa.Column("board_id_fr", sa.String(length=120), nullable=True),
            sa.Column("board_id_en", sa.String(length=120), nullable=True),
            sa.Column("board_id_de", sa.String(length=120), nullable=True),
            sa.Column("boards_cache_json", sa.Text(), nullable=True),
            sa.Column(
                "auto_generate_enabled",
                sa.Boolean(),
                server_default="1",
                nullable=False,
            ),
            sa.Column(
                "auto_publish_enabled", sa.Boolean(), server_default="1", nullable=False
            ),
            sa.Column(
                "publish_hour_utc", sa.Integer(), server_default="16", nullable=False
            ),
            sa.Column(
                "lead_time_hours", sa.Integer(), server_default="48", nullable=False
            ),
            sa.Column(
                "next_visual_mode",
                sa.String(length=20),
                server_default="template",
                nullable=False,
            ),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.PrimaryKeyConstraint("id"),
        )

    if "pinterest_batch" not in existing_tables:
        op.create_table(
            "pinterest_batch",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("topic", sa.String(length=255), nullable=False),
            sa.Column(
                "pillar",
                sa.String(length=80),
                server_default="ressource",
                nullable=False,
            ),
            sa.Column(
                "visual_mode",
                sa.String(length=20),
                server_default="template",
                nullable=False,
            ),
            sa.Column(
                "template_style",
                sa.String(length=40),
                server_default="editorial_card",
                nullable=False,
            ),
            sa.Column(
                "target_path", sa.String(length=255), server_default="/", nullable=False
            ),
            sa.Column("scheduled_for", sa.DateTime(), nullable=False),
            sa.Column(
                "status", sa.String(length=30), server_default="draft", nullable=False
            ),
            sa.Column("notified_for_review_at", sa.DateTime(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.PrimaryKeyConstraint("id"),
        )
        with op.batch_alter_table("pinterest_batch", schema=None) as batch_op:
            batch_op.create_index(
                batch_op.f("ix_pinterest_batch_scheduled_for"),
                ["scheduled_for"],
                unique=False,
            )

    if "pinterest_pin" not in existing_tables:
        op.create_table(
            "pinterest_pin",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("batch_id", sa.Integer(), nullable=False),
            sa.Column("lang", sa.String(length=5), nullable=False),
            sa.Column("board_id", sa.String(length=120), nullable=True),
            sa.Column("title", sa.String(length=100), nullable=False),
            sa.Column("description", sa.Text(), nullable=False),
            sa.Column("alt_text", sa.String(length=500), nullable=True),
            sa.Column("overlay_badge", sa.String(length=80), nullable=True),
            sa.Column("overlay_headline", sa.String(length=140), nullable=True),
            sa.Column("overlay_subheadline", sa.String(length=220), nullable=True),
            sa.Column("overlay_bullets_json", sa.Text(), nullable=True),
            sa.Column("image_prompt", sa.Text(), nullable=True),
            sa.Column("destination_url", sa.String(length=500), nullable=False),
            sa.Column("image_filename", sa.String(length=255), nullable=True),
            sa.Column("bg_image_filename", sa.String(length=255), nullable=True),
            sa.Column(
                "status", sa.String(length=30), server_default="draft", nullable=False
            ),
            sa.Column("pinterest_pin_id", sa.String(length=120), nullable=True),
            sa.Column("pinterest_pin_url", sa.String(length=500), nullable=True),
            sa.Column("published_at", sa.DateTime(), nullable=True),
            sa.Column("error_message", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(
                ["batch_id"], ["pinterest_batch.id"], ondelete="CASCADE"
            ),
            sa.PrimaryKeyConstraint("id"),
        )
        with op.batch_alter_table("pinterest_pin", schema=None) as batch_op:
            batch_op.create_index(
                batch_op.f("ix_pinterest_pin_batch_id"), ["batch_id"], unique=False
            )


def downgrade():
    with op.batch_alter_table("pinterest_pin", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_pinterest_pin_batch_id"))
    op.drop_table("pinterest_pin")

    with op.batch_alter_table("pinterest_batch", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_pinterest_batch_scheduled_for"))
    op.drop_table("pinterest_batch")

    op.drop_table("pinterest_config")
