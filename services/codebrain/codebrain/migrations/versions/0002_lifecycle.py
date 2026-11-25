"""Where code stands in a domain's migration: the domain a service repository serves, and whether a domain's module
in the monolith is deprecated (all traffic on its service).

Revision ID: 0002
Revises: 0001
"""

import sqlalchemy as sa
from alembic import op

revision = '0002'
down_revision = '0001'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('cg_repos') as batch:
        batch.add_column(sa.Column('domain', sa.String(64), nullable=True))
    op.create_table(
        'cg_domain_states',
        sa.Column('project', sa.String(64), nullable=False),
        sa.Column('domain', sa.String(64), nullable=False),
        sa.Column('module', sa.String(16), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('project', 'domain'))


def downgrade() -> None:
    op.drop_table('cg_domain_states')
    with op.batch_alter_table('cg_repos') as batch:
        batch.drop_column('domain')
