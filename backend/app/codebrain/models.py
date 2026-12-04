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
    # The domain that owns the code: a module's or a service's; legacy code by the domains' ownership (method, class,
    # longest package; a table's owner). None when no domain owns it, or the graph can't say
    domain: str | None = None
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
    lifecycle: Lifecycle | None = None  # deprecated: a module's code to delete, not reserved by runs
    domain: str | None = None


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
    domain: str | None = None  # the domain a service repository serves
    synced_sha: str | None = None
    status: str = "unknown"  # synced | syncing | cloning | failed | unknown
    message: str = ""  # why the last sync failed


class BrainStatus(BrainResult):
    repos: list[RepoSyncState] = Field(default_factory=list)
    ui_url: str | None = None  # the provider's own UI, when it has one
    # The domains whose module in the monolith is deprecated (all traffic on the service): code to delete
    deprecated_modules: list[str] = Field(default_factory=list)
    contract_version: str | None = None  # the version of contracts/codebrain/v1 it answers, when it says


class DomainAnchor(BaseModel):
    key: str
    name: str = ""
    owned_packages: list[str] = Field(default_factory=list)
    owned_tables: list[str] = Field(default_factory=list)
    # The packages of the domain's modules in the monolith (domain, orchestrator): code in them is "module"
    module_packages: list[str] = Field(default_factory=list)
    # Their folders in the monolith (domain_module_dir_pattern, ...): when given, these decide, as the legacy code may
    # be in a package of the module's name
    module_paths: list[str] = Field(default_factory=list)
    # Classes, and methods ("Class#method") of classes split between domains, found from the code map's clusters:
    # they come before the packages when the graph says whose code is whose (contract v1.7)
    owned_classes: list[str] = Field(default_factory=list)
    owned_methods: list[str] = Field(default_factory=list)


class FeatureAnchor(BaseModel):
    feature: FeatureRef
    name: str = ""
    entry_points: list[str] = Field(default_factory=list)
    tables: list[str] = Field(default_factory=list)


class ContractOperation(BaseModel):
    verb: str | None = None
    path: str
    operation_id: str | None = None


class ContractAnchor(BaseModel):
    """An API contract between domains, as the graph is told it (contract 1.9): it names the calls between
    repositories, and what doesn't fit them is drift to review."""

    key: str
    provider: str
    kind: str = "api"
    status: str = "approved"
    consumers: list[str] = Field(default_factory=list)
    operations: list[ContractOperation] = Field(default_factory=list)


class UnresolvedAnchor(BaseModel):
    feature: FeatureRef | None = None  # None: a domain's package or table
    domain: str | None = None
    value: str  # the entry point, package or table that matched no code
    reason: str = ""


class AnchorReport(BrainResult):
    """How the Studio's domains and features matched the code: a registration replaces the earlier one."""

    registered: int = 0
    unresolved: list[UnresolvedAnchor] = Field(default_factory=list)


ModuleState = Literal["active", "deprecated"]


class ParityPair(BaseModel):
    route: str  # e.g. GET /api/loans/{}
    module: CodeFact
    service: CodeFact


class ParityResult(BrainResult):
    """A domain module's endpoints (in the monolith) paired with its service's: what parity tests compare and the
    canary switch routes between, and what one side has that the other doesn't."""

    domain: str = ""
    pairs: list[ParityPair] = Field(default_factory=list)
    module_only: list[CodeFact] = Field(default_factory=list)
    service_only: list[CodeFact] = Field(default_factory=list)
    module_state: ModuleState | None = None


class ModuleStateResult(BrainResult):
    domain: str = ""
    module_state: ModuleState | None = None


# --- the Code Graph view (contract v1.1) ---------------------------------------------------------------------------

class GraphNode(CodeFact):
    ref: str  # "<repo_id>:<node id>", valid at the answer's graph_sha
    fqn: str = ""
    repo: str = ""
    domain: str | None = None
    depth: int | None = None  # a feature's flow: steps from an entry point
    entry: bool = False


class GraphEdge(BaseModel):
    src: str
    dst: str
    kind: str  # the code's edges; calls_http (1.9): a call to another repository's endpoint
    confidence: Literal["high", "low"] = "high"
    contract: str | None = None  # the contract a calls_http edge is under


class GraphView(BrainResult):
    nodes: list[GraphNode] = Field(default_factory=list)
    edges: list[GraphEdge] = Field(default_factory=list)


class DiffFile(BaseModel):
    path: str
    types: list[str] = Field(default_factory=list)
    lifecycle: str | None = None


class GraphDiff(BrainResult):
    repo: str = ""
    sha_a: str = ""
    sha_b: str = ""
    added: list[DiffFile] = Field(default_factory=list)
    removed: list[DiffFile] = Field(default_factory=list)
    changed: list[DiffFile] = Field(default_factory=list)


class DomainMapResult(BrainResult):
    domains: list[dict] = Field(default_factory=list)  # {"key", "classes": {lifecycle: count}}
    links: list[dict] = Field(default_factory=list)  # {"from", "to", "calls", "http_calls" (1.9)}
    tables: list[dict] = Field(default_factory=list)  # {"table", "domains"}


class SourceResult(BrainResult):
    repo: str = ""
    path: str = ""
    start_line: int = 1
    lines: list[str] = Field(default_factory=list)
    truncated: bool = False


class ResolveResult(BrainResult):
    found: dict[str, list[GraphNode]] = Field(default_factory=dict)


class CoverageMetric(BaseModel):
    key: str
    label: str
    value: str  # as shown, e.g. "93.4% of 51234"


class CoverageResult(BrainResult):
    """How well the graph covers a repository at its synced commit (numbers only): whether it can be relied on."""

    repo_id: str = ""
    sha: str | None = None
    metrics: list[CoverageMetric] = Field(default_factory=list)
    not_read_yet: list[dict] = Field(default_factory=list)  # {"what", "files"}: code present it doesn't read yet


class CodeMap(BrainResult):
    """The monolith's code as candidate bounded contexts, for discovery: clusters of classes that call one another and
    write the same tables, with the evidence for each; the code shared by all; tables written by several clusters."""

    repo_id: str = ""
    classes: int = 0
    clusters: list[dict] = Field(default_factory=list)  # id, hint, classes, central, packages, entry_points, ...
    shared: list[dict] = Field(default_factory=list)  # {name, fqn, used_by}
    shared_total: int = 0
    leftovers: int = 0
    hubs: list[dict] = Field(default_factory=list)  # {name, fqn, uses}: code that calls a large share of the code
    god_classes: list[dict] = Field(default_factory=list)  # {name, fqn, methods, clusters}: methods across clusters
    core_tables: list[str] = Field(default_factory=list)  # read all over (a weak sign of belonging)
    stats: dict = Field(default_factory=dict)  # numbers only: largest_share, modularity, ...
    contested_tables: list[dict] = Field(default_factory=list)  # {table, clusters}
    packages: list[dict] = Field(default_factory=list)  # every Java package: {package, classes}
    tables: list[dict] = Field(default_factory=list)  # every table the SQL uses: {table, written, writers}


class EntryPoints(BrainResult):
    """A domain's entry points (URLs, scheduled jobs, message listeners) with what each reaches: candidate features."""

    entries: list[dict] = Field(default_factory=list)  # kind, name, handler, writes, reads, sql, outside, citations
    total: int = 0


class DriftResult(BrainResult):
    """Where the code no longer fits the registered domains and features (each item has a stable `key`)."""

    unowned_packages: list[dict] = Field(default_factory=list)  # {key, package, classes}
    unowned_tables: list[dict] = Field(default_factory=list)  # {key, table, written_by}: written, no domain owns it
    broken_entry_points: list[dict] = Field(default_factory=list)  # {key, domain, feature, value}: matches no code
    uncovered_entry_points: list[dict] = Field(default_factory=list)  # {key, domain, name, handler, citations}
    foreign_writes: list[dict] = Field(default_factory=list)  # {key, table, owner, written_by}
    # contract 1.9: a provided contract's operation nothing answers; a call between domains no contract covers
    unserved_operations: list[dict] = Field(default_factory=list)  # {key, contract, provider, operation, expected_in}
    undeclared_calls: list[dict] = Field(default_factory=list)  # {key, caller, from_domain, to_domain, call, endpoint}


class ClusterMembers(BrainResult):
    """The code of code map clusters at a commit: {cluster: {"classes": [...], "methods": ["Class#method"]}}."""

    members: dict[str, dict] = Field(default_factory=dict)


class CodeOwners(BrainResult):
    """The domain owning the code at each reference ("path" or "path:line"): {ref: {domain, code, found}}."""

    owners: dict[str, dict] = Field(default_factory=dict)


class RepoRegistration(BaseModel):
    repo_id: str
    role: RepoRole = "service"
    domain: str | None = None
    url: str = ""
    path: str | None = None  # a copy the Code Brain can read (the Studio's mirror on a shared disk)
    branch: str | None = None  # the branch the project works on: what a repository never synced is indexed at (1.8)


class RepoReport(BrainResult):
    repos: list[dict] = Field(default_factory=list)  # {"repo_id", "url", "status": added|updated|failed, "message"}


TaskPack.model_rebuild()
