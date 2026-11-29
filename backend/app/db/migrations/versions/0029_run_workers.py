"""The agent workers that are running, each refreshing its row every heartbeat (app/worker.py).

Revision ID: 0029
Revises: 0028
"""

import sqlalchemy as sa
from alembic import op

import app.db.types

revision = '0029'
down_revision = '0028'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'run_workers',
        sa.Column('worker_id', sa.String(length=128), nullable=False),
        sa.Column('slots', sa.Integer(), nullable=False),
        sa.Column('busy', sa.Integer(), nullable=False),
        sa.Column('started_at', app.db.types.UTCDateTime(), nullable=False),
        sa.Column('last_seen', app.db.types.UTCDateTime(), nullable=False),
        sa.PrimaryKeyConstraint('worker_id'),
    )


def downgrade() -> None:
    op.drop_table('run_workers')
