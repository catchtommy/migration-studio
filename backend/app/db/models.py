import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    Boolean, ForeignKey, Identity, Index, Integer, LargeBinary, String, UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from app.db.types import DataFolderPath, JSONText, LongText, NonNullText, UTCDateTime
from app.orchestrator.stages import STANDARD


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


# Project keys. Rows of the shared agent/workflow library and global settings use these instead of a project key
# (a primary key column can't be NULL, and Oracle stores '' as NULL).
SHARED = "_shared"
GLOBAL = "_global"


class Run(Base):
    """One migration of a single (domain, operation) through a workflow. Discovery runs use the same machinery with a
    reserved domain or operation (see app/discovery_store.py)."""

    __tablename__ = "runs"
    __table_args__ = (Index("ix_runs_project_domain_op", "project", "domain", "operation"),
                      Index("ix_runs_project_operation", "project", "operation"))

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    project: Mapped[str] = mapped_column(String(64), index=True)
    domain: Mapped[str] = mapped_column(String(64), index=True)
    operation: Mapped[str] = mapped_column(String(128))
    # pending | running | awaiting_input | awaiting_approval | changes_requested | awaiting_commit | completed | failed
    # (awaiting_commit: the workflow finished; a person reviews the code changes and commits them, see app/delivery.py)
    status: Mapped[str] = mapped_column(String(32), default="pending")
    current_stage: Mapped[str | None] = mapped_column(String(64))
    workspace: Mapped[str | None] = mapped_column(DataFolderPath)
    branch: Mapped[str | None] = mapped_column(String(255))
    base_sha: Mapped[str | None] = mapped_column(String(64))  # monolith commit the run branch started from
    repository: Mapped[str | None] = mapped_column(LongText)  # git URL or path the run works on (None: blank workspace)
    base_branch: Mapped[str | None] = mapped_column(String(255))  # the branch `branch` was cut from (None: default)
    started_by: Mapped[int | None] = mapped_column(Integer)  # user id; their git credentials fetch the repository
    # The other repositories agent steps change code in, each checked out inside the workspace on the same feature
    # branch: [{"key", "name", "url", "base_branch", "path", "base_sha"}]. The workspace root is `repository`.
    repositories: Mapped[list | None] = mapped_column(JSONText)
    # A run that only reads the monolith uses the project's shared read-only copy instead of its own checkout:
    # {"url", "branch", "sha"} (see app/legacy.py). None: the workspace root is its own checkout (or blank).
    legacy: Mapped[dict | None] = mapped_column(JSONText)
    # Committing the code: {"commit": bool (review and commit at the end)} at start, then per repository once
    # committed: {"repos": {key: {"status": "pushed" | "skipped", "sha", "branch", "files", "by", "at", ...}}}
    delivery: Mapped[dict | None] = mapped_column(JSONText)
    error: Mapped[str | None] = mapped_column(LongText)
    # Operation-specific guidance for every agent: {"paths": [...], "notes": "..."}
    inputs: Mapped[dict | None] = mapped_column(JSONText)
    workflow: Mapped[str | None] = mapped_column(String(64))  # key of the workflow the run started from
    # Snapshot of that workflow's stages (StageDef dicts), so later edits to the workflow don't affect this run.
    workflow_stages: Mapped[list | None] = mapped_column(JSONText)
    scope: Mapped[str | None] = mapped_column(String(16))  # operation (None) | domain | monolith: see WorkflowDef
    # A rejection held back so people can amend agents, inputs or documents before the re-run:
    # {"gate", "target_stage", "comments"}. Set while the status is changes_requested.
    pending_rerun: Mapped[dict | None] = mapped_column(JSONText)
    # A change to an approved step asked for while the run was working ({"stage", "notes", "follow", "by", "at"}):
    # applied once the working step stops (app/orchestrator/runner.py amend)
    pending_change: Mapped[dict | None] = mapped_column(JSONText)
    # When someone chose to keep what the run's steps produced although their agents changed since: changes up to then
    # are not offered again (the upcoming steps use the current agents anyway).
    agents_kept_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    # Where it executes or last executed (app/runqueue): "api", "queued" (waiting for an agent worker) or
    # "worker:<id>". None: before runs were queued.
    executor: Mapped[str | None] = mapped_column(String(128))
    # Why it is being stopped (an admin, a change asked for): seen by its agent wherever it executes. None: it isn't.
    stop_reason: Mapped[str | None] = mapped_column(String(500))
    # What its next step that changes code waits for (app/reservations.py): {"reason", "files", "runs", "since",
    # "retry_at"}. None: it waits for nothing.
    waiting_on: Mapped[dict | None] = mapped_column(JSONText)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)

    # In the order they happened: start time, then id (ids alone need not grow in insertion order on Oracle, e.g.
    # identities with NOORDER on RAC).
    stages: Mapped[list["StageExecution"]] = relationship(
        back_populates="run", order_by="[StageExecution.started_at, StageExecution.id]")
    approvals: Mapped[list["Approval"]] = relationship(back_populates="run", order_by="Approval.id")

    @property
    def stage_defs(self) -> list[dict]:
        """The run's workflow; runs from before workflows were editable used the standard one."""
        return self.workflow_stages or STANDARD.to_dicts()


class RunJob(Base):
    """Work queued for agent workers (app/runqueue): continue a run's graph from its checkpoint, with how to continue
    it. A run has at most one queued or claimed job."""

    __tablename__ = "run_jobs"
    __table_args__ = (Index("ix_run_jobs_status_available", "status", "available_at"),)

    id: Mapped[int] = mapped_column(Integer, Identity(), primary_key=True)
    run_id: Mapped[str] = mapped_column(String(36), index=True)
    project: Mapped[str] = mapped_column(String(64))
    user_id: Mapped[int | None] = mapped_column(Integer)  # whose runs it counts against (run_cap_per_user)
    # {"resume": decision | None, "initial": bool, "prepare": [{"op": ...}]} (app/runqueue Job)
    payload: Mapped[dict] = mapped_column(JSONText)
    status: Mapped[str] = mapped_column(String(16), default="queued")  # queued | claimed | done | failed
    available_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    worker_id: Mapped[str | None] = mapped_column(String(128))
    lease_expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    error: Mapped[str | None] = mapped_column(LongText)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class RunWorker(Base):
    """An agent worker that is running (app/worker.py): it says so every heartbeat, busy or idle, so the run page can
    tell "waiting for a free worker" from "no worker is running"."""

    __tablename__ = "run_workers"

    worker_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    slots: Mapped[int] = mapped_column(Integer, default=0)
    busy: Mapped[int] = mapped_column(Integer, default=0)
    started_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    last_seen: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class FileReservation(Base):
    """A monolith file a run's steps will change, held from its first step that changes code until its change is
    merged (app/reservations.py): another run that would change it waits meanwhile."""

    __tablename__ = "file_reservations"
    __table_args__ = (Index("ix_file_reservations_project_released", "project", "released_at"),)

    id: Mapped[int] = mapped_column(Integer, Identity(), primary_key=True)
    project: Mapped[str] = mapped_column(String(64))
    run_id: Mapped[str] = mapped_column(String(36), index=True)
    repository: Mapped[str] = mapped_column(String(512))  # the repository's URL, as the run has it
    path: Mapped[str] = mapped_column(String(1000))  # a file, or a folder ending in "/" (everything in it)
    reason: Mapped[str] = mapped_column(String(255), default="")
    reserved_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    released_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    released_why: Mapped[str | None] = mapped_column(String(255))


class StageExecution(Base):
    """One attempt of one stage. Rejections and retries create new attempts."""

    __tablename__ = "stage_executions"

    id: Mapped[int] = mapped_column(Integer, Identity(), primary_key=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("runs.id"), index=True)
    stage: Mapped[str] = mapped_column(String(64))
    attempt: Mapped[int] = mapped_column(Integer, default=1)
    # running | completed | failed | awaiting_approval | approved | rejected
    status: Mapped[str] = mapped_column(String(32))
    start_sha: Mapped[str | None] = mapped_column(String(64))
    end_sha: Mapped[str | None] = mapped_column(String(64))
    feedback: Mapped[str | None] = mapped_column(LongText)
    error: Mapped[str | None] = mapped_column(LongText)
    diff: Mapped[str | None] = mapped_column(LongText)  # git diff of the attempt, kept so it outlives the workspace
    # The run's other repositories (Run.repositories): {key: {"start": sha, "end": sha, "diff": text}}; every
    # repository's start is recorded, end and diff only where the attempt changed something.
    repos: Mapped[dict | None] = mapped_column(JSONText)
    # A restart from a completed stage: the attempt updated the previous documents in place instead of starting over.
    rerun: Mapped[bool | None] = mapped_column(Boolean)
    # Gates only: the checklist items the approver ticked at this attempt, [{"item", "by", "at"}] (app/gate_checklist.py)
    checklist: Mapped[list | None] = mapped_column(JSONText)
    # AI tokens the attempt used (app/agents/usage.py): totals per model call, and per document written
    usage: Mapped[dict | None] = mapped_column(JSONText)
    # Agent steps: the earlier documents the attempt used, each with the attempt that produced it
    # ([{"path", "stage", "stage_title", "attempt", "artifact_id", "newer_attempt", "changed"}]), and the full prompt
    # its agent was given (JSON: {"system", "brief", "tools"}), recorded when it started
    inputs: Mapped[list | None] = mapped_column(JSONText)
    prompt: Mapped[str | None] = mapped_column(LongText)
    started_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime)

    run: Mapped[Run] = relationship(back_populates="stages")


class Artifact(Base):
    __tablename__ = "artifacts"

    id: Mapped[int] = mapped_column(Integer, Identity(), primary_key=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("runs.id"), index=True)
    stage: Mapped[str] = mapped_column(String(64))
    attempt: Mapped[int] = mapped_column(Integer)
    name: Mapped[str] = mapped_column(String(255))
    path: Mapped[str] = mapped_column(String(1024))  # relative to the run workspace
    kind: Mapped[str] = mapped_column(String(32))  # markdown | yaml | openapi | java | text
    content: Mapped[str] = mapped_column(NonNullText, default="", nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)


class Approval(Base):
    __tablename__ = "approvals"

    id: Mapped[int] = mapped_column(Integer, Identity(), primary_key=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("runs.id"), index=True)
    gate: Mapped[str] = mapped_column(String(64))
    decision: Mapped[str] = mapped_column(String(16))  # approve | reject
    target_stage: Mapped[str | None] = mapped_column(String(64))
    comments: Mapped[str | None] = mapped_column(LongText)
    reviewer: Mapped[str] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)

    run: Mapped[Run] = relationship(back_populates="approvals")


class AuditEvent(Base):
    """Append-only log of everything that happens in a run; streamed to the UI over SSE."""

    __tablename__ = "audit_events"
    __table_args__ = (Index("ix_audit_events_run_id_id", "run_id", "id"),)  # a run's events after the last one sent

    id: Mapped[int] = mapped_column(Integer, Identity(), primary_key=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("runs.id"), index=True)
    stage: Mapped[str | None] = mapped_column(String(64))
    kind: Mapped[str] = mapped_column(String(32))  # log | status | artifact | approval | error
    message: Mapped[str] = mapped_column(NonNullText, default="", nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class Setting(Base):
    __tablename__ = "settings"

    project: Mapped[str] = mapped_column(String(64), primary_key=True, default=GLOBAL)  # GLOBAL or a project key
    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    value: Mapped[dict | list | str | int | bool | None] = mapped_column(JSONText)


class CodeGraphState(Base):
    """What the project's code graph (app/code_graph.py) last said about its domains and features: how many it
    registered and which entry points, packages and tables matched no code. The Studio's own record, kept whichever
    Code Brain answers."""

    __tablename__ = "code_graph_state"

    project: Mapped[str] = mapped_column(String(64), primary_key=True)
    provider: Mapped[str] = mapped_column(String(32))
    report: Mapped[dict | None] = mapped_column(JSONText)  # the AnchorReport, as the contract gives it
    error: Mapped[str | None] = mapped_column(NonNullText, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)


class Domain(Base):
    """A business domain of the monolith, with the guidance its agents need to find their way around it."""

    __tablename__ = "domains"

    project: Mapped[str] = mapped_column(String(64), primary_key=True)
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(128))
    description: Mapped[str] = mapped_column(NonNullText, default="", nullable=True)
    context: Mapped[str] = mapped_column(NonNullText, default="", nullable=True)  # shared with every agent working on this domain
    # agent key -> {"paths": [...], "notes": "..."}: where that agent should look and what to know
    agent_inputs: Mapped[dict] = mapped_column(JSONText, default=dict)
    default_workflow: Mapped[str | None] = mapped_column(String(64))
    # Ownership, for the boundary check and the agents: tables (in the monolith schema) and Java package prefixes
    # that belong to this domain. No other domain's service may use them directly.
    owned_tables: Mapped[list | None] = mapped_column(JSONText)
    owned_packages: Mapped[list | None] = mapped_column(JSONText)
    # Classes and methods ("Class#method", of a class split between domains) the domain owns, found from the code
    # map's clusters at approval and editable like the packages: {"classes", "methods", "contested", "derived"}
    owned_code: Mapped[dict | None] = mapped_column(JSONText)
    # Other domains this domain may call directly through their API, without an orchestrator (a subdomain, a utility
    # API domain). Every other domain is reached through the orchestrator. Set by a person, never by an agent.
    direct_calls: Mapped[list | None] = mapped_column(JSONText)
    # Where the domain comes in the project's migration order (1 first), set on the Domains page; None: not placed
    # yet, after the others (domain_store.in_migration_order)
    migration_order: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)


class Agent(Base):
    """An agent in the library; workflows use it as one of their stages. Edited from the Agents page."""

    __tablename__ = "agents"

    project: Mapped[str] = mapped_column(String(64), primary_key=True, default=SHARED)  # SHARED: the library
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    title: Mapped[str] = mapped_column(String(128))
    description: Mapped[str] = mapped_column(NonNullText, default="", nullable=True)
    mode: Mapped[str] = mapped_column(String(16))  # stub | llm
    model: Mapped[str] = mapped_column(String(64))
    effort: Mapped[str] = mapped_column(String(16))
    jdk: Mapped[str] = mapped_column(String(16))  # legacy | modern: which JDK run_command uses
    instructions: Mapped[str] = mapped_column(NonNullText, default="", nullable=True)
    tools: Mapped[list] = mapped_column(JSONText)
    outputs: Mapped[list] = mapped_column(JSONText)  # documents the agent must write, relative to the operation folder
    max_turns: Mapped[int] = mapped_column(Integer)
    checks: Mapped[list | None] = mapped_column(JSONText)  # extra verifications after the agent finishes: ["boundary"]
    guardrails: Mapped[str] = mapped_column(NonNullText, default="", nullable=True)  # this agent's, in plain words
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)


class SharedText(Base):
    """A text agents share: the preamble every agent gets, or a block several agents' instructions include as
    {{key}}. Edited from the Agents page (Shared texts); see app/shared_texts.py."""

    __tablename__ = "shared_texts"

    project: Mapped[str] = mapped_column(String(64), primary_key=True, default=SHARED)  # SHARED: every project's
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    title: Mapped[str] = mapped_column(String(128))
    description: Mapped[str] = mapped_column(NonNullText, default="", nullable=True)
    text: Mapped[str] = mapped_column(NonNullText, default="", nullable=True)
    updated_by: Mapped[str | None] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)


class WorkflowDef(Base):
    """A named workflow: ordered agent steps and approval gates. Edited from the Workflows page."""

    __tablename__ = "workflows"

    project: Mapped[str] = mapped_column(String(64), primary_key=True, default=SHARED)  # SHARED: the library
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(128))
    description: Mapped[str] = mapped_column(NonNullText, default="", nullable=True)
    # [{"kind": "agent", "key": <agent key>} | {"kind": "gate", "key", "title", "description", "reviews": [...]}]
    steps: Mapped[list] = mapped_column(JSONText)
    # What one run covers: operation (None; a migration of one feature), domain (discovering a domain's features)
    # or monolith (discovering the bounded contexts).
    scope: Mapped[str | None] = mapped_column(String(16))
    # Code changes: {"commit": bool, "repository": "", "base_branch": "", "branch_pattern": ""}; empty values use the
    # project's repository and base branch and the default pattern. None: the defaults (see app/delivery.py).
    git: Mapped[dict | None] = mapped_column(JSONText)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)


class Question(Base):
    """A question an agent asked mid-stage. The stage waits until a person answers it."""

    __tablename__ = "questions"

    id: Mapped[int] = mapped_column(Integer, Identity(), primary_key=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("runs.id"), index=True)
    stage: Mapped[str] = mapped_column(String(64))
    attempt: Mapped[int] = mapped_column(Integer)
    question: Mapped[str] = mapped_column(NonNullText, default="", nullable=True)
    options: Mapped[list | None] = mapped_column(JSONText)  # suggested answers, if the agent offered any
    status: Mapped[str] = mapped_column(String(16), default="open")  # open | answered | cancelled
    answer: Mapped[str | None] = mapped_column(LongText)
    answered_by: Mapped[str | None] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    answered_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class Contract(Base):
    """A cross-domain contract shared by all domain migrations: an API, event or command one domain provides.
    Proposed by integration design; recorded when the design gate is approved."""

    __tablename__ = "contracts"

    project: Mapped[str] = mapped_column(String(64), primary_key=True)
    key: Mapped[str] = mapped_column(String(128), primary_key=True)  # e.g. customer.get-customer, loan.loan-approved
    provider: Mapped[str] = mapped_column(String(64), index=True)  # domain that owns it
    kind: Mapped[str] = mapped_column(String(16))  # api | event | command
    name: Mapped[str] = mapped_column(String(255))
    version: Mapped[str] = mapped_column(String(32), default="1")
    description: Mapped[str] = mapped_column(NonNullText, default="", nullable=True)
    spec: Mapped[str | None] = mapped_column(LongText)  # OpenAPI / AsyncAPI document (YAML)
    spec_path: Mapped[str | None] = mapped_column(LongText)
    consumers: Mapped[list] = mapped_column(JSONText, default=list)
    # While its provider is not migrated: the temporary binding (delegates_to, remove_when) and its integration entry
    # point (entry_point), which later features reuse (app/legacy_modules.py)
    binding: Mapped[dict | None] = mapped_column(JSONText, nullable=True)
    # proposed | approved | provided-by-monolith | provided-by-service | deprecated
    status: Mapped[str] = mapped_column(String(32), default="approved")
    run_id: Mapped[str | None] = mapped_column(String(36))  # run whose design last recorded it
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)


class Dependency(Base):
    """One cross-domain interaction found in an operation, with the integration pattern chosen for it."""

    __tablename__ = "dependencies"

    id: Mapped[int] = mapped_column(Integer, Identity(), primary_key=True)
    project: Mapped[str] = mapped_column(String(64), index=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("runs.id"), index=True)
    interaction: Mapped[str] = mapped_column(String(128))  # id within the run's cross-domain catalogue
    source: Mapped[str] = mapped_column(String(64), index=True)  # domain that calls / depends
    target: Mapped[str] = mapped_column(String(64), index=True)  # domain it depends on
    kind: Mapped[str] = mapped_column(String(32))  # query | bulk-query | side-effect | command | shared-write | reference-data
    pattern: Mapped[str] = mapped_column(String(32))  # sync-api | read-model | event | saga | deferred | reference-copy
    contract: Mapped[str | None] = mapped_column(String(128))
    status: Mapped[str] = mapped_column(String(32), default="planned")  # planned | deferred | done
    summary: Mapped[str] = mapped_column(NonNullText, default="", nullable=True)
    code_refs: Mapped[list] = mapped_column(JSONText, default=list)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class Feature(Base):
    """A feature (business operation) of a domain: what a migration run migrates. Listed by the domain's feature
    discovery when its gate is approved, or added by hand."""

    __tablename__ = "features"
    __table_args__ = (UniqueConstraint("project", "domain", "key"),)

    id: Mapped[int] = mapped_column(Integer, Identity(), primary_key=True)
    project: Mapped[str] = mapped_column(String(64), index=True)
    domain: Mapped[str] = mapped_column(String(64), index=True)
    key: Mapped[str] = mapped_column(String(128))  # the operation name of its migration runs
    name: Mapped[str] = mapped_column(String(255))
    description: Mapped[str] = mapped_column(NonNullText, default="", nullable=True)
    entry_points: Mapped[list] = mapped_column(JSONText, default=list)
    tables: Mapped[list] = mapped_column(JSONText, default=list)
    calls: Mapped[list] = mapped_column(JSONText, default=list)  # other domains it reaches into
    # entry points outside the domain that use it: [{"domain": other domain's key or "external", "entry_point"}]
    used_by: Mapped[list | None] = mapped_column(JSONText)
    run_id: Mapped[str | None] = mapped_column(String(36))  # discovery run that listed it; None = added by hand
    # Kept because it has migration runs, although the latest approved feature list no longer has it.
    missing_from_latest: Mapped[bool] = mapped_column(Boolean, default=False)
    moved_from: Mapped[list | None] = mapped_column(JSONText)  # domains it was moved out of (app/feature_move.py)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)


class GraphCheckpoint(Base):
    """A LangGraph checkpoint of a run (thread_id = run id). See app/orchestrator/checkpointer.py."""

    __tablename__ = "graph_checkpoints"

    thread_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    checkpoint_ns: Mapped[str] = mapped_column(String(255), primary_key=True)
    checkpoint_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    parent_checkpoint_id: Mapped[str | None] = mapped_column(String(64))
    type: Mapped[str | None] = mapped_column(String(32))
    checkpoint: Mapped[bytes | None] = mapped_column(LargeBinary)
    meta: Mapped[bytes | None] = mapped_column(LargeBinary)


class GraphWrite(Base):
    """A pending write of a LangGraph task, linked to a checkpoint."""

    __tablename__ = "graph_writes"

    thread_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    checkpoint_ns: Mapped[str] = mapped_column(String(255), primary_key=True)
    checkpoint_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    task_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    idx: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    channel: Mapped[str] = mapped_column(String(255))
    type: Mapped[str | None] = mapped_column(String(32))
    value: Mapped[bytes | None] = mapped_column(LargeBinary)


class User(Base):
    """Someone who can sign in to the studio. What they may do comes from their roles."""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, Identity(), primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True)  # lowercase
    display_name: Mapped[str] = mapped_column(String(128))
    password_hash: Mapped[str] = mapped_column(String(255))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    roles: Mapped[list] = mapped_column(JSONText, default=list)  # role keys
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)
    last_login_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    git_name: Mapped[str | None] = mapped_column(String(128))  # author of the commits they make; display name if unset
    git_email: Mapped[str | None] = mapped_column(String(255))


class GitCredential(Base):
    """A user's access token for one git host, used when they fetch or push. The token is encrypted (app/secret_box)."""

    __tablename__ = "git_credentials"
    __table_args__ = (UniqueConstraint("user_id", "host"),)

    id: Mapped[int] = mapped_column(Integer, Identity(), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    host: Mapped[str] = mapped_column(String(255))  # e.g. github.com, mycompany.ghe.com
    username: Mapped[str] = mapped_column(String(255))
    token: Mapped[str] = mapped_column(LongText)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)


class Role(Base):
    """A named set of permissions (see app/auth.py PERMISSIONS), given to users."""

    __tablename__ = "roles"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(128))
    description: Mapped[str] = mapped_column(NonNullText, default="", nullable=True)
    permissions: Mapped[list] = mapped_column(JSONText, default=list)
    locked: Mapped[bool] = mapped_column(Boolean, default=False)  # the Admin role: always every permission
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)


class UserSession(Base):
    """A signed-in browser. The cookie holds a random token; only its SHA-256 is stored."""

    __tablename__ = "user_sessions"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime)


class Project(Base):
    """A migration project: its own monolith, domains, runs, contracts and settings, and its members."""

    __tablename__ = "projects"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(128))
    description: Mapped[str] = mapped_column(NonNullText, default="", nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)


class ProjectMember(Base):
    """A user's access to a project, with the role (a key of `roles`) they have in it."""

    __tablename__ = "project_members"
    __table_args__ = (Index("ix_project_members_user_id", "user_id"),)

    project: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True)
    role: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
