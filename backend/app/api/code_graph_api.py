"""The project's code graph: where it stands, connecting the project's domains and features to it, a manual
re-sync of a repository."""

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from app import code_graph, code_traces, projects
from app.codebrain.models import FeatureRef
from app.auth import require
from app.codebrain import get_codebrain

router = APIRouter(prefix="/api/code-graph")


class SyncIn(BaseModel):
    repo_id: str
    sha: str


class ModuleStateIn(BaseModel):
    state: Literal["active", "deprecated"]


@router.get("")
def code_graph_state() -> dict:
    return code_graph.state(projects.current())


@router.post("/connect", dependencies=[Depends(require("domains.manage"))])
def connect() -> dict:
    """Register the project's domains and features with its graph now (a project discovered before it had one,
    or after the graph was rebuilt); returns what matched no code."""
    project = projects.current()
    if not code_graph.enabled(project):
        raise HTTPException(409, "No code graph is set for this project: choose one in the project's settings")
    code_graph.register(project)
    return code_graph.state(project)


@router.post("/sync", dependencies=[Depends(require("domains.manage"))])
def sync(body: SyncIn) -> dict:
    """Ask the graph to bring a repository up to a commit (when the CI step after a merge failed)."""
    project = projects.current()
    if not code_graph.enabled(project):
        raise HTTPException(409, "No code graph is set for this project")
    return get_codebrain(project).sync(project, body.repo_id, body.sha).model_dump(mode="json")


@router.get("/check", dependencies=[Depends(require("domains.manage"))])
def check() -> dict:
    """Test the connection: reachable, the token accepted, the contract version it answers."""
    project = projects.current()
    if not code_graph.enabled(project):
        raise HTTPException(409, "No code graph is set for this project")
    return code_graph.check(project)


@router.post("/repos/{repo_id}/sync", status_code=202)
def sync_now(repo_id: str, user=Depends(require("domains.manage"))) -> dict:
    """Bring a repository's graph up to the project's branch now (the Studio's mirror is fetched first); the
    repository's status shows how it goes."""
    project = projects.current()
    if not code_graph.enabled(project):
        raise HTTPException(409, "No code graph is set for this project")
    code_graph.sync_now(project, repo_id, user.id)
    return {"accepted": True, "repo_id": repo_id}


@router.get("/repos/{repo_id}/coverage", dependencies=[Depends(require("domains.manage"))])
def coverage(repo_id: str) -> dict:
    """How well the graph covers the repository at its synced commit (numbers only)."""
    project = projects.current()
    return _graph(project).coverage(project, repo_id).model_dump(mode="json")


def _graph(project: str):
    if not code_graph.enabled(project):
        raise HTTPException(409, "No code graph is set for this project")
    return get_codebrain(project)


@router.get("/domains/{domain}/parity")
def parity(domain: str) -> dict:
    """The domain module's endpoints in the monolith paired with its service's, and what one side lacks."""
    project = projects.current()
    return _graph(project).parity(project, domain).model_dump(mode="json")


@router.put("/domains/{domain}/module-state", dependencies=[Depends(require("domains.manage"))])
def module_state(domain: str, body: ModuleStateIn) -> dict:
    """All of the domain's traffic is on its service (deprecated: the module is code to delete, no longer offered for
    reuse), or the module is active again (the canary rolled back)."""
    project = projects.current()
    result = _graph(project).set_module_state(project, domain, body.state)
    if not result.available:
        raise HTTPException(502, result.message or "The code graph didn't record it")
    return result.model_dump(mode="json")


# --- the Code Graph view: what the graph answers, as the page asks it ------------------------------------------------

def _csv(value: str | None) -> list[str] | None:
    return [v for v in (value or "").split(",") if v] or None


@router.get("/view/search")
def view_search(q: str, kinds: str | None = None, repo: str | None = None, limit: int = 50) -> dict:
    project = projects.current()
    return _graph(project).search(project, q, _csv(kinds), repo, limit).model_dump(mode="json")


@router.get("/view/neighbors")
def view_neighbors(ref: str, direction: str = "both", kinds: str | None = None, hops: int = 1,
                   sha: str | None = None) -> dict:
    project = projects.current()
    return _graph(project).neighbors(project, ref, direction, _csv(kinds), hops, sha).model_dump(mode="json")


@router.get("/view/features/{domain}/{key}/flow")
def view_flow(domain: str, key: str, sha: str | None = None) -> dict:
    project = projects.current()
    return _graph(project).subgraph(project, FeatureRef(domain=domain, key=key), sha).model_dump(mode="json")


@router.get("/view/path")
def view_path(src: str, dst: str, max_hops: int = 8, kinds: str | None = None, undirected: bool = False) -> dict:
    project = projects.current()
    return _graph(project).path(project, src, dst, max_hops, _csv(kinds), undirected).model_dump(mode="json")


@router.get("/view/diff")
def view_diff(repo: str, sha_a: str, sha_b: str) -> dict:
    project = projects.current()
    return _graph(project).diff(project, repo, sha_a, sha_b).model_dump(mode="json")


@router.get("/view/domain-map")
def view_domain_map() -> dict:
    project = projects.current()
    return _graph(project).domain_map(project).model_dump(mode="json")


class KnownIn(BaseModel):
    keys: list[str]
    known: bool = True


@router.get("/drift")
def drift() -> dict:
    """Where the latest synced code no longer fits the approved domains and features, reviewed items aside."""
    project = projects.current()
    _graph(project)
    return code_graph.drift(project)


@router.post("/drift/known")
def mark_known(body: KnownIn, user=Depends(require("domains.manage"))) -> dict:
    """Mark drift items as reviewed (shared code, out of scope, accepted), or not any more."""
    project = projects.current()
    code_graph.mark_known(project, body.keys[:2000], body.known, user.username)
    return code_graph.drift(project)


@router.get("/view/code-map")
def view_code_map(sha: str | None = None) -> dict:
    """The monolith's code clustered into candidate bounded contexts: the evidence discovery starts from (at an
    indexed commit `sha`: a domain's clusters are those of the code map its discovery was given)."""
    project = projects.current()
    return _graph(project).code_map(project, sha).model_dump(mode="json")


@router.get("/domains/{domain}/clusters")
def domain_clusters(domain: str) -> dict:
    """The code map clusters the approved bounded contexts made the domain of, as they were at that code map's
    commit, and whether the graph has moved on since (cluster ids are a commit's)."""
    from app import discovery_store

    project = projects.current()
    ids, sha = discovery_store.domain_clusters(project, domain)
    out = {"available": False, "domain": domain, "ids": ids, "sha": sha, "current_sha": None, "stale": False,
           "clusters": [], "missing": [], "message": ""}
    if not ids:
        out["message"] = "No clusters: this domain wasn't found from the code map (made by hand, or discovered " \
                         "without a code graph)"
        return out
    brain = _graph(project)
    current = next((r.synced_sha for r in brain.status(project).repos if r.role == "monolith"), None)
    m = brain.code_map(project, sha)
    if not m.available or (sha and m.graph_sha != sha):  # that commit's index is gone: other ids, don't mislead
        out["message"] = (f"The code map of {sha[:10] if sha else 'that commit'} isn't available any more"
                          + (f" ({m.message})" if m.message and not m.available else ""))
        return out
    found = {c["id"]: c for c in m.clusters}
    out.update(available=True, current_sha=current, stale=bool(current and sha and current != sha),
               clusters=[found[i] for i in ids if i in found], missing=[i for i in ids if i not in found])
    return out


@router.get("/view/source")
def view_source(ref: str) -> dict:
    project = projects.current()
    return _graph(project).source(project, ref).model_dump(mode="json")


@router.get("/view/features/{domain}/{key}/trace")
def view_trace(domain: str, key: str) -> dict:
    """The feature's requirements, rules and messages followed from the legacy code to the module, the service and
    the tests, from its latest run's approved documents (app/code_traces.py). Without a graph: the names, unresolved."""
    return code_traces.build(projects.current(), domain, key)
