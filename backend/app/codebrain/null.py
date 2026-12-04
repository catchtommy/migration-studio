"""No code graph connected: every answer says so (available=False), and stages work as they always have, the
agents searching the code with their own tools. Also what the Studio falls back to when a connected Code Brain
can't answer."""

from app.codebrain.models import (AnchorReport, ContractAnchor, BrainStatus, ClusterMembers, CodeMap, CodeOwners, CoverageResult, DriftResult, EntryPoints, DomainAnchor, DomainMapResult, GraphDiff, GraphView,
                                  RepoReport, ResolveResult, SourceResult, FeatureAnchor, FeaturePack, FeatureRef,
                                  FileRef, ImpactResult, ModuleStateResult, ParityResult, ReuseResult, SyncTicket,
                                  TaskPack)

NAME = "none"
MESSAGE = "No code graph is connected: the agents search the code themselves"


class NullCodeBrain:
    name = NAME

    def __init__(self, message: str = MESSAGE):
        self.message = message  # why there is no graph (none set up, or the connected one failed)

    def _base(self) -> dict:
        return {"provider": self.name, "available": False, "message": self.message}

    def feature_context(self, project: str, feature: FeatureRef, sha: str | None = None) -> FeaturePack:
        return FeaturePack(**self._base(), feature=feature)

    def task_pack(self, project: str, run_id: str, stage: str, feature: FeatureRef,
                  sha: str | None = None) -> TaskPack:
        return TaskPack(**self._base(), run_id=run_id, stage=stage)

    def impact(self, project: str, feature: FeatureRef | None = None, files: list[FileRef] | None = None,
               sha: str | None = None) -> ImpactResult:
        # Only what the caller already knows: the files it names (no callers or hotspots without a graph)
        return ImpactResult(**self._base(), files=list(files or []))

    def reuse_check(self, project: str, capability: str, domain: str | None = None) -> ReuseResult:
        return ReuseResult(**self._base())

    def sync(self, project: str, repo_id: str, sha: str, current: bool = False) -> SyncTicket:
        return SyncTicket(**self._base(), accepted=False, repo_id=repo_id, sha=sha)

    def status(self, project: str) -> BrainStatus:
        return BrainStatus(**self._base())

    def register_anchors(self, project: str, domains: list[DomainAnchor],
                         features: list[FeatureAnchor], contracts: list[ContractAnchor] | None = None) -> AnchorReport:
        return AnchorReport(**self._base(), registered=0)

    def register_repos(self, project, repos) -> RepoReport:
        return RepoReport(**self._base())

    def code_map(self, project: str, sha: str | None = None) -> CodeMap:
        return CodeMap(**self._base())

    def entry_points(self, project, packages=None, files=None, sha=None, clusters=None) -> EntryPoints:
        return EntryPoints(**self._base())

    def cluster_members(self, project, clusters, sha=None) -> ClusterMembers:
        return ClusterMembers(**self._base())

    def owners(self, project, refs, sha=None) -> CodeOwners:
        return CodeOwners(**self._base())

    def drift(self, project: str, sha: str | None = None) -> DriftResult:
        return DriftResult(**self._base())

    def coverage(self, project: str, repo_id: str) -> CoverageResult:
        return CoverageResult(**self._base(), repo_id=repo_id)

    def parity(self, project: str, domain: str) -> ParityResult:
        return ParityResult(**self._base(), domain=domain)

    def set_module_state(self, project: str, domain: str, state: str) -> ModuleStateResult:
        return ModuleStateResult(**self._base(), domain=domain)

    def search(self, project, q, kinds=None, repo=None, limit=50) -> GraphView:
        return GraphView(**self._base())

    def neighbors(self, project, ref, direction="both", kinds=None, hops=1, sha=None) -> GraphView:
        return GraphView(**self._base())

    def subgraph(self, project, feature, sha=None) -> GraphView:
        return GraphView(**self._base())

    def path(self, project, src, dst, max_hops=8, kinds=None, undirected=False) -> GraphView:
        return GraphView(**self._base())

    def diff(self, project, repo, sha_a, sha_b) -> GraphDiff:
        return GraphDiff(**self._base())

    def domain_map(self, project) -> DomainMapResult:
        return DomainMapResult(**self._base())

    def source(self, project, ref) -> SourceResult:
        return SourceResult(**self._base())

    def resolve(self, project, names, sha=None) -> ResolveResult:
        return ResolveResult(**self._base())
