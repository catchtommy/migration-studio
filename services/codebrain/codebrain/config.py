"""Process configuration, from the environment."""

import os
from pathlib import Path


def env_files() -> list[Path]:
    """Where load_env looks: CODEBRAIN_ENV_FILE when set, else .env in the current folder and in services/codebrain."""
    named = os.environ.get("CODEBRAIN_ENV_FILE")
    if named:
        return [Path(named)]
    return [Path.cwd() / ".env", Path(__file__).resolve().parents[1] / ".env"]


def load_env() -> list[Path]:
    """Read KEY=VALUE lines from the .env files into the environment, for the settings the environment doesn't
    already set (a variable set for the process always wins; the first file to name a key wins). Blank lines and
    # comments are skipped; `export ` and quotes around a value are allowed. Returns the files read."""
    read = []
    for path in dict.fromkeys(p.resolve() for p in env_files()):
        if not path.is_file():
            continue
        read.append(path)
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.removeprefix("export ").split("=", 1)
            key, value = key.strip(), value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            if key and key not in os.environ:
                os.environ[key] = value
    return read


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
