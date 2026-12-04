"""contracts/codebrain/v1 over HTTP, plus repository registration (an admin's, not the Studio's)."""

import hmac
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

from codebrain import config, indexer, query, view



@asynccontextmanager
async def _lifespan(_app):
    query.warm_all()  # the whole-graph answers of every indexed project, in the background after a restart
    yield


app = FastAPI(title="Code Brain", version="1.0.0", lifespan=_lifespan)


def authorised(authorization: str | None = Header(default=None)) -> None:
    expected = config.token()
    if expected and not hmac.compare_digest(authorization or "", f"Bearer {expected}"):
        raise HTTPException(401, "A valid bearer token is required")


class FeatureRef(BaseModel):
    domain: str
    key: str


class FileRef(BaseModel):
    repo: str = ""
    path: str
    reason: str = ""


class DomainAnchor(BaseModel):
    key: str
    name: str = ""
    owned_packages: list[str] = Field(default_factory=list)
    owned_tables: list[str] = Field(default_factory=list)
    module_packages: list[str] = Field(default_factory=list)  # its modules in the monolith (domain, orchestrator)
    module_paths: list[str] = Field(default_factory=list)  # their folders in the monolith: these decide when given
    owned_classes: list[str] = Field(default_factory=list)  # found from the code map's clusters (fully qualified)
    owned_methods: list[str] = Field(default_factory=list)  # "Class#method" of classes split between domains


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
    """A contract between domains (since 1.9): what names the calls between repositories."""
    key: str
    provider: str
    kind: str = "api"
    status: str = "approved"  # proposed | approved | provided-by-monolith | provided-by-service | deprecated
    consumers: list[str] = Field(default_factory=list)
    operations: list[ContractOperation] = Field(default_factory=list)


class Anchors(BaseModel):
    project: str
    domains: list[DomainAnchor]
    features: list[FeatureAnchor]
    contracts: list[ContractAnchor] = Field(default_factory=list)


class TaskPackAsk(BaseModel):
    project: str
    run_id: str
    stage: str
    feature: FeatureRef
    sha: str | None = None


class ImpactAsk(BaseModel):
    project: str
    feature: FeatureRef | None = None
    files: list[FileRef] = Field(default_factory=list)
    sha: str | None = None


class SyncAsk(BaseModel):
    project: str
    repo_id: str
    sha: str
    current: bool = False  # the commit becomes the synced one even when it doesn't follow it (since 1.8)


class RepoIn(BaseModel):
    project: str
    repo_id: str
    role: str
    path: str
    url: str = ""
    domain: str | None = None  # the domain a service repository serves


class RepoRegistration(BaseModel):
    repo_id: str
    role: str = "service"
    domain: str | None = None
    url: str = ""
    path: str | None = None  # a copy this service can read; else it clones one from the URL
    branch: str | None = None  # the branch the project works on: indexed first instead of the default (since 1.8)


class ReposIn(BaseModel):
    project: str
    repos: list[RepoRegistration]


class ModuleStateIn(BaseModel):
    project: str
    state: str  # active | deprecated


guard = [Depends(authorised)]


@app.put("/v1/anchors", dependencies=guard)
def register_anchors(body: Anchors) -> dict:
    return query.register_anchors(body.project, [d.model_dump() for d in body.domains],
                                  [f.model_dump() for f in body.features],
                                  [c.model_dump() for c in body.contracts if c.kind == "api"])


@app.get("/v1/features/{domain}/{key}/context", dependencies=guard)
def feature_context(domain: str, key: str, project: str, sha: str | None = None) -> dict:
    return query.feature_context(project, domain, key, sha)


@app.post("/v1/task-pack", dependencies=guard)
def task_pack(body: TaskPackAsk) -> dict:
    return query.task_pack(body.project, body.run_id, body.stage, body.feature.model_dump(), body.sha)


@app.post("/v1/impact", dependencies=guard)
def impact(body: ImpactAsk) -> dict:
    return query.impact(body.project, body.feature.model_dump() if body.feature else None,
                        [f.model_dump() for f in body.files], body.sha)


@app.get("/v1/reuse", dependencies=guard)
def reuse(project: str, capability: str, domain: str | None = None) -> dict:
    return query.reuse_check(project, capability, domain)


@app.get("/v1/domains/{domain}/parity", dependencies=guard)
def parity(domain: str, project: str) -> dict:
    return query.parity(project, domain)


@app.put("/v1/domains/{domain}/module-state", dependencies=guard)
def module_state(domain: str, body: ModuleStateIn) -> dict:
    result = query.set_module_state(body.project, domain, body.state)
    if not result["available"]:
        raise HTTPException(422, result["message"])
    return result


# --- the Code Graph view (v1.1) ---------------------------------------------------------------------------------------

class ResolveAsk(BaseModel):
    project: str
    names: list[str]
    sha: str | None = None


def _list(value: str | None) -> list[str] | None:
    return [v for v in (value or "").split(",") if v] or None


@app.get("/v1/search", dependencies=guard)
def search(project: str, q: str, kinds: str | None = None, repo: str | None = None, limit: int = 50) -> dict:
    return view.search(project, q, _list(kinds), repo, max(1, min(limit, 200)))


@app.get("/v1/neighbors", dependencies=guard)
def neighbors(project: str, ref: str, direction: str = "both", kinds: str | None = None, hops: int = 1,
              sha: str | None = None) -> dict:
    if direction not in ("in", "out", "both"):
        raise HTTPException(422, "direction is in, out or both")
    return view.neighbors(project, ref, direction, _list(kinds), hops, sha)


@app.get("/v1/features/{domain}/{key}/subgraph", dependencies=guard)
def subgraph(domain: str, key: str, project: str, sha: str | None = None) -> dict:
    return view.subgraph(project, domain, key, sha)


@app.get("/v1/path", dependencies=guard)
def path(project: str, src: str, dst: str, max_hops: int = 8, kinds: str | None = None,
         undirected: bool = False) -> dict:
    return view.path(project, src, dst, max_hops, _list(kinds), undirected)


@app.get("/v1/diff", dependencies=guard)
def diff(project: str, repo: str, sha_a: str, sha_b: str) -> dict:
    return view.diff(project, repo, sha_a, sha_b)


@app.get("/v1/domain-map", dependencies=guard)
def domain_map(project: str) -> dict:
    return view.domain_map(project)


@app.get("/v1/source", dependencies=guard)
def source(project: str, ref: str) -> dict:
    return view.source(project, ref)


@app.post("/v1/resolve", dependencies=guard)
def resolve(body: ResolveAsk) -> dict:
    return view.resolve(body.project, body.names[:500], body.sha)


@app.post("/v1/sync", dependencies=guard, status_code=202)
def sync(body: SyncAsk) -> dict:
    return query.sync(body.project, body.repo_id, body.sha, current=body.current)


@app.get("/v1/status", dependencies=guard)
def status(project: str) -> dict:
    return query.status(project)


@app.put("/v1/repos", dependencies=guard)
def register_repos(body: ReposIn) -> dict:
    if any(r.role not in ("monolith", "service") for r in body.repos):
        raise HTTPException(422, "role is monolith or service")
    return query.register_repos(body.project, [r.model_dump() for r in body.repos])


@app.get("/v1/repos/{repo_id}/coverage", dependencies=guard)
def coverage(repo_id: str, project: str) -> dict:
    from codebrain import report
    return report.coverage(project, repo_id)


class EntryPointsAsk(BaseModel):
    project: str
    packages: list[str] = []
    files: list[str] = []
    clusters: list[str] = []  # the code map's cluster ids (at `sha`) the domain was made of
    sha: str | None = None


@app.get("/v1/discovery/code-map", dependencies=guard)
def code_map(project: str, sha: str | None = None) -> dict:
    from codebrain import discovery
    return discovery.code_map(project, sha)


class MembersAsk(BaseModel):
    project: str
    clusters: list[str]
    sha: str | None = None


class OwnersAsk(BaseModel):
    project: str
    refs: list[str]
    sha: str | None = None


@app.post("/v1/discovery/cluster-members", dependencies=guard)
def cluster_members(body: MembersAsk) -> dict:
    from codebrain import discovery
    return discovery.cluster_members(body.project, body.clusters, body.sha)


@app.post("/v1/owners", dependencies=guard)
def owners(body: OwnersAsk) -> dict:
    from codebrain import discovery
    return discovery.owners(body.project, body.refs, body.sha)


@app.get("/v1/links", dependencies=guard)
def calls_between_repositories(project: str) -> dict:
    """The calls between the project's repositories (HTTP, matched to the endpoints that answer them), each with
    the contract it is under, and the contract gaps (since 1.9)."""
    from codebrain import links
    return links.links(project)


@app.get("/v1/discovery/drift", dependencies=guard)
def drift(project: str, sha: str | None = None) -> dict:
    from codebrain import discovery
    return discovery.drift(project, sha)


@app.post("/v1/discovery/entry-points", dependencies=guard)
def entry_points(body: EntryPointsAsk) -> dict:
    from codebrain import discovery
    return discovery.entry_points(body.project, body.packages, body.files, body.sha, body.clusters)


@app.put("/admin/repos", dependencies=guard)
def add_repo(body: RepoIn) -> dict:
    try:
        indexer.add_repo(body.project, body.repo_id, body.path, body.role, body.url, body.domain)
    except indexer.IndexingError as e:
        raise HTTPException(400, str(e)) from e
    return query.status(body.project)
