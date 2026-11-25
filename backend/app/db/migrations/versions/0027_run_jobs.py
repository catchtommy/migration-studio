"""Runs queued for agent workers (app/runqueue): the run_jobs table, and where each run executes and why it is
being stopped, so the API and the workers see each other's.

Revision ID: 0027
Revises: 0026
"""

import sqlalchemy as sa
from alembic import op

import app.db.types

revision = '0027'
down_revision = '0026'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'run_jobs',
        sa.Column('id', sa.Integer(), sa.Identity(always=False), nullable=False),
        sa.Column('run_id', sa.String(length=36), nullable=False),
        sa.Column('project', sa.String(length=64), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=True),
        sa.Column('payload', app.db.types.JSONText(), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('available_at', app.db.types.UTCDateTime(), nullable=False),
        sa.Column('attempts', sa.Integer(), nullable=False),
        sa.Column('worker_id', sa.String(length=128), nullable=True),
        sa.Column('lease_expires_at', app.db.types.UTCDateTime(), nullable=True),
        sa.Column('error', app.db.types.LongText(), nullable=True),
        sa.Column('created_at', app.db.types.UTCDateTime(), nullable=False),
        sa.Column('finished_at', app.db.types.UTCDateTime(), nullable=True),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_run_jobs_run_id', 'run_jobs', ['run_id'])
    op.create_index('ix_run_jobs_status_available', 'run_jobs', ['status', 'available_at'])
    with op.batch_alter_table('runs') as batch:
        batch.add_column(sa.Column('executor', sa.String(length=128), nullable=True))
        batch.add_column(sa.Column('stop_reason', sa.String(length=500), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('runs') as batch:
        batch.drop_column('stop_reason')
        batch.drop_column('executor')
    op.drop_index('ix_run_jobs_status_available', table_name='run_jobs')
    op.drop_index('ix_run_jobs_run_id', table_name='run_jobs')
    op.drop_table('run_jobs')
