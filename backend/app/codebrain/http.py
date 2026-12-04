"""A Code Brain service reached over HTTP, by the contract in contracts/codebrain/v1/openapi.yaml: our own local
Code Brain, or a third party's that answers the same contract. A call that fails (unreachable, timed out, an error,
an answer that doesn't fit the contract) never fails the run: it comes back as an answer without a graph
(available=False) saying why, and the stage goes on searching the code itself."""

import json
import logging
import urllib.error
import urllib.parse
import urllib.request

from pydantic import BaseModel, ValidationError

from app.codebrain.models import (AnchorReport, ContractAnchor, BrainResult, BrainStatus, ClusterMembers, CodeMap, CodeOwners, CoverageResult, DriftResult, EntryPoints, DomainAnchor, DomainMapResult, GraphDiff,
                                  GraphView, RepoReport, ResolveResult, SourceResult, FeatureAnchor, FeaturePack,
                                  FeatureRef, FileRef, ImpactResult, ModuleStateResult, ParityResult, ReuseResult,
                                  SyncTicket, TaskPack)

log = logging.getLogger(__name__)

NAME = "http"
TIMEOUT_SECONDS = 10.0  # quick answers: status, a sync ticket, a module state
VIEW_TIMEOUT_SECONDS = 30.0  # the Code Graph view's walks and a feature's slice: bounded, but a remote database is slow
COVERAGE_TIMEOUT_SECONDS = 120.0  # answers over a whole repository (coverage, the code map, drift, the domain map,
# resolving or placing many names), worked out once per commit and kept (the Code Brain also works them out after a sync)


class HttpCodeBrain:
    name = NAME

    def __init__(self, url: str, token: str = "", timeout: float = TIMEOUT_SECONDS):
        if not url:
            raise ValueError("no Code Brain URL is set (codebrain_url)")
        self.url = url.rstrip("/")
        self.token = token
        self.timeout = timeout

    def _call(self, result: type[BrainResult], method: str, path: str, query: dict | None = None,
              body: BaseModel | dict | None = None, fallback: dict | None = None,
              timeout: float | None = None) -> BrainResult:
        """One call of the contract. `fallback`: the fields the result needs when the service gives none."""
        url = self.url + path
        if query:
            url += "?" + urllib.parse.urlencode({k: v for k, v in query.items() if v is not None})
        data = None
        headers = {"Accept": "application/json"}
        if body is not None:
            payload = body.model_dump(mode="json") if isinstance(body, BaseModel) else body
            data = json.dumps(payload).encode()
            headers["Content-Type"] = "application/json"
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        request = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=timeout or self.timeout) as response:  # noqa: S310
                answer = json.loads(response.read() or b"{}")
            if not isinstance(answer, dict):
                raise ValueError("the answer is not a JSON object")
            answer.setdefault("provider", self.name)
            return result.model_validate({**(fallback or {}), **answer})
        except urllib.error.HTTPError as e:
            reason = f"HTTP {e.code}"
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            cause = getattr(e, "reason", e)
            if isinstance(e, TimeoutError) or isinstance(cause, TimeoutError) or "timed out" in str(cause):
                reason = (f"no answer within {round(timeout or self.timeout)} s: a large graph is still being "
                          "worked out; try again shortly")
            else:
                reason = str(cause) or type(e).__name__
        except (ValueError, ValidationError) as e:  # not JSON, or not the contract's shape
            reason = f"an answer that doesn't fit the contract ({str(e).splitlines()[0]})"
        log.warning("The code graph at %s didn't answer %s %s: %s", self.url, method, path, reason)
        return result(**(fallback or {}), provider=self.name, available=False,
                      message=f"The code graph didn't answer ({reason}): the agents search the code themselves")

    def feature_context(self, project: str, feature: FeatureRef, sha: str | None = None) -> FeaturePack:
        path = "/v1/features/{}/{}/context".format(*(urllib.parse.quote(p, safe="") for p in (feature.domain,
                                                                                              feature.key)))
        return self._call(FeaturePack, "GET", path, {"project": project, "sha": sha},
                          fallback={"feature": feature}, timeout=VIEW_TIMEOUT_SECONDS)

    def task_pack(self, project: str, run_id: str, stage: str, feature: FeatureRef,
                  sha: str | None = None) -> TaskPack:
        body = {"project": project, "run_id": run_id, "stage": stage, "feature": feature.model_dump(), "sha": sha}
        return self._call(TaskPack, "POST", "/v1/task-pack", body=body, fallback={"run_id": run_id, "stage": stage},
                          timeout=VIEW_TIMEOUT_SECONDS)

    def impact(self, project: str, feature: FeatureRef | None = None, files: list[FileRef] | None = None,
               sha: str | None = None) -> ImpactResult:
        body = {"project": project, "feature": feature.model_dump() if feature else None,
                "files": [f.model_dump(include={"repo", "path", "reason"}) for f in files or []], "sha": sha}
        return self._call(ImpactResult, "POST", "/v1/impact", body=body, fallback={"files": list(files or [])},
                          timeout=VIEW_TIMEOUT_SECONDS)

    def reuse_check(self, project: str, capability: str, domain: str | None = None) -> ReuseResult:
        return self._call(ReuseResult, "GET", "/v1/reuse",
                          {"project": project, "capability": capability, "domain": domain})

    def sync(self, project: str, repo_id: str, sha: str, current: bool = False) -> SyncTicket:
        body = {"project": project, "repo_id": repo_id, "sha": sha, **({"current": True} if current else {})}
        return self._call(SyncTicket, "POST", "/v1/sync", body=body, fallback={"repo_id": repo_id, "sha": sha})

    def status(self, project: str) -> BrainStatus:
        return self._call(BrainStatus, "GET", "/v1/status", {"project": project})

    def register_anchors(self, project: str, domains: list[DomainAnchor],
                         features: list[FeatureAnchor], contracts: list[ContractAnchor] | None = None) -> AnchorReport:
        body = {"project": project, "domains": [d.model_dump() for d in domains],
                "features": [f.model_dump() for f in features],
                **({"contracts": [c.model_dump() for c in contracts]} if contracts else {})}
        return self._call(AnchorReport, "PUT", "/v1/anchors", body=body, timeout=COVERAGE_TIMEOUT_SECONDS)

    def register_repos(self, project, repos) -> RepoReport:
        return self._call(RepoReport, "PUT", "/v1/repos",
                          body={"project": project, "repos": [r.model_dump() for r in repos]})

    def code_map(self, project: str, sha: str | None = None) -> CodeMap:
        return self._call(CodeMap, "GET", "/v1/discovery/code-map", {"project": project, "sha": sha},
                          timeout=COVERAGE_TIMEOUT_SECONDS)

    def entry_points(self, project, packages=None, files=None, sha=None, clusters=None) -> EntryPoints:
        body = {"project": project, "packages": list(packages or []), "files": list(files or []), "sha": sha}
        if clusters:
            body["clusters"] = list(clusters)
        return self._call(EntryPoints, "POST", "/v1/discovery/entry-points", body=body,
                          timeout=COVERAGE_TIMEOUT_SECONDS)

    def cluster_members(self, project, clusters, sha=None) -> ClusterMembers:
        return self._call(ClusterMembers, "POST", "/v1/discovery/cluster-members",
                          body={"project": project, "clusters": list(clusters), "sha": sha},
                          timeout=COVERAGE_TIMEOUT_SECONDS)

    def owners(self, project, refs, sha=None) -> CodeOwners:
        return self._call(CodeOwners, "POST", "/v1/owners", body={"project": project, "refs": list(refs), "sha": sha},
                          timeout=COVERAGE_TIMEOUT_SECONDS)

    def drift(self, project: str, sha: str | None = None) -> DriftResult:
        answer = self._call(DriftResult, "GET", "/v1/discovery/drift", {"project": project, "sha": sha},
                            timeout=COVERAGE_TIMEOUT_SECONDS)
        if not answer.available and "HTTP 404" in answer.message:  # a provider without it (before v1.5)
            answer.message = "This code graph doesn't report drift"
        return answer

    def coverage(self, project: str, repo_id: str) -> CoverageResult:
        path = f"/v1/repos/{urllib.parse.quote(repo_id, safe='')}/coverage"
        answer = self._call(CoverageResult, "GET", path, {"project": project}, fallback={"repo_id": repo_id},
                            timeout=COVERAGE_TIMEOUT_SECONDS)
        if not answer.available and "HTTP 404" in answer.message:  # a provider without the figures (before v1.3)
            answer.message = "This code graph doesn't report coverage"
        return answer

    def check(self, project: str) -> dict:
        """Test the connection: reachable, the token accepted, the contract version it answers, how long it took."""
        import time

        started = time.monotonic()
        request = urllib.request.Request(f"{self.url}/v1/status?{urllib.parse.urlencode({'project': project})}",
                                         headers={"Accept": "application/json",
                                                  **({"Authorization": f"Bearer {self.token}"} if self.token else {})})
        out = {"url": self.url, "reachable": False, "token_accepted": None, "contract_version": None,
               "milliseconds": None, "message": ""}
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:  # noqa: S310 - configured URL
                answer = json.loads(response.read() or b"{}")
            out.update(reachable=True, token_accepted=True,
                       contract_version=answer.get("contract_version") if isinstance(answer, dict) else None)
            if not isinstance(answer, dict) or "available" not in answer:
                out["message"] = "It answered, but not as the code graph contract does: check the URL"
        except urllib.error.HTTPError as e:
            out["reachable"] = True
            if e.code in (401, 403):
                out.update(token_accepted=False, message=f"The token wasn't accepted (HTTP {e.code})")
            else:
                out["message"] = f"It answered HTTP {e.code}: check the URL"
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as e:
            out["message"] = f"Couldn't reach it: {getattr(e, 'reason', e)}"
        out["milliseconds"] = round((time.monotonic() - started) * 1000)
        return out

    def parity(self, project: str, domain: str) -> ParityResult:
        path = f"/v1/domains/{urllib.parse.quote(domain, safe='')}/parity"
        return self._call(ParityResult, "GET", path, {"project": project}, fallback={"domain": domain},
                          timeout=VIEW_TIMEOUT_SECONDS)

    def set_module_state(self, project: str, domain: str, state: str) -> ModuleStateResult:
        path = f"/v1/domains/{urllib.parse.quote(domain, safe='')}/module-state"
        return self._call(ModuleStateResult, "PUT", path, body={"project": project, "state": state},
                          fallback={"domain": domain})

    # --- the Code Graph view (contract v1.1) -------------------------------------------------------------------
    @staticmethod
    def _csv(values: list[str] | None) -> str | None:
        return ",".join(values) if values else None

    def search(self, project, q, kinds=None, repo=None, limit=50) -> GraphView:
        return self._call(GraphView, "GET", "/v1/search", {"project": project, "q": q, "kinds": self._csv(kinds),
                                                            "repo": repo, "limit": limit}, timeout=VIEW_TIMEOUT_SECONDS)

    def neighbors(self, project, ref, direction="both", kinds=None, hops=1, sha=None) -> GraphView:
        return self._call(GraphView, "GET", "/v1/neighbors", {"project": project, "ref": ref, "direction": direction,
                                                               "kinds": self._csv(kinds), "hops": hops, "sha": sha},
                          timeout=VIEW_TIMEOUT_SECONDS)

    def subgraph(self, project, feature, sha=None) -> GraphView:
        path = "/v1/features/{}/{}/subgraph".format(*(urllib.parse.quote(p, safe="") for p in (feature.domain,
                                                                                               feature.key)))
        return self._call(GraphView, "GET", path, {"project": project, "sha": sha}, timeout=VIEW_TIMEOUT_SECONDS)

    def path(self, project, src, dst, max_hops=8, kinds=None, undirected=False) -> GraphView:
        return self._call(GraphView, "GET", "/v1/path", {"project": project, "src": src, "dst": dst,
                                                          "max_hops": max_hops, "kinds": self._csv(kinds),
                                                          "undirected": str(undirected).lower()},
                          timeout=VIEW_TIMEOUT_SECONDS)

    def diff(self, project, repo, sha_a, sha_b) -> GraphDiff:
        return self._call(GraphDiff, "GET", "/v1/diff", {"project": project, "repo": repo, "sha_a": sha_a,
                                                          "sha_b": sha_b}, timeout=VIEW_TIMEOUT_SECONDS)

    def domain_map(self, project) -> DomainMapResult:
        return self._call(DomainMapResult, "GET", "/v1/domain-map", {"project": project},
                          timeout=COVERAGE_TIMEOUT_SECONDS)

    def source(self, project, ref) -> SourceResult:
        return self._call(SourceResult, "GET", "/v1/source", {"project": project, "ref": ref},
                          timeout=VIEW_TIMEOUT_SECONDS)

    def resolve(self, project, names, sha=None) -> ResolveResult:
        return self._call(ResolveResult, "POST", "/v1/resolve", body={"project": project, "names": names, "sha": sha},
                          timeout=COVERAGE_TIMEOUT_SECONDS)
