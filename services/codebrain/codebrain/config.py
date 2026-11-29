"""Process configuration, from the environment."""

import os
from pathlib import Path


def database_url() -> str:
    """CODEBRAIN_DATABASE_URL: its own database or schema (e.g. an Oracle CODEBRAIN user), never the Studio's
    tables. Default: a SQLite file under CODEBRAIN_DATA_DIR."""
    url = os.environ.get("CODEBRAIN_DATABASE_URL", "")
    if url:
        return url
    return f"sqlite:///{data_dir() / 'codebrain.db'}"


def data_dir() -> Path:
    """CODEBRAIN_DATA_DIR: its SQLite file (when no database is set) and the mirrors it clones itself."""
    data = Path(os.environ.get("CODEBRAIN_DATA_DIR", Path(__file__).resolve().parents[1] / "data"))
    data.mkdir(parents=True, exist_ok=True)
    return data


def token() -> str:
    """CODEBRAIN_TOKEN: the bearer token callers present (the Studio, CI). Empty: no token asked for (local use)."""
    return os.environ.get("CODEBRAIN_TOKEN", "")
