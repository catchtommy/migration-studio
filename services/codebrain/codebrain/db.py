"""The graph's storage. Content-addressed: a file's nodes and references belong to its git blob, so a file that
didn't change between two commits is parsed once and shared by both; a commit (Snapshot) lists its files
(Manifest) and holds the edges resolved across them (Edge).

Tables are prefixed cg_ so they can share a schema in development; in production the Code Brain has its own
database user or schema."""

import json
from contextlib import contextmanager
from datetime import UTC, datetime

from sqlalchemy import (ForeignKey, Identity, Index, Integer, String, Text, TypeDecorator, UniqueConstraint,
                        create_engine, event)
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

from codebrain import config


def utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class JSONText(TypeDecorator):
    """JSON kept as text: the same on SQLite, PostgreSQL and Oracle."""

    impl = Text
    cache_ok = True

    def process_bind_param(self, value, dialect):
        return None if value is None else json.dumps(value, separators=(",", ":"))

    def process_result_value(self, value, dialect):
        return None if value is None else json.loads(value)


class Base(DeclarativeBase):
    pass


class Repo(Base):
    """A repository of a project: the monolith (GitLab) or a migrated service (Azure DevOps)."""

    __tablename__ = "cg_repos"
    __table_args__ = (UniqueConstraint("project", "repo_id"),)

    id: Mapped[int] = mapped_column(Integer, Identity(), primary_key=True)
    project: Mapped[str] = mapped_column(String(64))
    repo_id: Mapped[str] = mapped_column(String(128))
    role: Mapped[str] = mapped_column(String(16))  # monolith | service
    domain: Mapped[str | None] = mapped_column(String(64))  # the domain a service repository serves, if one
    path: Mapped[str] = mapped_column(String(1024))  # a local clone or mirror the indexer reads commits from
    url: Mapped[str] = mapped_column(String(1024), default="")
    synced_sha: Mapped[str | None] = mapped_column(String(64))  # the latest commit indexed
    sync_status: Mapped[str] = mapped_column(String(16), default="unknown")  # synced | syncing | failed | unknown
    sync_error: Mapped[str | None] = mapped_column(Text)


class Snapshot(Base):
    """A repository at a commit, indexed."""

    __tablename__ = "cg_snapshots"
    __table_args__ = (UniqueConstraint("repo_pk", "sha"),)

    id: Mapped[int] = mapped_column(Integer, Identity(), primary_key=True)
    repo_pk: Mapped[int] = mapped_column(ForeignKey("cg_repos.id"))
    sha: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), default="indexing")  # indexing | ready | failed
    error: Mapped[str | None] = mapped_column(Text)
    stats: Mapped[dict | None] = mapped_column(JSONText)
    started_at: Mapped[datetime] = mapped_column(default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column()


class Blob(Base):
    """A file's content, parsed once whatever commits it is in."""

    __tablename__ = "cg_blobs"

    blob_sha: Mapped[str] = mapped_column(String(64), primary_key=True)
    lang: Mapped[str] = mapped_column(String(16))  # java | mybatis | ibatis | struts | maven
    parser: Mapped[str] = mapped_column(String(16), default="")  # parsing.PARSER_VERSION that parsed it
    error: Mapped[str | None] = mapped_column(Text)  # why it couldn't be parsed


class Manifest(Base):
    __tablename__ = "cg_manifest"

    snapshot_id: Mapped[int] = mapped_column(ForeignKey("cg_snapshots.id"), primary_key=True)
    path: Mapped[str] = mapped_column(String(1024), primary_key=True)
    blob_sha: Mapped[str] = mapped_column(String(64), index=True)


class Node(Base):
    """Something the code defines: a class, a method, an endpoint, an SQL statement, a module; or a table (no
    blob: tables are named by the SQL that uses them)."""

    __tablename__ = "cg_nodes"
    __table_args__ = (Index("ix_cg_nodes_blob_kind", "blob_sha", "kind"),)

    id: Mapped[int] = mapped_column(Integer, Identity(), primary_key=True)
    blob_sha: Mapped[str] = mapped_column(String(64), default="")  # "" for tables
    kind: Mapped[str] = mapped_column(String(16))  # class | interface | enum | method | endpoint | sql | table | module
    fqn: Mapped[str] = mapped_column(String(1024), index=True)
    name: Mapped[str] = mapped_column(String(512), index=True)  # how people name it: LoanController.create
    start_line: Mapped[int | None] = mapped_column(Integer)
    end_line: Mapped[int | None] = mapped_column(Integer)
    attrs: Mapped[dict | None] = mapped_column(JSONText)


class Ref(Base):
    """A reference a file makes that isn't resolved yet: a call, a type it extends, an SQL statement it runs, a
    table its SQL reads. Resolved per commit into Edges, as what it points to may be in another file."""

    __tablename__ = "cg_refs"

    id: Mapped[int] = mapped_column(Integer, Identity(), primary_key=True)
    blob_sha: Mapped[str] = mapped_column(String(64), index=True)
    src_node: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(16))
    target: Mapped[str] = mapped_column(String(1024))
    line: Mapped[int | None] = mapped_column(Integer)
    attrs: Mapped[dict | None] = mapped_column(JSONText)


class Edge(Base):
    __tablename__ = "cg_edges"
    __table_args__ = (Index("ix_cg_edges_src", "snapshot_id", "src"), Index("ix_cg_edges_dst", "snapshot_id", "dst"))

    id: Mapped[int] = mapped_column(Integer, Identity(), primary_key=True)
    snapshot_id: Mapped[int] = mapped_column(Integer)
    src: Mapped[int] = mapped_column(Integer)
    dst: Mapped[int] = mapped_column(Integer)
    # calls | routes_to | executes | reads | writes | extends | implements | injects | instantiates | depends_on
    kind: Mapped[str] = mapped_column(String(16))
    line: Mapped[int | None] = mapped_column(Integer)
    confidence: Mapped[str] = mapped_column(String(8), default="high")  # high | low


class Anchor(Base):
    """What the Studio said a feature or domain is: an entry point, an owned package or table. Matched against the
    code at query time, so it follows the code from commit to commit."""

    __tablename__ = "cg_anchors"
    __table_args__ = (Index("ix_cg_anchors_feature", "project", "domain", "feature"),)

    id: Mapped[int] = mapped_column(Integer, Identity(), primary_key=True)
    project: Mapped[str] = mapped_column(String(64))
    domain: Mapped[str] = mapped_column(String(64))
    feature: Mapped[str | None] = mapped_column(String(128))  # None: the domain's own (packages, tables)
    kind: Mapped[str] = mapped_column(String(16))  # entry_point | table | package
    value: Mapped[str] = mapped_column(String(1024))


class DomainState(Base):
    """Where a domain's migration stands, as the Studio last said: its module in the monolith is "deprecated" once all
    traffic goes to its service (the module is code to delete, no longer to reuse)."""

    __tablename__ = "cg_domain_states"

    project: Mapped[str] = mapped_column(String(64), primary_key=True)
    domain: Mapped[str] = mapped_column(String(64), primary_key=True)
    module: Mapped[str] = mapped_column(String(16), default="active")  # active | deprecated
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)



_engine: Engine | None = None
_sessions: sessionmaker | None = None


def engine() -> Engine:
    global _engine, _sessions
    if _engine is None:
        url = config.database_url()
        _engine = create_engine(url, future=True)
        if url.startswith("sqlite"):
            @event.listens_for(_engine, "connect")
            def _pragmas(conn, _):  # a reader doesn't wait for the indexer's writes
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA busy_timeout=30000")
        from codebrain.migrations import upgrade
        upgrade(_engine)  # the tables, created or brought up to date (codebrain/migrations)
        _sessions = sessionmaker(_engine, expire_on_commit=False)
    return _engine


def reset() -> None:
    """Forget the engine (tests point CODEBRAIN_DATABASE_URL elsewhere)."""
    global _engine, _sessions
    if _engine is not None:
        _engine.dispose()
    _engine = _sessions = None


@contextmanager
def session() -> Session:
    engine()
    s = _sessions()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()
