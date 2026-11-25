"""No code graph connected: every answer says so (available=False), and stages work as they always have, the
agents searching the code with their own tools. Also what the Studio falls back to when a connected Code Brain
can't answer."""

from app.codebrain.models import (AnchorReport, BrainStatus, DomainAnchor, FeatureAnchor, FeaturePack, FeatureRef,
                                  FileRef, ImpactResult, ReuseResult, SyncTicket, TaskPack)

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

    def sync(self, project: str, repo_id: str, sha: str) -> SyncTicket:
        return SyncTicket(**self._base(), accepted=False, repo_id=repo_id, sha=sha)

    def status(self, project: str) -> BrainStatus:
        return BrainStatus(**self._base())

    def register_anchors(self, project: str, domains: list[DomainAnchor],
                         features: list[FeatureAnchor]) -> AnchorReport:
        return AnchorReport(**self._base(), registered=0)
