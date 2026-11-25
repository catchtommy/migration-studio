"""What the project's code graph last said about its domains and features (app/code_graph.py).

Revision ID: 0026
Revises: 0025
"""

import sqlalchemy as sa
from alembic import op

import app.db.types

revision = '0026'
down_revision = '0025'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'code_graph_state',
        sa.Column('project', sa.String(length=64), nullable=False),
        sa.Column('provider', sa.String(length=32), nullable=False),
        sa.Column('report', app.db.types.JSONText(), nullable=True),
        sa.Column('error', app.db.types.NonNullText(), nullable=True),
        sa.Column('updated_at', app.db.types.UTCDateTime(), nullable=False),
        sa.PrimaryKeyConstraint('project'),
    )


def downgrade() -> None:
    op.drop_table('code_graph_state')
