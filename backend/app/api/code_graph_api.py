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


@router.get("/view/source")
def view_source(ref: str) -> dict:
    project = projects.current()
    return _graph(project).source(project, ref).model_dump(mode="json")


@router.get("/view/features/{domain}/{key}/trace")
def view_trace(domain: str, key: str) -> dict:
    """The feature's requirements, rules and messages followed from the legacy code to the module, the service and
    the tests, from its latest run's approved documents (app/code_traces.py). Without a graph: the names, unresolved."""
    return code_traces.build(projects.current(), domain, key)
