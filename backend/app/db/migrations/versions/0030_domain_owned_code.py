"""The classes and methods a domain owns, found from the code map's clusters its bounded context was made of (a
class split between domains is owned method by method), and what the code graph found contested.

Revision ID: 0030
Revises: 0029
"""

import sqlalchemy as sa
from alembic import op

import app.db.types

revision = '0030'
down_revision = '0029'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('domains') as batch:
        batch.add_column(sa.Column('owned_code', app.db.types.JSONText(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('domains') as batch:
        batch.drop_column('owned_code')
