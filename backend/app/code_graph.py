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
from app.codebrain.models import (AnchorReport, BrainStatus, ContractAnchor, ContractOperation, DomainAnchor,
                                  FeatureAnchor, FeatureRef,
                                  RepoRegistration)
from app.db.models import CodeGraphState, Domain, Feature
from app.db.session import session_scope

log = logging.getLogger(__name__)

# The project settings the domains' anchors are worked out from: a change registers them again (a new graph, the
# modules' folders or packages renamed)
ANCHOR_SETTINGS = ("codebrain_provider", "codebrain_url", "base_package_prefix", "domain_module_dir_pattern",
                   "orchestrator_module_dir_pattern", "monolith_repo")
MONOLITH_ID = "monolith"  # the monolith's id in the graph unless it was registered by hand under another (CI uses it)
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
                                module_paths=_module_paths(project, d.key),
                                owned_classes=list((d.owned_code or {}).get("classes") or []),
                                owned_methods=list((d.owned_code or {}).get("methods") or []))
                   for d in s.scalars(select(Domain).where(Domain.project == project)) if d.key not in RESERVED]
        keys = {d.key for d in domains}
        features = [FeatureAnchor(feature=FeatureRef(domain=f.domain, key=f.key), name=f.name or "",
                                  entry_points=[str(e) for e in f.entry_points or []],
                                  tables=[str(t) for t in f.tables or []])
                    for f in s.scalars(select(Feature).where(Feature.project == project)) if f.domain in keys]
    return domains, features


HTTP_VERBS = ("get", "put", "post", "delete", "patch", "head", "options")


def contract_anchors(project: str) -> list[ContractAnchor]:
    """The catalogue's API contracts as the graph is told them (contract 1.9): each operation's verb and path from
    its OpenAPI spec, the provider, the consumers and the status. They name the calls between repositories the graph
    finds; what doesn't fit them is drift to review (never a reason to stop a run). Deprecated ones aren't sent."""
    import yaml

    from app.db.models import Contract

    out = []
    with session_scope() as s:
        rows = list(s.scalars(select(Contract).where(Contract.project == project, Contract.kind == "api",
                                                     Contract.status != "deprecated")))
        for c in rows:
            try:
                spec = yaml.safe_load(c.spec or "") or {}
            except yaml.YAMLError:
                spec = {}
            paths = spec.get("paths") if isinstance(spec, dict) else None
            operations = [ContractOperation(verb=verb.upper(), path=str(path),
                                            operation_id=(op or {}).get("operationId") if isinstance(op, dict) else None)
                          for path, item in (paths or {}).items() if isinstance(item, dict)
                          for verb, op in item.items() if verb.lower() in HTTP_VERBS]
            out.append(ContractAnchor(key=c.key, provider=c.provider, kind=c.kind, status=c.status or "approved",
                                      consumers=[str(x) for x in c.consumers or []], operations=operations))
    return out


def _module_packages(project: str, domain: str) -> list[str]:
    """The packages of the domain's two modules in the monolith (app/domain_modules.py): code in them is the domain
    module the canary runs, not legacy code."""
    from app import domain_modules

    return [p for p in (domain_modules.base_package(project, domain, kind) for kind in ("domain", "orchestrator"))
            if p]


def in_deprecated_modules(project: str, files: list[str]) -> dict[str, str]:
    """path -> domain, for the files among `files` (monolith paths) that are in a deprecated domain module (all its
    traffic on its service: code to delete). Empty without a graph, or when the graph doesn't say which are."""
    if not enabled(project) or not files:
        return {}
    try:
        status = get_codebrain(project).status(project)
    except Exception:  # noqa: BLE001 - nothing to warn about then
        log.exception("Asking the code graph which modules are deprecated failed")
        return {}
    found: dict[str, str] = {}
    for domain in status.deprecated_modules if status.available else []:
        # The graph tells a module by its folders, else by its packages: the same here
        folders = [p.strip("/") + "/" for p in _module_paths(project, domain) if p.strip("/")]
        packages = ["/" + p.replace(".", "/") + "/" for p in _module_packages(project, domain)]
        for f in files:
            if f in found:
                continue
            if any(f.startswith(d) for d in folders) if folders else any(p in "/" + f for p in packages):
                found[f] = domain
    return found


def _module_paths(project: str, domain: str) -> list[str]:
    """The folders of the domain's two modules in the monolith: what tells module code from legacy code."""
    from app import domain_modules

    return [domain_modules.pattern_path(project, kind, domain) for kind in ("domain", "orchestrator")]


def monolith_repo(project: str, status: BrainStatus | None = None) -> RepoRegistration | None:
    """The project's monolith as the graph is told it: the id it already has there (one registered by hand keeps its
    own), its URL, and the Studio's mirror as the copy to clone from on a shared disk (no credentials needed). None
    when the project has no monolith repository, or the graph doesn't have it yet and the Studio's clone isn't ready
    (registered when it is)."""
    from app import repos

    url = settings_store.get_project(project).get("monolith_repo") or ""
    if not url:
        return None
    from app.tools import git_ops

    status = status or get_codebrain(project).status(project)  # unreachable: so is the registration after it
    known = next((r.repo_id for r in status.repos if r.role == "monolith"), None)
    mirror = repos.mirror_dir(project)
    ready = mirror.exists() and not repos.busy(project) and git_ops.is_mirror(mirror)
    if known is None and not ready:
        # The Studio's own clone isn't there yet (a large monolith takes minutes): registering now would have the
        # graph clone from the URL, which needs git access of its own. The clone, once done, registers it.
        return None
    return RepoRegistration(repo_id=known or MONOLITH_ID, role="monolith", url=url,
                            path=str(mirror) if ready else None,
                            branch=settings_store.get_project(project).get("monolith_branch") or None)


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
            url, base, _from = delivery.agent_repository(inputs, agent)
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
                                          path=str(mirror) if mirror.exists() else None, branch=base or None)
    return list(found.values())


def derive_owned_code(project: str) -> str | None:
    """After bounded contexts are approved with the code map's clusters each is made of: the classes (and methods,
    of a class split between domains) of those clusters become what each domain owns, by name, so they outlast the
    commit. A class or method two domains' clusters both hold is contested: owned by neither, shown on both. What
    people added by hand stays; what an earlier approval derived is replaced. Once per approval. Returns a problem
    to report, or None."""
    from collections import defaultdict

    from app import discovery_store
    from app.db.models import Setting

    with session_scope() as s:
        row = s.get(Setting, (project, discovery_store.CONTEXTS_SETTING))
        value = dict(row.value or {}) if row is not None and row.value else {}
    clusters: dict[str, list[str]] = value.get("clusters") or {}
    sha, run_id = value.get("code_map_sha"), value.get("run_id")
    if not sha or not any(clusters.values()) or value.get("derived_run") == run_id:
        return None
    ids = sorted({c for cs in clusters.values() for c in cs})
    answer = get_codebrain(project).cluster_members(project, ids, sha)
    if not answer.available:  # tried again at the next registration
        return f"The domains' code couldn't be found from the code map's clusters: {answer.message}"
    claims: dict[str, set[str]] = defaultdict(set)  # class or Class#method -> the domains whose clusters hold it
    for domain, cs in clusters.items():
        for c in cs:
            m = answer.members.get(c) or {}
            for unit in [*(m.get("classes") or []), *(m.get("methods") or [])]:
                claims[unit].add(domain)
    contested = {u for u, ds in claims.items() if len(ds) > 1}
    with session_scope() as s:
        for domain, cs in clusters.items():
            d = s.get(Domain, (project, domain))
            if d is None or not cs:
                continue
            mine = {u for u, ds in claims.items() if domain in ds}
            derived = sorted(mine - contested)
            code = dict(d.owned_code or {})
            before = set((code.get("derived") or {}).get("items") or [])
            own_classes = [c for c in code.get("classes") or [] if c not in before]  # added by hand: kept
            own_methods = [m for m in code.get("methods") or [] if m not in before]
            code["classes"] = sorted(set(own_classes) | {u for u in derived if "#" not in u})
            code["methods"] = sorted(set(own_methods) | {u for u in derived if "#" in u})
            code["contested"] = sorted((mine & contested) - set(code["classes"]) - set(code["methods"]))
            code["derived"] = {"sha": sha, "clusters": cs, "run_id": run_id, "items": derived}
            d.owned_code = code
        row = s.get(Setting, (project, discovery_store.CONTEXTS_SETTING))
        if row is not None:
            row.value = {**(row.value or {}), "derived_run": run_id}
    return None


def register(project: str) -> AnchorReport | None:
    """Register the project's domains and features with its graph now, and keep what it said. None: no graph."""
    if not enabled(project):
        return None
    brain = get_codebrain(project)
    try:
        derived_problem = derive_owned_code(project)
    except Exception as e:  # noqa: BLE001 - the anchors are registered without it; tried again next time
        log.exception("Finding project %s's domains' code from the code map failed", project)
        derived_problem = f"The domains' code couldn't be found from the code map's clusters: {e}"
    domains, features = anchors(project)
    try:
        contracts = contract_anchors(project)
    except Exception:  # noqa: BLE001 - registered without them: no calls between repositories named, no gaps
        log.exception("Reading project %s's contracts for its code graph failed", project)
        contracts = []
    error = None
    try:
        report = brain.register_anchors(project, domains, features, contracts)
    except Exception as e:  # noqa: BLE001 - a provider must not fail the change that triggered this
        log.exception("Registering project %s's domains and features with its code graph failed", project)
        report, error = None, str(e)
    if report is not None and not report.available:
        error = report.message
    registered = None
    try:  # the monolith and each domain's services: indexed and followed without registering them by hand
        monolith = monolith_repo(project)
        wanted = ([monolith] if monolith else []) + service_repos(project)
        if wanted:
            registered = brain.register_repos(project, wanted)
            failed = [r for r in registered.repos if r.get("status") == "failed"]
            if failed or not registered.available:
                problem = "; ".join(f"{r['repo_id']}: {r.get('message')}" for r in failed) or registered.message
                error = f"{error + '; ' if error else ''}Service repositories not registered: {problem}"
    except Exception as e:  # noqa: BLE001 - the anchors are registered; the repositories next time
        log.exception("Registering project %s's service repositories with its code graph failed", project)
        error = f"{error + '; ' if error else ''}Service repositories not registered: {e}"
    if derived_problem:
        error = f"{error + '; ' if error else ''}{derived_problem}"
    with session_scope() as s:
        state = s.get(CodeGraphState, project) or CodeGraphState(project=project, provider=brain.name)
        state.provider = brain.name
        if report is not None and report.available:
            state.report = {**report.model_dump(mode="json"),
                            "repositories": registered.repos if registered is not None else []}
        state.error = error
        s.add(state)
    return report


def sync_now(project: str, repo_id: str | None = None, user_id: int | None = None) -> None:
    """Bring a repository's graph (None: the monolith's) up to the branch the project works on now, in the background:
    the monolith's `monolith_branch` (project settings), a service's base branch (its Agent inputs), the default
    branch without one. The Studio's own mirror is fetched first (with the user's git access) and the branch resolved
    in it, so the graph indexes the very commit the Project page shows, and makes it its current one even when
    another branch was synced before."""

    def run():
        try:
            with projects.use(project):
                brain = get_codebrain(project)
                status = brain.status(project)
                monolith = monolith_repo(project, status)
                known = {r.repo_id: r for r in [*filter(None, [monolith]), *service_repos(project)]}
                wanted = known.get(repo_id) if repo_id else monolith
                if wanted is None:  # registered by hand: the graph's own default branch, as before
                    if repo_id:
                        brain.sync(project, repo_id, "HEAD")
                    return
                brain.sync(project, wanted.repo_id, sync_ref(project, wanted, user_id), current=True)
        except Exception:  # noqa: BLE001 - the repository's status in the graph says how it went
            log.exception("Syncing %s in project %s's code graph failed", repo_id or "the monolith", project)

    threading.Thread(target=run, name=f"sync-{repo_id or 'monolith'}", daemon=True).start()


def sync_ref(project: str, repo: RepoRegistration, user_id: int | None = None) -> str:
    """What to sync a repository the Studio knows to: the latest commit of the project's branch for it, as the
    Studio's freshly fetched mirror has it (the commit the Project page shows); without a mirror, the branch's name
    (the graph resolves it in its own copy), or HEAD (its default branch) without a branch."""
    from app import repos
    from app.tools import git_ops

    url = None if repo.role == "monolith" else repo.url
    mirror = repos.mirror_dir(project, url)
    if repo.url and mirror.exists():
        try:
            repos.fetch(project, url, user_id)
        except Exception:  # noqa: BLE001 - the graph still fetches what it can itself
            log.exception("Fetching %s before syncing the code graph failed", repo.repo_id)
        found = git_ops.commit_info(mirror, repo.branch or "HEAD")
        if found:
            return found["sha"]
        log.warning("%s has no branch %s in the Studio's copy: the code graph resolves it itself", repo.repo_id,
                    repo.branch)
    return repo.branch or "HEAD"


KNOWN_SETTING = "code_graph_known"  # the drift items people reviewed (shared code, out of scope, accepted)
DRIFT_GROUPS = ("unowned_packages", "unowned_tables", "broken_entry_points", "uncovered_entry_points",
                "foreign_writes", "unserved_operations", "undeclared_calls")  # the last two: contract gaps (1.9)


def known(project: str) -> dict[str, dict]:
    """The drift items marked as reviewed: key -> who marked it, when."""
    from app.db.models import Setting

    with session_scope() as s:
        row = s.get(Setting, (project, KNOWN_SETTING))
        return dict(row.value or {}) if row is not None else {}


def mark_known(project: str, keys: list[str], on: bool, by: str) -> dict[str, dict]:
    from datetime import UTC, datetime

    from app.db.models import Setting

    with session_scope() as s:
        row = s.get(Setting, (project, KNOWN_SETTING), with_for_update=True) or Setting(project=project,
                                                                                         key=KNOWN_SETTING, value={})
        value = {} if not on and "*" in keys else dict(row.value or {})  # "*": show every reviewed item again
        for key in keys:
            if on:
                value[key] = {"by": by, "at": datetime.now(UTC).isoformat(timespec="seconds")}
            else:
                value.pop(key, None)
        row.value = value
        s.merge(row)
    return value


def drift(project: str) -> dict:
    """Where the monolith's latest synced code no longer fits the approved domains and features, without the items
    people have reviewed: what a sync brought that nobody has looked at yet."""
    result = get_codebrain(project).drift(project).model_dump(mode="json")
    reviewed = known(project)
    hidden = 0
    for group in DRIFT_GROUPS:
        items = result.get(group) or []
        result[group] = [i for i in items if i.get("key") not in reviewed]
        hidden += len(items) - len(result[group])
    result["known"] = hidden
    result["open"] = sum(len(result[g]) for g in DRIFT_GROUPS)
    return result


def check(project: str) -> dict:
    """Test the connection to the project's graph: reachable, token accepted, the contract version it answers."""
    brain = get_codebrain(project)
    if hasattr(brain, "check"):
        return brain.check(project)
    status = brain.status(project)  # a provider without a check of its own: its status says enough
    return {"url": "", "reachable": status.available, "token_accepted": None,
            "contract_version": status.contract_version, "milliseconds": None, "message": status.message}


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
