"""Keeping the project's code graph (app/codebrain) in step with its domains and features. The graph anchors what
it knows on them: a domain's packages and tables, a feature's entry points. Whenever those change (a discovery gate
approved, a feature added, edited, moved or deleted, a domain edited) the whole list is registered again, in the
background and after the change is saved; a project discovered before it had a graph is connected the same way.
Registration replaces the earlier one, so registering twice is harmless.

What the graph said back (how many it registered, which entry points, packages and tables matched no code) is kept
in code_graph_state for the Domains and Settings pages. Without a graph (provider "none") nothing happens."""

import logging
import threading

from sqlalchemy import select

from app import projects, settings_store
from app.codebrain import get_codebrain
from app.codebrain.models import (AnchorReport, BrainStatus, DomainAnchor, FeatureAnchor, FeatureRef,
                                  RepoRegistration)
from app.db.models import CodeGraphState, Domain, Feature
from app.db.session import session_scope

log = logging.getLogger(__name__)

# The project settings the domains' anchors are worked out from: a change registers them again (a new graph, the
# modules' folders or packages renamed)
ANCHOR_SETTINGS = ("codebrain_provider", "codebrain_url", "base_package_prefix", "domain_module_dir_pattern",
                   "orchestrator_module_dir_pattern")
DELAY_SECONDS = 2.0  # changes made together (a feature list approved, several edits) are registered once
RESERVED = {"_monolith"}  # discovery's own domain, not a business domain

_timers: dict[str, threading.Timer] = {}
_timers_lock = threading.Lock()


def enabled(project: str) -> bool:
    return (settings_store.get_project(project).get("codebrain_provider") or "none") != "none"


def anchors(project: str) -> tuple[list[DomainAnchor], list[FeatureAnchor]]:
    """The project's domains and features as the graph is told them."""
    with session_scope() as s:
        domains = [DomainAnchor(key=d.key, name=d.name or "", owned_packages=list(d.owned_packages or []),
                                owned_tables=list(d.owned_tables or []), module_packages=_module_packages(project, d.key),
                                module_paths=_module_paths(project, d.key))
                   for d in s.scalars(select(Domain).where(Domain.project == project)) if d.key not in RESERVED]
        keys = {d.key for d in domains}
        features = [FeatureAnchor(feature=FeatureRef(domain=f.domain, key=f.key), name=f.name or "",
                                  entry_points=[str(e) for e in f.entry_points or []],
                                  tables=[str(t) for t in f.tables or []])
                    for f in s.scalars(select(Feature).where(Feature.project == project)) if f.domain in keys]
    return domains, features


def _module_packages(project: str, domain: str) -> list[str]:
    """The packages of the domain's two modules in the monolith (app/domain_modules.py): code in them is the domain
    module the canary runs, not legacy code."""
    from app import domain_modules

    return [p for p in (domain_modules.base_package(project, domain, kind) for kind in ("domain", "orchestrator"))
            if p]


def _module_paths(project: str, domain: str) -> list[str]:
    """The folders of the domain's two modules in the monolith: what tells module code from legacy code."""
    from app import domain_modules

    return [domain_modules.pattern_path(project, kind, domain) for kind in ("domain", "orchestrator")]


def service_repos(project: str) -> list[RepoRegistration]:
    """Each domain's service repositories, from its Agent inputs (the agents that work in a service: lifting the
    module, the orchestrator service, modernisation, the acceptance tests), with the domain they serve. The project's
    mirror of one is passed as a copy the graph can read when it is on this machine."""
    import re

    from app import delivery, repos

    agents = [a for a in delivery.CODE_AGENTS if a not in delivery.MONOLITH_AGENTS]
    monolith = settings_store.get_project(project).get("monolith_repo") or ""
    with session_scope() as s:
        domains = [d.key for d in s.scalars(select(Domain).where(Domain.project == project))
                   if d.key not in RESERVED]
    found: dict[str, RepoRegistration] = {}
    taken: set[str] = set()
    for domain in domains:
        inputs = delivery.domain_inputs(project, domain)
        for agent in agents:
            url, _base, _from = delivery.agent_repository(inputs, agent)
            if not url or delivery._same(url, monolith):
                continue
            key = url.strip().rstrip("/").removesuffix(".git").lower()
            if key in found:
                continue  # several agents (or domains) in one repository: registered once, for the first domain
            name = re.sub(r"[^a-z0-9._-]+", "-", key.rsplit("/", 1)[-1]).strip("-") or "service"
            repo_id = name if name not in taken else f"{name}-{domain}"
            taken.add(repo_id)
            mirror = repos.mirror_dir(project, url)
            found[key] = RepoRegistration(repo_id=repo_id, role="service", domain=domain, url=url,
                                          path=str(mirror) if mirror.exists() else None)
    return list(found.values())


def register(project: str) -> AnchorReport | None:
    """Register the project's domains and features with its graph now, and keep what it said. None: no graph."""
    if not enabled(project):
        return None
    brain = get_codebrain(project)
    domains, features = anchors(project)
    error = None
    try:
        report = brain.register_anchors(project, domains, features)
    except Exception as e:  # noqa: BLE001 - a provider must not fail the change that triggered this
        log.exception("Registering project %s's domains and features with its code graph failed", project)
        report, error = None, str(e)
    if report is not None and not report.available:
        error = report.message
    registered = None
    try:  # each domain's services: indexed and followed by the graph without registering them by hand
        wanted = service_repos(project)
        if wanted:
            registered = brain.register_repos(project, wanted)
            failed = [r for r in registered.repos if r.get("status") == "failed"]
            if failed or not registered.available:
                problem = "; ".join(f"{r['repo_id']}: {r.get('message')}" for r in failed) or registered.message
                error = f"{error + '; ' if error else ''}Service repositories not registered: {problem}"
    except Exception as e:  # noqa: BLE001 - the anchors are registered; the repositories next time
        log.exception("Registering project %s's service repositories with its code graph failed", project)
        error = f"{error + '; ' if error else ''}Service repositories not registered: {e}"
    with session_scope() as s:
        state = s.get(CodeGraphState, project) or CodeGraphState(project=project, provider=brain.name)
        state.provider = brain.name
        if report is not None and report.available:
            state.report = {**report.model_dump(mode="json"),
                            "repositories": registered.repos if registered is not None else []}
        state.error = error
        s.add(state)
    return report


def schedule(project: str | None = None) -> None:
    """Register again shortly, in the background (after the request that changed something has saved it)."""
    project = project or projects.current()
    if not enabled(project):
        return

    def run():
        with _timers_lock:
            _timers.pop(project, None)
        try:
            with projects.use(project):
                register(project)
        except Exception:  # noqa: BLE001 - logged; the next change or a Connect registers again
            log.exception("Background registration with the code graph failed for project %s", project)

    with _timers_lock:
        earlier = _timers.pop(project, None)
        if earlier is not None:
            earlier.cancel()
        timer = threading.Timer(DELAY_SECONDS, run)
        timer.daemon = True
        _timers[project] = timer
        timer.start()


def state(project: str) -> dict:
    """The graph as the Studio sees it: the provider, each repository's synced commit, the last registration."""
    settings = settings_store.get_project(project)
    provider = settings.get("codebrain_provider") or "none"
    status = get_codebrain(project).status(project) if provider != "none" else None
    with session_scope() as s:
        kept = s.get(CodeGraphState, project)
        last = {"report": kept.report, "error": kept.error or None,  # kept as "" when there's none
                "updated_at": kept.updated_at.isoformat()} if kept else None
    return {"provider": provider, "url": settings.get("codebrain_url") or "",
            "status": status.model_dump(mode="json") if isinstance(status, BrainStatus) else None,
            "anchors": last}
