"""The Code Brain's own database migrations (Alembic), applied when it starts: its tables live in its own schema or
database user, apart from the Studio's, with their own version table (cg_alembic_version).

A database made before migrations (its tables there, no version table) is taken as the baseline, then upgraded."""

from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import inspect
from sqlalchemy.engine import Engine

BASELINE = "0001"
VERSION_TABLE = "cg_alembic_version"


def _config(conn) -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", str(Path(__file__).parent))
    cfg.attributes["connection"] = conn
    return cfg


def upgrade(engine: Engine) -> None:
    with engine.begin() as conn:
        cfg = _config(conn)
        tables = set(inspect(conn).get_table_names())
        if "cg_repos" in tables and VERSION_TABLE not in tables:
            command.stamp(cfg, BASELINE)
        command.upgrade(cfg, "head")
