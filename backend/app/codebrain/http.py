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

from app.codebrain.models import (AnchorReport, BrainResult, BrainStatus, DomainAnchor, FeatureAnchor, FeaturePack,
                                  FeatureRef, FileRef, ImpactResult, ReuseResult, SyncTicket, TaskPack)

log = logging.getLogger(__name__)

NAME = "http"
TIMEOUT_SECONDS = 10.0


class HttpCodeBrain:
    name = NAME

    def __init__(self, url: str, token: str = "", timeout: float = TIMEOUT_SECONDS):
        if not url:
            raise ValueError("no Code Brain URL is set (codebrain_url)")
        self.url = url.rstrip("/")
        self.token = token
        self.timeout = timeout

    def _call(self, result: type[BrainResult], method: str, path: str, query: dict | None = None,
              body: BaseModel | dict | None = None, fallback: dict | None = None) -> BrainResult:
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
            with urllib.request.urlopen(request, timeout=self.timeout) as response:  # noqa: S310 - configured URL
                answer = json.loads(response.read() or b"{}")
            if not isinstance(answer, dict):
                raise ValueError("the answer is not a JSON object")
            answer.setdefault("provider", self.name)
            return result.model_validate({**(fallback or {}), **answer})
        except urllib.error.HTTPError as e:
            reason = f"HTTP {e.code}"
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            reason = str(getattr(e, "reason", e)) or type(e).__name__
        except (ValueError, ValidationError) as e:  # not JSON, or not the contract's shape
            reason = f"an answer that doesn't fit the contract ({str(e).splitlines()[0]})"
        log.warning("The code graph at %s didn't answer %s %s: %s", self.url, method, path, reason)
        return result(**(fallback or {}), provider=self.name, available=False,
                      message=f"The code graph didn't answer ({reason}): the agents search the code themselves")

    def feature_context(self, project: str, feature: FeatureRef, sha: str | None = None) -> FeaturePack:
        path = "/v1/features/{}/{}/context".format(*(urllib.parse.quote(p, safe="") for p in (feature.domain,
                                                                                              feature.key)))
        return self._call(FeaturePack, "GET", path, {"project": project, "sha": sha},
                          fallback={"feature": feature})

    def task_pack(self, project: str, run_id: str, stage: str, feature: FeatureRef,
                  sha: str | None = None) -> TaskPack:
        body = {"project": project, "run_id": run_id, "stage": stage, "feature": feature.model_dump(), "sha": sha}
        return self._call(TaskPack, "POST", "/v1/task-pack", body=body, fallback={"run_id": run_id, "stage": stage})

    def impact(self, project: str, feature: FeatureRef | None = None, files: list[FileRef] | None = None,
               sha: str | None = None) -> ImpactResult:
        body = {"project": project, "feature": feature.model_dump() if feature else None,
                "files": [f.model_dump() for f in files or []], "sha": sha}
        return self._call(ImpactResult, "POST", "/v1/impact", body=body, fallback={"files": list(files or [])})

    def reuse_check(self, project: str, capability: str, domain: str | None = None) -> ReuseResult:
        return self._call(ReuseResult, "GET", "/v1/reuse",
                          {"project": project, "capability": capability, "domain": domain})

    def sync(self, project: str, repo_id: str, sha: str) -> SyncTicket:
        return self._call(SyncTicket, "POST", "/v1/sync", body={"project": project, "repo_id": repo_id, "sha": sha},
                          fallback={"repo_id": repo_id, "sha": sha})

    def status(self, project: str) -> BrainStatus:
        return self._call(BrainStatus, "GET", "/v1/status", {"project": project})

    def register_anchors(self, project: str, domains: list[DomainAnchor],
                         features: list[FeatureAnchor]) -> AnchorReport:
        body = {"project": project, "domains": [d.model_dump() for d in domains],
                "features": [f.model_dump() for f in features]}
        return self._call(AnchorReport, "PUT", "/v1/anchors", body=body)
