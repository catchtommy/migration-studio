"""Monolith files held by runs that will change them (app/reservations.py), and what a run's next code step waits for.

Revision ID: 0028
Revises: 0027
"""

import sqlalchemy as sa
from alembic import op

import app.db.types

revision = '0028'
down_revision = '0027'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'file_reservations',
        sa.Column('id', sa.Integer(), sa.Identity(always=False), nullable=False),
        sa.Column('project', sa.String(length=64), nullable=False),
        sa.Column('run_id', sa.String(length=36), nullable=False),
        sa.Column('repository', sa.String(length=512), nullable=False),
        sa.Column('path', sa.String(length=1000), nullable=False),
        sa.Column('reason', sa.String(length=255), nullable=False),
        sa.Column('reserved_at', app.db.types.UTCDateTime(), nullable=False),
        sa.Column('released_at', app.db.types.UTCDateTime(), nullable=True),
        sa.Column('released_why', sa.String(length=255), nullable=True),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_file_reservations_run_id', 'file_reservations', ['run_id'])
    op.create_index('ix_file_reservations_project_released', 'file_reservations', ['project', 'released_at'])
    with op.batch_alter_table('runs') as batch:
        batch.add_column(sa.Column('waiting_on', app.db.types.JSONText(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('runs') as batch:
        batch.drop_column('waiting_on')
    op.drop_index('ix_file_reservations_project_released', table_name='file_reservations')
    op.drop_index('ix_file_reservations_run_id', table_name='file_reservations')
    op.drop_table('file_reservations')
