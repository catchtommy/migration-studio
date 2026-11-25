"""The graph as it was before migrations: repositories, commits, files, nodes, references, edges, anchors.

Revision ID: 0001
Revises:
"""

import sqlalchemy as sa
from alembic import op

import codebrain.db

revision = '0001'
down_revision = None
branch_labels = None
depends_on = None


def _id():
    return sa.Column('id', sa.Integer(), sa.Identity(always=False), nullable=False)


def upgrade() -> None:
    op.create_table(
        'cg_repos', _id(),
        sa.Column('project', sa.String(64), nullable=False),
        sa.Column('repo_id', sa.String(128), nullable=False),
        sa.Column('role', sa.String(16), nullable=False),
        sa.Column('path', sa.String(1024), nullable=False),
        sa.Column('url', sa.String(1024), nullable=False),
        sa.Column('synced_sha', sa.String(64), nullable=True),
        sa.Column('sync_status', sa.String(16), nullable=False),
        sa.Column('sync_error', sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint('id'), sa.UniqueConstraint('project', 'repo_id'))
    op.create_table(
        'cg_snapshots', _id(),
        sa.Column('repo_pk', sa.Integer(), sa.ForeignKey('cg_repos.id'), nullable=False),
        sa.Column('sha', sa.String(64), nullable=False),
        sa.Column('status', sa.String(16), nullable=False),
        sa.Column('error', sa.Text(), nullable=True),
        sa.Column('stats', codebrain.db.JSONText(), nullable=True),
        sa.Column('started_at', sa.DateTime(), nullable=False),
        sa.Column('finished_at', sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint('id'), sa.UniqueConstraint('repo_pk', 'sha'))
    op.create_table(
        'cg_blobs',
        sa.Column('blob_sha', sa.String(64), nullable=False),
        sa.Column('lang', sa.String(16), nullable=False),
        sa.Column('parser', sa.String(16), nullable=False),
        sa.Column('error', sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint('blob_sha'))
    op.create_table(
        'cg_manifest',
        sa.Column('snapshot_id', sa.Integer(), sa.ForeignKey('cg_snapshots.id'), nullable=False),
        sa.Column('path', sa.String(1024), nullable=False),
        sa.Column('blob_sha', sa.String(64), nullable=False),
        sa.PrimaryKeyConstraint('snapshot_id', 'path'))
    op.create_index('ix_cg_manifest_blob_sha', 'cg_manifest', ['blob_sha'])
    op.create_table(
        'cg_nodes', _id(),
        sa.Column('blob_sha', sa.String(64), nullable=False),
        sa.Column('kind', sa.String(16), nullable=False),
        sa.Column('fqn', sa.String(1024), nullable=False),
        sa.Column('name', sa.String(512), nullable=False),
        sa.Column('start_line', sa.Integer(), nullable=True),
        sa.Column('end_line', sa.Integer(), nullable=True),
        sa.Column('attrs', codebrain.db.JSONText(), nullable=True),
        sa.PrimaryKeyConstraint('id'))
    op.create_index('ix_cg_nodes_blob_kind', 'cg_nodes', ['blob_sha', 'kind'])
    op.create_index('ix_cg_nodes_fqn', 'cg_nodes', ['fqn'])
    op.create_index('ix_cg_nodes_name', 'cg_nodes', ['name'])
    op.create_table(
        'cg_refs', _id(),
        sa.Column('blob_sha', sa.String(64), nullable=False),
        sa.Column('src_node', sa.Integer(), nullable=False),
        sa.Column('kind', sa.String(16), nullable=False),
        sa.Column('target', sa.String(1024), nullable=False),
        sa.Column('line', sa.Integer(), nullable=True),
        sa.Column('attrs', codebrain.db.JSONText(), nullable=True),
        sa.PrimaryKeyConstraint('id'))
    op.create_index('ix_cg_refs_blob_sha', 'cg_refs', ['blob_sha'])
    op.create_table(
        'cg_edges', _id(),
        sa.Column('snapshot_id', sa.Integer(), nullable=False),
        sa.Column('src', sa.Integer(), nullable=False),
        sa.Column('dst', sa.Integer(), nullable=False),
        sa.Column('kind', sa.String(16), nullable=False),
        sa.Column('line', sa.Integer(), nullable=True),
        sa.Column('confidence', sa.String(8), nullable=False),
        sa.PrimaryKeyConstraint('id'))
    op.create_index('ix_cg_edges_src', 'cg_edges', ['snapshot_id', 'src'])
    op.create_index('ix_cg_edges_dst', 'cg_edges', ['snapshot_id', 'dst'])
    op.create_table(
        'cg_anchors', _id(),
        sa.Column('project', sa.String(64), nullable=False),
        sa.Column('domain', sa.String(64), nullable=False),
        sa.Column('feature', sa.String(128), nullable=True),
        sa.Column('kind', sa.String(16), nullable=False),
        sa.Column('value', sa.String(1024), nullable=False),
        sa.PrimaryKeyConstraint('id'))
    op.create_index('ix_cg_anchors_feature', 'cg_anchors', ['project', 'domain', 'feature'])


def downgrade() -> None:
    for table in ('cg_anchors', 'cg_edges', 'cg_refs', 'cg_nodes', 'cg_manifest', 'cg_blobs', 'cg_snapshots',
                  'cg_repos'):
        op.drop_table(table)
