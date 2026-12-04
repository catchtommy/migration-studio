"""The one way the Studio reaches a Code Brain. Stages, gates and agent tools call these methods only; which
service answers (none, our own, a third party's) is the project's `codebrain_provider` setting. Nothing in the
Studio reads a Code Brain's storage or imports its code, so a provider can be swapped or removed without changing
the workflow (contracts/codebrain/v1/openapi.yaml is the same contract over HTTP)."""

from typing import Protocol, runtime_checkable

from app.codebrain.models import (AnchorReport, ContractAnchor, BrainStatus, ClusterMembers, CodeMap, CodeOwners, CoverageResult, DriftResult, EntryPoints, DomainAnchor, DomainMapResult, GraphDiff, GraphView,
                                  RepoRegistration, RepoReport, ResolveResult, SourceResult, FeatureAnchor, FeaturePack, FeatureRef,
                                  FileRef, ImpactResult, ModuleState, ModuleStateResult, ParityResult, ReuseResult,
                                  SyncTicket, TaskPack)


@runtime_checkable
class CodeBrain(Protocol):
    name: str  # the provider, as the setting names it

    def feature_context(self, project: str, feature: FeatureRef, sha: str | None = None) -> FeaturePack:
        """A feature's legacy code from its entry points down to the SQL and tables (a run's analysis)."""
        ...

    def task_pack(self, project: str, run_id: str, stage: str, feature: FeatureRef,
                  sha: str | None = None) -> TaskPack:
        """What a step of a run needs from the legacy and the merged target code."""
        ...

    def impact(self, project: str, feature: FeatureRef | None = None, files: list[FileRef] | None = None,
               sha: str | None = None) -> ImpactResult:
        """Callers, cross-domain reach and hotspots of a feature or of files: what a run reserves before it
        changes code."""
        ...

    def reuse_check(self, project: str, capability: str, domain: str | None = None) -> ReuseResult:
        """APIs that already exist in the migrated code for a capability (a design reuses them)."""
        ...

    def sync(self, project: str, repo_id: str, sha: str, current: bool = False) -> SyncTicket:
        """Bring the graph of a repository up to a commit (CI calls this after a merge; also a manual re-sync).
        `current`: the commit becomes the graph's synced one even when it doesn't follow it (the project's branch,
        after another branch was synced; contract 1.8)."""
        ...

    def status(self, project: str) -> BrainStatus:
        """The commit each repository's graph was last synced to."""
        ...

    def register_anchors(self, project: str, domains: list[DomainAnchor],
                         features: list[FeatureAnchor], contracts: list[ContractAnchor] | None = None) -> AnchorReport:
        """Tell the graph the project's domains and features (after discovery, a feature move, or when connecting
        a project discovered before). Replaces the earlier registration; idempotent."""
        ...

    def register_repos(self, project: str, repos: list[RepoRegistration]) -> RepoReport:
        """Tell the graph the repositories the Studio knows (each domain's services), so it indexes and follows them."""
        ...

    def code_map(self, project: str, sha: str | None = None) -> CodeMap:
        """The monolith's code as candidate bounded contexts, for discovery (contract v1.4; optional)."""
        ...

    def entry_points(self, project: str, packages: list[str] | None = None, files: list[str] | None = None,
                     sha: str | None = None, clusters: list[str] | None = None) -> EntryPoints:
        """A domain's entry points with what each reaches (v1.4; optional): those of the code map's `clusters` at
        `sha` (v1.6), and those whose handlers are in `packages` or `files`."""
        ...

    def cluster_members(self, project: str, clusters: list[str], sha: str | None = None) -> ClusterMembers:
        """The classes and methods of code map clusters at `sha` (contract v1.7; optional)."""
        ...

    def owners(self, project: str, refs: list[str], sha: str | None = None) -> CodeOwners:
        """The domain owning the code at each "path" or "path:line" (contract v1.7; optional)."""
        ...

    def drift(self, project: str, sha: str | None = None) -> DriftResult:
        """Where the monolith's code no longer fits the registered domains and features (contract v1.5; optional)."""
        ...

    def coverage(self, project: str, repo_id: str) -> CoverageResult:
        """How well the graph covers a repository at its synced commit (contract v1.3; optional for a provider)."""
        ...

    def parity(self, project: str, domain: str) -> ParityResult:
        """The domain module's endpoints paired with its service's (parity tests, the canary switch)."""
        ...

    def set_module_state(self, project: str, domain: str, state: ModuleState) -> ModuleStateResult:
        """The domain's module is deprecated (all traffic on its service: code to delete), or active again."""
        ...

    # --- the Code Graph view (contract v1.1): nodes are named by refs, "<repo_id>:<node id>" ------------------------
    def search(self, project: str, q: str, kinds: list[str] | None = None, repo: str | None = None,
               limit: int = 50) -> GraphView:
        ...

    def neighbors(self, project: str, ref: str, direction: str = "both", kinds: list[str] | None = None,
                  hops: int = 1, sha: str | None = None) -> GraphView:
        ...

    def subgraph(self, project: str, feature: FeatureRef, sha: str | None = None) -> GraphView:
        ...

    def path(self, project: str, src: str, dst: str, max_hops: int = 8, kinds: list[str] | None = None,
             undirected: bool = False) -> GraphView:
        ...

    def diff(self, project: str, repo: str, sha_a: str, sha_b: str) -> GraphDiff:
        ...

    def domain_map(self, project: str) -> DomainMapResult:
        ...

    def source(self, project: str, ref: str) -> SourceResult:
        ...

    def resolve(self, project: str, names: list[str], sha: str | None = None) -> ResolveResult:
        """The code each name in a document points to (trace links)."""
        ...
