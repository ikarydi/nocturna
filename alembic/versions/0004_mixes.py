"""long-play mixes: release kind, crossfade length, ordered mix tracks

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-28
"""
import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("releases") as batch:
        batch.add_column(sa.Column("kind", sa.String(10), nullable=False, server_default="track"))
        batch.add_column(sa.Column("mix_crossfade_s", sa.Float(), nullable=True))
    op.create_table(
        "mix_tracks",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("mix_id", sa.Integer(), sa.ForeignKey("releases.id", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("track_id", sa.Integer(), sa.ForeignKey("releases.id", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
    )
    op.create_index("ix_mix_tracks_mix_id", "mix_tracks", ["mix_id"])
    op.create_index("ix_mix_tracks_track_id", "mix_tracks", ["track_id"])


def downgrade() -> None:
    op.drop_index("ix_mix_tracks_track_id", "mix_tracks")
    op.drop_index("ix_mix_tracks_mix_id", "mix_tracks")
    op.drop_table("mix_tracks")
    with op.batch_alter_table("releases") as batch:
        batch.drop_column("mix_crossfade_s")
        batch.drop_column("kind")
