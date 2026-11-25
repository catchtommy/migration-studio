"""contracts/codebrain/v1 over HTTP, plus repository registration (an admin's, not the Studio's)."""

import hmac

from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

from codebrain import config, indexer, query

app = FastAPI(title="Code Brain", version="1.0.0")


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


class FeatureAnchor(BaseModel):
    feature: FeatureRef
    name: str = ""
    entry_points: list[str] = Field(default_factory=list)
    tables: list[str] = Field(default_factory=list)


class Anchors(BaseModel):
    project: str
    domains: list[DomainAnchor]
    features: list[FeatureAnchor]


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


class RepoIn(BaseModel):
    project: str
    repo_id: str
    role: str
    path: str
    url: str = ""


guard = [Depends(authorised)]


@app.put("/v1/anchors", dependencies=guard)
def register_anchors(body: Anchors) -> dict:
    return query.register_anchors(body.project, [d.model_dump() for d in body.domains],
                                  [f.model_dump() for f in body.features])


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


@app.post("/v1/sync", dependencies=guard, status_code=202)
def sync(body: SyncAsk) -> dict:
    return query.sync(body.project, body.repo_id, body.sha)


@app.get("/v1/status", dependencies=guard)
def status(project: str) -> dict:
    return query.status(project)


@app.put("/admin/repos", dependencies=guard)
def add_repo(body: RepoIn) -> dict:
    try:
        indexer.add_repo(body.project, body.repo_id, body.path, body.role, body.url)
    except indexer.IndexingError as e:
        raise HTTPException(400, str(e)) from e
    return query.status(body.project)
