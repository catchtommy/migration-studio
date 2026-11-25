"""The project's code graph: where it stands, connecting the project's domains and features to it, a manual
re-sync of a repository."""

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from app import code_graph, projects
from app.auth import require
from app.codebrain import get_codebrain

router = APIRouter(prefix="/api/code-graph")


class SyncIn(BaseModel):
    repo_id: str
    sha: str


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
