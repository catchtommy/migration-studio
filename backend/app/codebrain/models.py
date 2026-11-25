"""What the Studio exchanges with a Code Brain (a code graph service): the Studio's own types, whichever service is
connected. Every fact a Code Brain returns says where it comes from (a Citation), and every result says which
provider answered, whether a graph was available and at which commit, so a stage can tell grounded facts from
none at all."""

from typing import Literal

from pydantic import BaseModel, Field

RepoRole = Literal["monolith", "service"]
Lifecycle = Literal["legacy", "module", "service", "deprecated"]


class Citation(BaseModel):
    """A span of a file at a commit."""

    repo: str  # the repository's id in the Code Brain (see RepoSyncState.repo_id)
    sha: str
    path: str
    start_line: int | None = None
    end_line: int | None = None

    def label(self) -> str:
        lines = (f":{self.start_line}" + (f"-{self.end_line}" if self.end_line and self.end_line != self.start_line
                                          else "")) if self.start_line else ""
        return f"{self.path}{lines}@{self.sha[:10]}"


class FeatureRef(BaseModel):
    """A feature as the Studio names it: its key is unique within its domain only (features.project/domain/key)."""

    domain: str
    key: str

    def id(self) -> str:
        return f"{self.domain}/{self.key}"


class CodeFact(BaseModel):
    """One thing the graph knows: an entry point, a method on the call chain, an SQL statement, a table, a caller."""

    kind: str  # endpoint | class | method | sql | table | caller | library | rule | test | ...
    name: str  # e.g. LoanController.create, /loan/create.do, LoanMapper.xml#insertLoan, LOAN
    summary: str = ""
    confidence: Literal["high", "low"] = "high"  # low: resolved by heuristics (reflection, XML wiring, string SQL)
    lifecycle: Lifecycle | None = None
    citations: list[Citation] = Field(default_factory=list)


class BrainResult(BaseModel):
    """What every answer carries. `available` False: no graph answered (none connected, not indexed at that commit,
    or the service is down); the stage goes on as without one, searching the code itself."""

    provider: str
    available: bool = True
    graph_sha: str | None = None  # the commit the facts describe
    message: str = ""


class FeaturePack(BrainResult):
    """A feature's slice of the legacy code, for its analysis: entry points down to the SQL and tables."""

    feature: FeatureRef
    facts: list[CodeFact] = Field(default_factory=list)


class TaskPack(BrainResult):
    """What one step of a run needs from the graph: legacy and merged target code. Never the run's own unmerged
    work, which the step reads from its workspace."""

    run_id: str
    stage: str
    facts: list[CodeFact] = Field(default_factory=list)
    target_apis: list["TargetApi"] = Field(default_factory=list)


class FileRef(BaseModel):
    repo: str
    path: str
    reason: str = ""  # e.g. "carved out", "hotspot: 41 callers", "calls the module"


class ImpactResult(BrainResult):
    """Who and what a change reaches: the files to reserve, the callers to reroute, the shared hotspots."""

    files: list[FileRef] = Field(default_factory=list)
    callers: list[CodeFact] = Field(default_factory=list)
    hotspots: list[FileRef] = Field(default_factory=list)
    readiness: float | None = None  # 0..1, how ready the feature is to extract; None = not assessed


class TargetApi(BaseModel):
    """An API that already exists in the migrated code (a domain module's or a service's)."""

    name: str
    domain: str | None = None
    kind: str = "rest"  # rest | event | java-interface
    lifecycle: Lifecycle | None = None
    citations: list[Citation] = Field(default_factory=list)


class ReuseResult(BrainResult):
    apis: list[TargetApi] = Field(default_factory=list)


class SyncTicket(BrainResult):
    accepted: bool = False
    repo_id: str = ""
    sha: str = ""


class RepoSyncState(BaseModel):
    repo_id: str
    role: RepoRole
    synced_sha: str | None = None
    status: str = "unknown"  # synced | syncing | failed | unknown


class BrainStatus(BrainResult):
    repos: list[RepoSyncState] = Field(default_factory=list)
    ui_url: str | None = None  # the provider's own UI, when it has one


class DomainAnchor(BaseModel):
    key: str
    name: str = ""
    owned_packages: list[str] = Field(default_factory=list)
    owned_tables: list[str] = Field(default_factory=list)


class FeatureAnchor(BaseModel):
    feature: FeatureRef
    name: str = ""
    entry_points: list[str] = Field(default_factory=list)
    tables: list[str] = Field(default_factory=list)


class UnresolvedAnchor(BaseModel):
    feature: FeatureRef | None = None  # None: a domain's package or table
    domain: str | None = None
    value: str  # the entry point, package or table that matched no code
    reason: str = ""


class AnchorReport(BrainResult):
    """How the Studio's domains and features matched the code: a registration replaces the earlier one."""

    registered: int = 0
    unresolved: list[UnresolvedAnchor] = Field(default_factory=list)


TaskPack.model_rebuild()
