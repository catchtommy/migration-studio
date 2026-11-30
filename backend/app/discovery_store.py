"""Discovery, before any migration: the monolith's bounded contexts, then each domain's features.

Both are ordinary workflow runs with a reserved name, so they reuse the runner, gates, questions and documents:
- bounded contexts: domain MONOLITH, operation CONTEXTS_OP, scope "monolith" (one for the whole monolith)
- a domain's features: the domain, operation FEATURES_OP, scope "domain"
Neither name can clash with a real domain or operation, whose keys must start with a letter.

Their agents write YAML files that are validated before the agent may finish. Approving the gate records them:
bounded contexts update the domains (new ones are added, none is deleted; an existing domain's tables, packages,
description and entry points are refreshed, keeping what people changed by hand: see _record_contexts) and features
replace the domain's feature list, which migrations then pick from.
"""

import re
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import load_only

from app import projects
from app.contracts_store import InvalidDocument, _load, _require
from app.db.models import Artifact, Domain, Feature, Run, Setting
from app.db.session import session_scope

SCOPES = ("operation", "domain", "monolith")
MONOLITH = "_monolith"
CONTEXTS_OP = "bounded-contexts"
FEATURES_OP = "_features"
CONTEXTS_FILE = "bounded-contexts.yaml"
FEATURES_FILE = "features.yaml"
# {"run_id", "keys", "recorded": {key: {description, tables, packages, entry_points}}} of the latest approved bounded
# contexts: what they recorded, to tell it from what people changed by hand when the next ones are approved
CONTEXTS_SETTING = "discovery_contexts"
# {run_id: commit} of the code map a bounded contexts run was given: its cluster ids are that commit's
CODE_MAP_SETTING = "discovery_code_map"
CLUSTER_ID = re.compile(r"^c\d+$")
FEATURES_AGENT = "domain_features"  # a new context's entry points become this agent's inputs on the domain
DOMAIN_KEY = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
FEATURE_KEY = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,127}$")

FROM_SCRATCH = "from_scratch"  # in a feature listing run's inputs: list without the domain's current list (see below)

# Migration runs (of one feature), as opposed to discovery runs. Runs from before discovery have no scope.
MIGRATION_RUN = func.coalesce(Run.scope, "operation") == "operation"


class DiscoveryError(ValueError):
    pass


def subject(domain: str, operation: str) -> str:
    """What a run covers, for headings and messages."""
    if domain == MONOLITH:
        return "whole monolith"
    if operation == FEATURES_OP:
        return f"{domain} (all features)"
    return f"{domain} / {operation}"


# --- documents -----------------------------------------------------------------------------------------------------

def _strings(item: dict, field: str, where: str) -> list[str]:
    value = item.get(field) or []
    if not isinstance(value, list):
        raise InvalidDocument(f"{where}: {field} must be a list")
    return list(dict.fromkeys(str(v).strip() for v in value if v is not None and str(v).strip()))


def _known_domains() -> set[str]:
    with session_scope() as s:
        return set(s.scalars(select(Domain.key).where(Domain.project == projects.current())))


def parse_bounded_contexts(text: str) -> list[dict]:
    data = _load(text, CONTEXTS_FILE)
    items = data.get("contexts")
    if not isinstance(items, list) or not items:
        raise InvalidDocument(f"{CONTEXTS_FILE}: 'contexts' must be a list with at least one context")
    out: list[dict] = []
    for i, item in enumerate(items, 1):
        where = f"{CONTEXTS_FILE} context {i}"
        if not isinstance(item, dict):
            raise InvalidDocument(f"{where} must be a mapping")
        _require(item, ("key", "name"), where)
        key = str(item["key"]).strip()
        if not DOMAIN_KEY.match(key):
            raise InvalidDocument(f"{where}: key {key!r} must be lower-case letters, digits, - or _, starting with a "
                                  "letter")
        if any(c["key"] == key for c in out):
            raise InvalidDocument(f"{where}: duplicate key {key}")
        context = {"key": key, "name": str(item["name"]).strip(),
                   "description": str(item.get("description") or "").strip(),
                   **{f: _strings(item, f, where) for f in ("packages", "tables", "entry_points", "depends_on")},
                   "clusters": _strings(item, "clusters", where) if item.get("clusters") is not None else []}
        wrong = [c for c in context["clusters"] if not CLUSTER_ID.match(c)]
        if wrong:
            raise InvalidDocument(f"{where}: clusters {', '.join(wrong)} are not cluster ids of the code map (c1, c2, ...)")
        out.append(context)
    known = {c["key"] for c in out} | _known_domains()
    owners: dict[str, str] = {}
    for c in out:
        unknown = [d for d in c["depends_on"] if d not in known]
        if unknown:
            raise InvalidDocument(f"{CONTEXTS_FILE} context {c['key']}: depends_on {', '.join(unknown)} is neither a "
                                  "context in this file nor a known domain")
        for table in c["tables"]:
            owner = owners.setdefault(table.upper(), c["key"])
            if owner != c["key"]:
                raise InvalidDocument(f"{CONTEXTS_FILE}: table {table} is owned by both {owner} and {c['key']}; give "
                                      "every table one owner and note the conflict in bounded-contexts.md")
    return out


def _used_by(item: dict, where: str, known: set[str]) -> list[dict]:
    """A feature's entry points outside its domain (optional): [{"domain": a known domain or "external",
    "entry_point"}]."""
    raw = item.get("used_by")
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise InvalidDocument(f"{where}: used_by must be a list of {{domain, entry_point}}")
    out = []
    for j, u in enumerate(raw, 1):
        if not isinstance(u, dict) or not u.get("entry_point") or not u.get("domain"):
            raise InvalidDocument(f"{where} used_by {j}: give the domain (or external) and the entry_point")
        domain = str(u["domain"]).strip()
        if domain != "external" and domain not in known:
            raise InvalidDocument(f"{where} used_by {j}: {domain} is not a known domain (or write external)")
        out.append({"domain": domain, "entry_point": str(u["entry_point"]).strip()})
    return out


def parse_features(text: str) -> list[dict]:
    data = _load(text, FEATURES_FILE)
    items = data.get("features")
    if not isinstance(items, list) or not items:
        raise InvalidDocument(f"{FEATURES_FILE}: 'features' must be a list with at least one feature")
    known = _known_domains()
    out: list[dict] = []
    for i, item in enumerate(items, 1):
        where = f"{FEATURES_FILE} feature {i}"
        if not isinstance(item, dict):
            raise InvalidDocument(f"{where} must be a mapping")
        _require(item, ("key", "name"), where)
        key = str(item["key"]).strip()
        if not FEATURE_KEY.match(key):
            raise InvalidDocument(f"{where}: key {key!r} must be letters, digits, - or _, starting with a letter")
        if any(f["key"] == key for f in out):
            raise InvalidDocument(f"{where}: duplicate key {key}")
        clash = _package_clash(key, [f["key"] for f in out])
        if clash:
            raise InvalidDocument(f"{where}: {clash}")
        feature = {"key": key, "name": str(item["name"]).strip(),
                   "description": str(item.get("description") or "").strip(),
                   **{f: _strings(item, f, where) for f in ("entry_points", "tables", "calls")}}
        unknown = [d for d in feature["calls"] if d not in known]
        if unknown:
            raise InvalidDocument(f"{where}: calls {', '.join(unknown)}, which is not a known domain")
        feature["used_by"] = _used_by(item, where, known)
        out.append(feature)
    return out


PARSERS = {CONTEXTS_FILE: parse_bounded_contexts, FEATURES_FILE: parse_features}


def validate_outputs(output_dir: Path) -> list[str]:
    """Problems with the discovery files an agent wrote (none when the files are absent)."""
    problems = []
    for name, parse in PARSERS.items():
        f = output_dir / name
        if f.is_file():
            try:
                parse(f.read_text(encoding="utf-8"))
            except InvalidDocument as e:
                problems.append(str(e))
    return problems


# --- recording approved results ------------------------------------------------------------------------------------

def _merge(current: list | None, new: list[str]) -> list[str]:
    return list(dict.fromkeys([*(current or []), *new]))


def record_approved(run_id: str, reviews: list[str], replace: bool = False) -> str | None:
    """Record a discovery run's results when the gate reviewing them is approved. Returns a summary, or None when
    the gate has nothing to record. Raises InvalidDocument when the (possibly hand-edited) file is invalid."""
    with session_scope() as s:
        run = s.get(Run, run_id)
        scope, domain = run.scope or "operation", run.domain
        if scope == "operation":
            return None
        name = CONTEXTS_FILE if scope == "monolith" else FEATURES_FILE
        rows = s.scalars(select(Artifact).where(Artifact.run_id == run_id, Artifact.stage.in_(reviews),
                                                Artifact.name == name)
                         .order_by(Artifact.attempt.desc(), Artifact.id.desc())).all()
        latest = {}
        for a in s.scalars(select(Artifact).where(Artifact.run_id == run_id, Artifact.stage.in_(reviews))):
            latest[a.stage] = max(latest.get(a.stage, 0), a.attempt)
        artifact = next((a for a in rows if a.attempt == latest[a.stage]), None)
        if artifact is None:
            return None
        text = artifact.content
    if scope == "monolith":
        return _record_contexts(run_id, parse_bounded_contexts(text), replace)
    return _record_features(run_id, domain, parse_features(text))


_CONTEXT_FIELDS = ("tables", "packages", "entry_points")


def _previous_contexts(s, project: str) -> dict[str, dict] | None:
    """What the latest approved bounded contexts recorded per domain, or None when unknown (none approved yet, or
    its run was deleted). Approvals from before this was kept in the setting: read from that run's document."""
    setting = s.get(Setting, (project, CONTEXTS_SETTING))
    value = (setting.value if setting else None) or {}
    if isinstance(value.get("recorded"), dict):
        return value["recorded"]
    if not value.get("run_id"):
        return None
    artifact = s.scalar(select(Artifact).where(Artifact.run_id == value["run_id"], Artifact.name == CONTEXTS_FILE)
                        .order_by(Artifact.attempt.desc(), Artifact.id.desc()).limit(1))
    if artifact is None:
        return None
    try:
        items = (_load(artifact.content, CONTEXTS_FILE) or {}).get("contexts")
    except InvalidDocument:
        return None
    out = {}
    for item in items if isinstance(items, list) else []:  # leniently: domains may have changed since
        if isinstance(item, dict) and str(item.get("key") or "").strip():
            out[str(item["key"]).strip()] = {
                "description": str(item.get("description") or "").strip(),
                **{f: [str(v).strip() for v in item.get(f) or [] if str(v).strip()]
                   if isinstance(item.get(f), list) else [] for f in _CONTEXT_FIELDS}}
    return out


def _record_contexts(run_id: str, contexts: list[dict], replace: bool = False) -> str:
    """New contexts become domains; an existing domain is refreshed with what this run found. Its tables and
    packages: those the previous approval recorded and this run no longer lists there are removed (people's own
    additions stay), and new ones are added unless another domain owns them (a move made by hand is not undone).
    Its description and the feature listing's entry points are replaced unless someone changed them since the previous
    approval. A domain this run didn't find is left as it is (flagged on the Domains page).

    `replace` (the reviewer's choice): every domain found gets exactly this run's tables, packages, entry points and
    description, changes made by hand included; a table or package this run gives a domain is taken from any other
    domain holding it (one this run didn't find too). Domains are still never deleted."""
    if replace:
        return _replace_contexts(run_id, contexts)
    added, updated, left, removed = [], [], [], []
    project = projects.current()
    with session_scope() as s:
        previous = _previous_contexts(s, project)
        found = {c["key"]: c for c in contexts}
        # First take away what the previous approval put on a domain and this run no longer finds there, so a table
        # this run gives to another domain is free for it below.
        for key, before in (previous or {}).items():
            domain, now = s.get(Domain, (project, key)), found.get(key)
            if domain is None or now is None:
                continue
            for field, src in (("owned_tables", "tables"), ("owned_packages", "packages")):
                gone = {v.upper() for v in before.get(src) or []} - {v.upper() for v in now[src]}
                current = list(getattr(domain, field) or [])
                if any(v.upper() in gone for v in current):
                    setattr(domain, field, [v for v in current if v.upper() not in gone])
                    removed += [f"{v} from {key}" for v in current if v.upper() in gone]
        s.flush()
        for c in contexts:
            before = (previous or {}).get(c["key"])
            domain = s.get(Domain, (project, c["key"]))
            if domain is None:
                domain = Domain(project=project, key=c["key"], name=c["name"], description=c["description"], context="",
                                agent_inputs={}, owned_tables=c["tables"], owned_packages=c["packages"])
                s.add(domain)
                added.append(c["key"])
            else:
                # Filled when empty; replaced when it is still what the previous approval wrote
                if c["description"] and (not domain.description or (before and domain.description == before["description"])):
                    domain.description = c["description"]
                # What another domain owns stays there, or a re-run would undo a move of it (app/feature_move.py)
                others = s.scalars(select(Domain).where(Domain.project == project, Domain.key != c["key"])).all()
                for field, listed in (("owned_tables", c["tables"]), ("owned_packages", c["packages"])):
                    taken = {v.upper() for d in others for v in getattr(d, field) or []}
                    setattr(domain, field, _merge(getattr(domain, field), [v for v in listed if v.upper() not in taken]))
                    left += [f"{v} (not {c['key']})" for v in listed if v.upper() in taken]
                updated.append(c["key"])
            inputs = dict(domain.agent_inputs or {})
            current = inputs.get(FEATURES_AGENT) or {}
            paths = current.get("paths") or []
            if c["entry_points"] and (not paths or (before and paths == before.get("entry_points"))):
                inputs[FEATURES_AGENT] = {"paths": c["entry_points"], "notes": current.get("notes", "")}
                domain.agent_inputs = inputs
        _save_recorded(s, project, run_id, contexts)
    note = ""
    if removed:
        note += f"; removed as no longer found there: {', '.join(removed)}"
    if updated and previous is None:
        note += ("; the earlier bounded contexts aren't known, so existing domains' tables and packages were only added "
                 "to (the next approval refreshes them)")
    return (f"Bounded contexts recorded: {len(added)} new domain(s){' (' + ', '.join(added) + ')' if added else ''}, "
            f"{len(updated)} updated" + (f"; left with their current owner: {', '.join(left)}" if left else "") + note)


def _save_recorded(s, project: str, run_id: str, contexts: list[dict]) -> None:
    setting = s.get(Setting, (project, CONTEXTS_SETTING)) or Setting(project=project, key=CONTEXTS_SETTING)
    maps = s.get(Setting, (project, CODE_MAP_SETTING))
    setting.value = {"run_id": run_id, "keys": [c["key"] for c in contexts],
                     "recorded": {c["key"]: {"description": c["description"], **{f: c[f] for f in _CONTEXT_FIELDS}}
                                  for c in contexts},
                     # the code map's clusters each context is made of, and the commit those ids are of: a domain's
                     # features are then listed from its clusters, however the code is packaged
                     "clusters": {c["key"]: c.get("clusters") or [] for c in contexts},
                     "code_map_sha": ((maps.value or {}).get(run_id) if maps is not None else None)}
    s.merge(setting)


def remember_code_map(project: str, run_id: str, sha: str | None) -> None:
    """The commit of the code map a bounded contexts run was given (its cluster ids are that commit's)."""
    if not sha:
        return
    with session_scope() as s:
        row = s.get(Setting, (project, CODE_MAP_SETTING), with_for_update=True) or Setting(
            project=project, key=CODE_MAP_SETTING, value={})
        value = dict(row.value or {})
        value[run_id] = sha
        row.value = dict(list(value.items())[-20:])  # the latest runs are enough
        s.merge(row)


def domain_clusters(project: str, domain: str) -> tuple[list[str], str | None]:
    """The code map's clusters the latest approved bounded contexts made `domain` of, and their commit."""
    with session_scope() as s:
        row = s.get(Setting, (project, CONTEXTS_SETTING))
        value = row.value if row is not None else None
    if not value:
        return [], None
    return list((value.get("clusters") or {}).get(domain) or []), value.get("code_map_sha")


def _replace_contexts(run_id: str, contexts: list[dict]) -> str:
    """_record_contexts with `replace`: the domains found become exactly what this run says."""
    project = projects.current()
    added, updated, moved = [], [], []
    with session_scope() as s:
        found = {c["key"]: c for c in contexts}
        given = {field: {v.upper(): c["key"] for c in contexts for v in c[src]}
                 for field, src in (("owned_tables", "tables"), ("owned_packages", "packages"))}
        for other in s.scalars(select(Domain).where(Domain.project == project)).all():
            listed = found.get(other.key)
            for field, src in (("owned_tables", "tables"), ("owned_packages", "packages")):
                mine = {v.upper() for v in listed[src]} if listed else set()
                current = list(getattr(other, field) or [])
                taken = [v for v in current if v.upper() in given[field] and v.upper() not in mine]
                if taken and not listed:  # a domain this run didn't find: only what the run gives another domain goes
                    setattr(other, field, [v for v in current if v not in taken])
                moved += [f"{v} ({other.key} → {given[field][v.upper()]})" for v in taken]
        s.flush()
        for c in contexts:
            domain = s.get(Domain, (project, c["key"]))
            if domain is None:
                domain = Domain(project=project, key=c["key"], name=c["name"], description=c["description"], context="",
                                agent_inputs={}, owned_tables=[], owned_packages=[])
                s.add(domain)
                added.append(c["key"])
            else:
                updated.append(c["key"])
                if c["description"]:
                    domain.description = c["description"]
            domain.owned_tables, domain.owned_packages = list(c["tables"]), list(c["packages"])
            if c["entry_points"]:
                inputs = dict(domain.agent_inputs or {})
                notes = (inputs.get(FEATURES_AGENT) or {}).get("notes", "")
                inputs[FEATURES_AGENT] = {"paths": c["entry_points"], "notes": notes}
                domain.agent_inputs = inputs
        _save_recorded(s, project, run_id, contexts)
    return (f"Bounded contexts recorded, replacing the domains' data: {len(added)} new domain(s)"
            f"{' (' + ', '.join(added) + ')' if added else ''}, {len(updated)} replaced"
            + (f"; moved: {', '.join(moved)}" if moved else ""))


def _moved_out(s, project: str, domain: str) -> list[Feature]:
    rows = s.scalars(select(Feature).where(Feature.project == project, Feature.domain != domain)
                     .order_by(Feature.key)).all()
    return [f for f in rows if domain in (f.moved_from or [])]


def _refuse_moved_out(s, project: str, domain: str, features: list[dict]) -> None:
    """A list written before a feature moved out of the domain, or by an agent that found its code again, would bring
    it back beside the moved one. Compared by entry point too, for one listed under another key."""
    for row in _moved_out(s, project, domain):
        points = set(row.entry_points or [])
        again = next((f for f in features if f["key"] == row.key or points & set(f["entry_points"])), None)
        if again:
            raise InvalidDocument(f"{FEATURES_FILE}: {again['key']} is {row.key}, which was moved to {row.domain}: "
                                  "take it out of this list, or move it back from that domain's Features tab")


def _record_features(run_id: str, domain: str, features: list[dict]) -> str:
    kept = []
    project = projects.current()
    with session_scope() as s:
        s.get(Domain, (project, domain), with_for_update=True)  # a move of its features waits for this, and this for it
        _refuse_moved_out(s, project, domain, features)
        migrated = set(s.scalars(select(Run.operation).where(Run.project == project, Run.domain == domain,
                                                             MIGRATION_RUN)))
        existing = {f.key: f for f in s.scalars(select(Feature).where(Feature.project == project,
                                                                      Feature.domain == domain))}
        listed = {f["key"] for f in features}
        for f in features:  # a feature kept from before (already migrating) keeps its package
            clash = _package_clash(f["key"], [k for k, row in existing.items() if k not in listed
                                              and (k in migrated or row.moved_from)])
            if clash:
                raise InvalidDocument(f"{FEATURES_FILE}: {clash}")
        for f in features:
            row = existing.pop(f["key"], None)
            if row is None:
                row = Feature(project=project, domain=domain, key=f["key"])
                s.add(row)
            row.name, row.description = f["name"], f["description"]
            row.entry_points, row.tables, row.calls = f["entry_points"], f["tables"], f["calls"]
            row.used_by = f.get("used_by") or None
            row.run_id, row.missing_from_latest = run_id, False
        for key, row in existing.items():
            if key in migrated or row.moved_from:  # moved here on purpose: a list written before that doesn't have it
                row.missing_from_latest = True
                kept.append(key)
            else:
                s.delete(row)
    note = f"; kept {', '.join(kept)} (not in the new list, but already migrating or moved here)" if kept else ""
    return f"Feature list recorded for {domain}: {len(features)} feature(s){note}"


# --- reading -------------------------------------------------------------------------------------------------------

def _run_brief(run: Run | None) -> dict | None:
    if run is None:
        return None
    return {"id": run.id, "status": run.status, "current_stage": run.current_stage, "created_at": run.created_at}


def _feature_dict(f: Feature, run: Run | None) -> dict:
    return {"key": f.key, "domain": f.domain, "name": f.name, "description": f.description,
            "entry_points": f.entry_points or [], "tables": f.tables or [], "calls": f.calls or [],
            "used_by": f.used_by or [], "moved_from": f.moved_from or [],
            "run_id": f.run_id, "missing_from_latest": bool(f.missing_from_latest),
            "migration": _run_brief(run), "created_at": f.created_at, "updated_at": f.updated_at}


def features_of(domain: str) -> list[dict]:
    """The domain's features in the order they were listed, each with its latest migration run."""
    project = projects.current()
    with session_scope() as s:
        # only what _run_brief shows: not the runs' documents-sized columns
        runs = {r.operation: r for r in s.scalars(select(Run).where(Run.project == project, Run.domain == domain,
                                                                    MIGRATION_RUN).order_by(Run.created_at)
                                                  .options(load_only(Run.id, Run.operation, Run.status,
                                                                     Run.current_stage, Run.created_at)))}
        return [_feature_dict(f, runs.get(f.key))
                for f in s.scalars(select(Feature).where(Feature.project == project, Feature.domain == domain)
                                   .order_by(Feature.id))]


def feature(domain: str, key: str) -> dict | None:
    return next((f for f in features_of(domain) if f["key"] == key), None)


def _package_clash(key: str, others: list[str]) -> str | None:
    """Why `key` can't be one of a domain's features beside `others`: its package (the key in lower case without
    dashes or underscores, app/domain_modules.py) would be another feature's. None when it is its own."""
    from app.domain_modules import feature_segment

    other = next((o for o in others if o != key and feature_segment(o) == feature_segment(key)), None)
    if other is None:
        return None
    return (f"the keys {key} and {other} would share the package {feature_segment(key)} (a feature's package is its key "
            "in lower case without dashes or underscores): give them keys that differ in more than that")


def save_feature(domain: str, key: str, values: dict, create: bool) -> dict:
    project = projects.current()
    with session_scope() as s:
        row = s.scalar(select(Feature).where(Feature.project == project, Feature.domain == domain, Feature.key == key))
        if create and row is not None:
            raise DiscoveryError(f"{domain} already has a feature {key}")
        if create:
            clash = _package_clash(key, list(s.scalars(select(Feature.key).where(Feature.project == project,
                                                                                 Feature.domain == domain))))
            if clash:
                raise DiscoveryError(f"{domain} can't have a feature {key}: {clash}")
        if not create and row is None:
            raise KeyError(key)
        if row is None:
            row = Feature(project=project, domain=domain, key=key, run_id=None)
            s.add(row)
        for field in ("name", "description", "entry_points", "tables", "calls"):
            if values.get(field) is not None:
                setattr(row, field, values[field])
    return feature(domain, key)


def delete_feature(domain: str, key: str) -> None:
    project = projects.current()
    with session_scope() as s:
        row = s.scalar(select(Feature).where(Feature.project == project, Feature.domain == domain, Feature.key == key))
        if row is None:
            raise KeyError(key)
        if s.scalar(select(func.count()).where(Run.project == project, Run.domain == domain, Run.operation == key,
                                               MIGRATION_RUN)):
            raise DiscoveryError(f"{key} has migration runs, so it can't be deleted")
        s.delete(row)


def overview() -> dict:
    """Where discovery stands: the latest bounded-contexts run, each domain's feature list and its latest feature
    run, and the domains the latest approved bounded contexts didn't include."""
    project = projects.current()
    # Polled while discovery works: only the columns shown (runs and domains carry long texts)
    brief = load_only(Run.id, Run.domain, Run.status, Run.current_stage, Run.created_at)
    with session_scope() as s:
        contexts_run = s.scalar(select(Run).where(Run.project == project, Run.domain == MONOLITH)
                                .order_by(Run.created_at.desc()).limit(1)
                                .options(load_only(Run.id, Run.domain, Run.status, Run.current_stage, Run.created_at,
                                                   Run.inputs)))
        setting = s.get(Setting, (project, CONTEXTS_SETTING))
        found = set(setting.value["keys"]) if setting and setting.value else None
        counts = dict(s.execute(select(Feature.domain, func.count()).where(Feature.project == project)
                                .group_by(Feature.domain)).all())
        feature_runs = {r.domain: r for r in s.scalars(select(Run).where(Run.project == project,
                                                                         Run.operation == FEATURES_OP)
                                                        .order_by(Run.created_at).options(brief))}
        from app.domain_store import in_migration_order
        domains = s.scalars(in_migration_order(select(Domain).where(Domain.project == project))
                            .options(load_only(Domain.key, Domain.name, Domain.created_at,
                                               Domain.migration_order))).all()
        return {
            "bounded_contexts": _run_brief(contexts_run),
            "contexts_inputs": contexts_run.inputs if contexts_run else None,
            "contexts_approved": found is not None,
            "domains": [{"key": d.key, "name": d.name, "features": counts.get(d.key, 0),
                         "run": _run_brief(feature_runs.get(d.key))} for d in domains],
            "not_found": [d.key for d in domains if found is not None and d.key not in found],
        }


def domains_brief(domain: str, from_scratch: bool = False) -> str:
    """The domains known so far, for discovery agents (instead of the migration catalogue). A feature listing re-run
    is shown the domain's current list to keep its keys and grouping; `from_scratch`, only the features that stay
    whatever the new list says (being migrated, or moved here by hand: see _record_features), so it lists the rest
    afresh from the code without duplicating those under another key."""
    with session_scope() as s:
        domains = s.scalars(select(Domain).where(Domain.project == projects.current()).order_by(Domain.key)).all()
        lines = ["## Known domains"]
        if not domains:
            return "## Known domains\nNone yet."
        for d in domains:
            lines.append(f"- `{d.key}` {d.name}{' (this domain)' if d.key == domain else ''}"
                         + (f": {d.description}" if d.description else "")
                         + f". Tables {', '.join(d.owned_tables or []) or '–'}; packages "
                         + f"{', '.join(d.owned_packages or []) or '–'}")
        existing = s.scalars(select(Feature).where(Feature.project == projects.current(), Feature.domain == domain)
                             .order_by(Feature.id)).all()
        migrating = set(s.scalars(select(Run.operation).where(Run.project == projects.current(),
                                                              Run.domain == domain, MIGRATION_RUN))) if existing else set()
        if from_scratch:
            existing = [f for f in existing if f.key in migrating or f.moved_from]
            if existing:
                lines.append(f"\n## Features of `{domain}` that stay (being migrated, or moved here)\n"
                             "List the domain's features afresh from the code, without relying on any earlier list. "
                             "These features stay whatever you list: when you find the same functionality, use the "
                             "same key (and name) for it rather than listing it again under another key.")
                for f in existing:
                    points = ", ".join(f"`{p}`" for p in (f.entry_points or [])[:6])
                    lines.append(f"- `{f.key}` {f.name}" + (f": {points}" if points else ""))
        elif existing:  # a re-run of the feature listing: keep these keys and their grouping
            lines.append(f"\n## Features of `{domain}` already listed (keep their keys and grouping)")
            for f in existing:
                points = ", ".join(f"`{p}`" for p in (f.entry_points or [])[:6])
                lines.append(f"- `{f.key}` {f.name}" + (" (being migrated)" if f.key in migrating else "")
                             + (f": {points}" if points else ""))
        moved = _moved_out(s, projects.current(), domain)
        if moved:  # a re-run of the feature listing must not bring them back
            lines.append(f"\n## Features moved out of `{domain}` (they belong to other domains now: do not list them)")
            for f in moved:
                points = ", ".join(f"`{p}`" for p in (f.entry_points or [])[:6])
                lines.append(f"- `{f.key}` {f.name}, now in `{f.domain}`" + (f": {points}" if points else ""))
        return "\n".join(lines)
