"""The Code Brain's own migrations: a new database gets exactly the tables the models describe, and one made before
migrations (tables, no version table) is taken as the baseline and brought up to date."""

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from sqlalchemy import create_engine, inspect, text

from codebrain import db, migrations


def test_a_new_database_matches_the_models(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'new.db'}")
    migrations.upgrade(engine)
    with engine.connect() as conn:
        ctx = MigrationContext.configure(conn, opts={"version_table": migrations.VERSION_TABLE})
        assert ctx.get_current_revision() == "0002"
        assert compare_metadata(ctx, db.Base.metadata) == []


def test_a_database_from_before_migrations_is_brought_up_to_date(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    with engine.begin() as conn:
        command.upgrade(migrations._config(conn), migrations.BASELINE)  # the tables as they were
        conn.execute(text(f"DROP TABLE {migrations.VERSION_TABLE}"))  # made before migrations
        conn.execute(text("INSERT INTO cg_repos (project, repo_id, role, path, url, sync_status) "
                          "VALUES ('p', 'monolith', 'monolith', '/x', '', 'synced')"))
    migrations.upgrade(engine)
    columns = {c["name"] for c in inspect(engine).get_columns("cg_repos")}
    assert "domain" in columns and "cg_domain_states" in inspect(engine).get_table_names()
    with engine.connect() as conn:
        assert conn.execute(text("SELECT repo_id FROM cg_repos")).scalar() == "monolith"  # nothing lost
