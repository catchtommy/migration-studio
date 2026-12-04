"""Answering the Studio (contracts/codebrain/v1): a feature's code from its entry points down to the tables, who
else calls it, APIs that already exist in the migrated code, a step's task pack, and the domains' and features'
anchors. Answers are plain dicts in the contract's shapes; every fact cites the file and lines it comes from."""

import logging
import threading
from collections import defaultdict

from sqlalchemy import insert, select
from sqlalchemy.orm import Session

from codebrain import indexer
from codebrain.db import Anchor, DomainState, Edge, Manifest, Node, Repo, Snapshot, session

log = logging.getLogger(__name__)
CONTRACT_VERSION = "1.9.0"  # contracts/codebrain/v1/openapi.yaml, as this Code Brain answers it

PROVIDER = "local"
FORWARD = ("routes_to", "calls", "executes", "reads", "writes", "renders")
FROM_A_PAGE = ("links_to", "includes")  # followed from a page the feature starts at, not from pages it reaches
CALLED_BY = ("calls", "routes_to", "executes", "injects", "instantiates", "links_to", "includes")
MAX_DEPTH = 8
MAX_NODES = 400
MAX_CALLERS = 200
WIDELY_USED = 10  # code called from this many classes or more outside a feature is a hotspot, not a caller
# A file of the feature's code that this many classes outside the feature use (beyond its entry points) is shared
# code: listed with the hotspots, not as the feature's files to reserve (every run would wait for it otherwise)
SHARED_BY = 3
CHUNK = 900  # values per IN list (Oracle takes 1000)
ORDER = {"view": 0, "endpoint": 0, "class": 1, "interface": 1, "method": 2, "sql": 3, "table": 4}
TYPES = ("class", "interface", "enum")


def _result(available: bool = True, message: str = "", graph_sha: str | None = None, **rest) -> dict:
    return {"provider": PROVIDER, "available": available, "graph_sha": graph_sha, "message": message, **rest}


def _chunks(values):
    values = list(values)
    for i in range(0, len(values), CHUNK):
        yield values[i:i + CHUNK]


# --- which commit ---------------------------------------------------------------------------------------------------

class _Graph:
    """A repository at a commit: its nodes are those of the files its manifest lists."""

    def __init__(self, s: Session, repo: Repo, snap: Snapshot):
        self.s, self.repo, self.snap = s, repo, snap
        self.blobs = select(Manifest.blob_sha).where(Manifest.snapshot_id == snap.id)
        self._paths: dict[str, str] = {}
        self._packages: dict[str, str | None] = {}
        self._modules: list[tuple[str, str, str, bool]] | None = None  # (kind, package or folder, domain, deprecated)
        self._owners: dict | None = None  # what each domain owns: packages, classes, methods, tables
        self._classes: dict[str, str | None] = {}  # file -> the type it declares (first)

    # --- where code stands in the migration ----------------------------------------------------------------------
    def prefetch(self, nodes) -> None:
        """Load the files' paths and Java packages of many nodes in a few queries (900 values per IN list), so citing
        and placing them (lifecycle, domain) doesn't ask once per file: on a remote database that's what takes time."""
        blobs = {n.blob_sha for n in nodes if n.blob_sha}
        want_paths = [b for b in blobs if b not in self._paths]
        for chunk in _chunks(want_paths):
            found = dict(self.s.execute(select(Manifest.blob_sha, Manifest.path).where(
                Manifest.snapshot_id == self.snap.id, Manifest.blob_sha.in_(chunk))).all())
            for b in chunk:
                self._paths[b] = found.get(b)
        want_packages = [n.blob_sha for n in nodes if n.blob_sha and n.kind not in TYPES
                         and n.blob_sha not in self._packages]
        for chunk in _chunks(set(want_packages)):
            rows = self.s.execute(select(Node.blob_sha, Node.attrs, Node.fqn).where(
                Node.blob_sha.in_(chunk), Node.kind.in_(TYPES))).all()
            for b in chunk:
                self._packages.setdefault(b, None)
                self._classes.setdefault(b, None)
            for b, attrs, fqn in rows:
                if self._packages.get(b) is None:
                    self._packages[b] = (attrs or {}).get("package")
                if self._classes.get(b) is None:
                    self._classes[b] = fqn

    def package(self, node: Node) -> str | None:
        """The Java package of a node: its own (a type), or that of the type its file declares (a method, an
        endpoint). None for XML, JSP and SQL."""
        if node.kind in TYPES:
            return (node.attrs or {}).get("package")
        if node.blob_sha not in self._packages:
            first = self.s.execute(select(Node).where(Node.blob_sha == node.blob_sha, Node.kind.in_(TYPES))
                                   .limit(1)).scalar()
            self._packages[node.blob_sha] = (first.attrs or {}).get("package") if first is not None else None
            self._classes[node.blob_sha] = first.fqn if first is not None else None
        return self._packages[node.blob_sha]

    def owners(self) -> dict:
        """What each domain owns, as the Studio registered it: packages (longest first), classes, methods
        ("Class#method", of a class split between domains) and tables."""
        if self._owners is None:
            rows = list(self.s.execute(select(Anchor).where(
                Anchor.project == self.repo.project, Anchor.feature.is_(None),
                Anchor.kind.in_(("package", "class", "method", "table")))).scalars())
            self._owners = {
                "packages": sorted(((a.value, a.domain) for a in rows if a.kind == "package"), key=lambda x: -len(x[0])),
                "classes": {a.value: a.domain for a in rows if a.kind == "class"},
                "methods": {a.value: a.domain for a in rows if a.kind == "method"},
                "tables": {a.value.upper(): a.domain for a in rows if a.kind == "table"},
            }
        return self._owners

    def _by_package(self, package: str | None) -> str | None:
        if not package:
            return None
        return next((d for p, d in self.owners()["packages"] if package == p or package.startswith(p + ".")), None)

    def modules(self) -> list[tuple[str, str, str, bool]]:
        """The domain modules in the monolith, (kind, value, domain, deprecated), longest value first: their folders
        (module_path, e.g. "loan-domain/") and their packages (module_package). A domain whose folders are known is
        recognised by them only: its legacy code may well be in a package of the same name."""
        if self._modules is None:
            states = {d.domain: d.module == "deprecated" for d in self.s.execute(
                select(DomainState).where(DomainState.project == self.repo.project)).scalars()}
            rows = list(self.s.execute(select(Anchor).where(
                Anchor.project == self.repo.project, Anchor.kind.in_(("module_package", "module_path")))).scalars())
            by_path = {a.domain for a in rows if a.kind == "module_path"}
            self._modules = sorted(((a.kind, a.value, a.domain, states.get(a.domain, False)) for a in rows
                                    if a.kind == "module_path" or a.domain not in by_path),
                                   key=lambda m: -len(m[1]))
        return self._modules

    def module_of(self, node: Node) -> tuple[str, bool] | None:
        """(domain, deprecated) of the domain module a monolith node is in, or None (legacy code)."""
        if self.repo.role != "monolith" or not self.modules():
            return None
        path = self.path(node.blob_sha) if node.blob_sha else None
        package = None
        for kind, value, domain, deprecated in self.modules():
            if kind == "module_path":
                if path and path.startswith(value):
                    return domain, deprecated
                continue
            package = package or self.package(node)
            if package and (package == value or package.startswith(value + ".")):
                return domain, deprecated
        return None

    def domain_of(self, node: Node) -> str | None:
        """The domain code belongs to: a service repository's, a domain module's in the monolith, else (legacy code)
        the owner the Studio registered, the most specific first: the method (of a class split between domains),
        the class, then the longest package; a table's owner. None when no domain owns it."""
        if self.repo.role == "service":
            return self.repo.domain
        module = self.module_of(node)
        if module:
            return module[0]
        owners = self.owners()
        attrs = node.attrs or {}
        if node.kind == "table":
            return owners["tables"].get(node.fqn.upper())
        if node.kind in TYPES:
            return owners["classes"].get(node.fqn) or self._by_package(attrs.get("package"))
        if node.kind == "method":
            cls = attrs.get("class") or ""
            return (owners["methods"].get(f"{cls}#{attrs.get('method')}") or owners["classes"].get(cls)
                    or self._by_package(self.package(node)))
        package = self.package(node) if node.blob_sha else None  # an endpoint, a job, a page: its file's class
        cls = self._classes.get(node.blob_sha) if node.blob_sha else None
        return (owners["classes"].get(cls) if cls else None) or self._by_package(package)

    def lifecycle(self, node: Node) -> str:
        """legacy (the monolith's own code), module (a domain module carved out in the monolith, the canary),
        deprecated (a module all traffic has left: code to delete) or service (a migrated service)."""
        if self.repo.role == "service":
            return "service"
        module = self.module_of(node)
        if module is None:
            return "legacy"
        return "deprecated" if module[1] else "module"

    def nodes(self, *where) -> list[Node]:
        return list(self.s.execute(select(Node).where(Node.blob_sha.in_(self.blobs), *where)).scalars())

    def edges(self, ids, kinds, reverse: bool = False) -> list[Edge]:
        end = Edge.dst if reverse else Edge.src
        out: list[Edge] = []
        for chunk in _chunks(ids):
            out += self.s.execute(select(Edge).where(Edge.snapshot_id == self.snap.id, end.in_(chunk),
                                                     Edge.kind.in_(kinds))).scalars()
        return out

    def by_id(self, ids) -> dict[int, Node]:
        out: dict[int, Node] = {}
        for chunk in _chunks(ids):
            out.update({n.id: n for n in self.s.execute(select(Node).where(Node.id.in_(chunk))).scalars()})
        return out

    def path(self, blob: str) -> str | None:
        if blob and blob not in self._paths:
            self._paths[blob] = self.s.execute(select(Manifest.path).where(
                Manifest.snapshot_id == self.snap.id, Manifest.blob_sha == blob)).scalar()
        return self._paths.get(blob)

    def citation(self, node: Node) -> list[dict]:
        path = self.path(node.blob_sha)
        if not path:
            return []
        return [{"repo": self.repo.repo_id, "sha": self.snap.sha, "path": path, "start_line": node.start_line,
                 "end_line": node.end_line}]

    # --- what the Studio calls the code --------------------------------------------------------------------------
    def match(self, value: str) -> list[Node]:
        """The code an anchor names: /loan/create.do, LoanController.create, LoanMapper.xml#insertLoan,
        com.acme.loan.LoanService, LoanService, src/.../LoanService.java."""
        v = value.strip()
        if " " in v and v.split(" ", 1)[0].isupper():  # "POST /loan/create"
            v = v.split(" ", 1)[1]
        if v.startswith("/"):
            return [n for n in self.nodes(Node.kind == "endpoint") if n.name == v or n.name.rstrip("/") == v.rstrip(
                "/") or (n.attrs or {}).get("struts_path") == v]
        if "#" in v:
            file, _, sid = v.partition("#")
            return [n for n in self.nodes(Node.kind == "sql", Node.name.like(f"%#{sid}"))
                    if n.name == v or (self.path(n.blob_sha) or "").endswith(file)]
        if v.endswith((".jsp", ".jspf")):
            return [n for n in self.nodes(Node.kind == "view") if n.fqn.endswith(v.lstrip("/"))]
        if v.endswith(".java"):
            blobs = select(Manifest.blob_sha).where(Manifest.snapshot_id == self.snap.id, Manifest.path.like(f"%{v}"))
            return list(self.s.execute(select(Node).where(Node.blob_sha.in_(blobs),
                                                          Node.kind.in_(("class", "interface", "enum")))).scalars())
        last = v.rsplit(".", 1)[-1]
        if "." in v and last[:1].islower():  # Class.method or com.x.Class.method
            cls = v.rsplit(".", 1)[0]
            return [n for n in self.nodes(Node.kind == "method", Node.name.like(f"%.{last}"))
                    if n.name == f"{cls.rsplit('.', 1)[-1]}.{last}" and
                    ((n.attrs or {}).get("class", "") == cls or (n.attrs or {}).get("class", "").endswith("." + cls)
                     or "." not in cls)]
        return self.nodes(Node.kind.in_(("class", "interface", "enum")), (Node.fqn == v) | (Node.name == v))


    # Matching many names at once (drift's entry points, a document's names): the graph's code read once and looked
    # up in memory, instead of a query (often a full scan: LIKE '%.method') per name. The same rules as match().
    MATCH_IN_MEMORY = 4  # names from which one read of the graph is cheaper than a query each

    def match_many(self, values) -> dict[str, list[Node]]:
        values = list(dict.fromkeys(values))
        if len(values) < self.MATCH_IN_MEMORY:
            return {v: self.match(v) for v in values}
        index = self._match_index()
        return {v: self._match_in(index, v) for v in values}

    def _match_index(self) -> dict:
        if getattr(self, "_index", None) is None:
            by = {k: defaultdict(list) for k in ("endpoint", "struts", "sql_id", "method", "type_fqn", "type_name",
                                                 "type_blob")}
            views: list[Node] = []
            for n in self.nodes(Node.kind.in_(("endpoint", "view", "sql", "method", *TYPES))):
                if n.kind == "endpoint":
                    by["endpoint"][n.name.rstrip("/")].append(n)
                    struts = (n.attrs or {}).get("struts_path")
                    if struts:
                        by["struts"][struts].append(n)
                elif n.kind == "view":
                    views.append(n)
                elif n.kind == "sql":
                    by["sql_id"][n.name.rpartition("#")[2]].append(n)
                elif n.kind == "method":
                    by["method"][n.name].append(n)
                else:
                    by["type_fqn"][n.fqn].append(n)
                    by["type_name"][n.name].append(n)
                    by["type_blob"][n.blob_sha].append(n)
            files = list(self.s.execute(select(Manifest.path, Manifest.blob_sha).where(
                Manifest.snapshot_id == self.snap.id)).all())
            for path_, blob in files:
                self._paths.setdefault(blob, path_)
            self._index = {**by, "views": views, "files": files}
        return self._index

    def _match_in(self, index: dict, value: str) -> list[Node]:
        v = value.strip()
        if " " in v and v.split(" ", 1)[0].isupper():  # "POST /loan/create"
            v = v.split(" ", 1)[1]
        if v.startswith("/"):
            found = index["endpoint"].get(v.rstrip("/"), []) + index["struts"].get(v, [])
            return list({n.id: n for n in found}.values())
        if "#" in v:
            file, _, sid = v.partition("#")
            return [n for n in index["sql_id"].get(sid, [])
                    if n.name == v or (self.path(n.blob_sha) or "").endswith(file)]
        if v.endswith((".jsp", ".jspf")):
            return [n for n in index["views"] if n.fqn.endswith(v.lstrip("/"))]
        if v.endswith(".java"):
            blobs = {b for p, b in index["files"] if p.endswith(v)}
            return [n for b in blobs for n in index["type_blob"].get(b, [])]
        last = v.rsplit(".", 1)[-1]
        if "." in v and last[:1].islower():  # Class.method or com.x.Class.method
            cls = v.rsplit(".", 1)[0]
            return [n for n in index["method"].get(f"{cls.rsplit('.', 1)[-1]}.{last}", [])
                    if (n.attrs or {}).get("class", "") == cls or (n.attrs or {}).get("class", "").endswith("." + cls)
                    or "." not in cls]
        found = index["type_fqn"].get(v, []) + index["type_name"].get(v, [])
        return list({n.id: n for n in found}.values())


def warm(project: str, wait: bool = False) -> None:
    """Work out the answers that read the whole graph (the code map, drift, the domain map) for the project's latest
    commits and anchors, in the background, so the Code Graph pages don't wait for them (nor time out) on first use.
    CODEBRAIN_WARM=0 turns it off."""
    import os

    if os.environ.get("CODEBRAIN_WARM", "1").strip().lower() in ("0", "false", "no", "off"):
        return

    def run():
        from codebrain import discovery, view

        for name, answer in (("code map", discovery.code_map), ("drift", discovery.drift),
                             ("domain map", view.domain_map)):
            try:
                answer(project)
            except Exception:  # noqa: BLE001 - asked again when someone opens the page
                log.exception("Warming the %s of %s failed", name, project)

    if wait:
        run()
    else:
        threading.Thread(target=run, name=f"warm-{project}", daemon=True).start()


def warm_all() -> None:
    """At start: warm every project whose code is indexed (the answers are kept in memory, so a restart lost them)."""
    try:
        with session() as s:
            projects = sorted(set(s.execute(select(Repo.project).where(Repo.synced_sha.is_not(None))).scalars()))
    except Exception:  # noqa: BLE001 - no database yet: nothing to warm
        log.exception("Couldn't list the projects to warm")
        return
    for project in projects:
        warm(project)


# --- answers computed once per commit and set of anchors ------------------------------------------------------------

_once_locks: dict[tuple, threading.Lock] = {}
_once_guard = threading.Lock()
KEEP = 16  # answers kept per cache: the latest commits and anchor sets


def once(cache: dict, key: tuple, compute):
    """The cached answer for `key`, computed by one caller at a time: a second request (or the warm-up after a sync)
    waits for the first instead of computing it again. The oldest answers go beyond KEEP."""
    if key in cache:
        return cache[key]
    with _once_guard:
        lock = _once_locks.setdefault((id(cache), key), threading.Lock())
    with lock:
        if key not in cache:
            cache[key] = compute()
            while len(cache) > KEEP:
                cache.pop(next(iter(cache)))
    with _once_guard:
        _once_locks.pop((id(cache), key), None)
    return cache[key]

def _graphs(s: Session, project: str, role: str, sha: str | None = None) -> tuple[list[_Graph], str]:
    """The project's repositories of a role at `sha` (when indexed there) or at their latest sync."""
    graphs, notes = [], []
    for repo in s.execute(select(Repo).where(Repo.project == project, Repo.role == role)).scalars():
        snap = None
        if sha:
            snap = s.execute(select(Snapshot).where(Snapshot.repo_pk == repo.id, Snapshot.sha == sha,
                                                    Snapshot.status == "ready")).scalar()
        if snap is None and repo.synced_sha:
            snap = s.execute(select(Snapshot).where(Snapshot.repo_pk == repo.id, Snapshot.sha == repo.synced_sha,
                                                    Snapshot.status == "ready")).scalar()
            if snap is not None and sha and role == "monolith":
                notes.append(f"{repo.repo_id} isn't indexed at {sha[:10]}: these facts are from {snap.sha[:10]}")
        if snap is not None:
            graphs.append(_Graph(s, repo, snap))
    return graphs, "; ".join(notes)


# --- a feature's code -----------------------------------------------------------------------------------------------

def _anchors(s: Session, project: str, domain: str, feature: str | None, kind: str = "entry_point") -> list[str]:
    return list(s.execute(select(Anchor.value).where(Anchor.project == project, Anchor.domain == domain,
                                                     Anchor.feature == feature, Anchor.kind == kind)).scalars())


def _slice(g: _Graph, starts: list[Node]) -> tuple[dict[int, Node], dict[int, int], dict[int, str], list[Edge]]:
    """Everything reachable from the entry points (calls, routes, SQL, tables): nodes, depth, confidence, edges."""
    nodes = {n.id: n for n in starts}
    depth = {n.id: 0 for n in starts}
    sure = {n.id: "high" for n in starts}
    edges: list[Edge] = []
    frontier = list(nodes)
    for level in range(1, MAX_DEPTH + 1):
        if not frontier or len(nodes) >= MAX_NODES:
            break
        found = g.edges(frontier, FORWARD)
        pages = [nid for nid in frontier if depth.get(nid) == 0 and nodes[nid].kind == "view"]
        if pages:  # a feature that starts at a page: the URLs it calls and the pages it includes
            found += g.edges(pages, FROM_A_PAGE)
        edges += found
        new = [e for e in found if e.dst not in nodes]
        fresh = g.by_id({e.dst for e in new})
        frontier = []
        for e in new:
            if e.dst in nodes or e.dst not in fresh or len(nodes) >= MAX_NODES:
                continue
            nodes[e.dst] = fresh[e.dst]
            depth[e.dst] = level
            sure[e.dst] = "low" if e.confidence == "low" or sure.get(e.src) == "low" else "high"
            frontier.append(e.dst)
    return nodes, depth, sure, edges


def _fact(g: _Graph, n: Node, confidence: str = "high", summary: str = "", kind: str | None = None) -> dict:
    return {"kind": kind or n.kind, "name": n.name if n.kind != "endpoint" else n.fqn, "summary": summary,
            "confidence": confidence, "lifecycle": g.lifecycle(n), "domain": g.domain_of(n),
            "citations": g.citation(n)}


def _summaries(nodes: dict[int, Node], edges: list[Edge], starts: set[int]) -> dict[int, str]:
    out: dict[int, str] = {}
    reads, writes = defaultdict(list), defaultdict(list)
    for e in edges:
        if e.kind in ("reads", "writes") and e.dst in nodes:
            (reads if e.kind == "reads" else writes)[e.src].append(nodes[e.dst].fqn)
    for nid, n in nodes.items():
        if n.kind == "sql":
            parts = [(n.attrs or {}).get("op", "")]
            if writes[nid]:
                parts.append("writes " + ", ".join(sorted(set(writes[nid]))))
            if reads[nid]:
                parts.append("reads " + ", ".join(sorted(set(reads[nid]))))
            out[nid] = "; ".join(p for p in parts if p)
        elif n.kind == "endpoint":
            out[nid] = f"handled by {(n.attrs or {}).get('handler', '')}".strip()
        elif nid in starts:
            out[nid] = "entry point"
    return out


def _owner(n: Node) -> str:
    return (n.attrs or {}).get("class") or n.fqn


def _entry(g: "_Graph", starts: list[Node]) -> list[Node]:
    """The entry points with the endpoints that route to them: a feature named by its controller method also
    owns its URL."""
    routes = g.edges([n.id for n in starts if n.kind == "method"], ("routes_to",), reverse=True)
    known = {n.id for n in starts}
    return starts + [n for n in g.by_id({e.src for e in routes} - known).values()]


def _incidental(n: Node, runs_sql: bool) -> bool:
    """On the path but not worth an agent's attention: getters and setters, and code a generator wrote (MyBatis
    Example and Criteria classes) unless it runs SQL. They stay in the graph and are walked through."""
    attrs = n.attrs or {}
    if n.kind != "method":
        return False
    return bool(attrs.get("accessor")) or (bool(attrs.get("generated")) and not runs_sql)


def feature_context(project: str, domain: str, key: str, sha: str | None = None) -> dict:
    with session() as s:
        feature = {"domain": domain, "key": key}
        values = _anchors(s, project, domain, key)
        graphs, note = _graphs(s, project, "monolith", sha)
        if not graphs:
            return _result(False, "The monolith isn't indexed yet", feature=feature, facts=[])
        if not values:
            return _result(False, f"No entry points are registered for {domain}/{key}", graphs[0].snap.sha,
                           feature=feature, facts=[])
        facts, missing, left_out = [], [], 0
        for g in graphs:
            starts = []
            for v, found in g.match_many(values).items():
                starts += found
                if not found:
                    missing.append(v)
            if not starts:
                continue
            starts = _entry(g, starts)
            nodes, depth, sure, edges = _slice(g, starts)
            g.prefetch(nodes.values())
            summary = _summaries(nodes, edges, {n.id for n in starts})
            runs_sql = {e.src for e in edges if e.kind == "executes"}
            for nid in sorted(nodes, key=lambda i: (depth[i], ORDER.get(nodes[i].kind, 9), nodes[i].name)):
                if _incidental(nodes[nid], nid in runs_sql) and nid not in {n.id for n in starts}:
                    left_out += 1
                    continue
                facts.append(_fact(g, nodes[nid], sure[nid], summary.get(nid, "")))
        messages = [note] if note else []
        if left_out:
            messages.append(f"{left_out} getters, setters and generated helpers on the path were left out")
        if missing:
            messages.append("Entry points not found in the code: " + ", ".join(sorted(set(missing))))
        return _result(bool(facts), "; ".join(messages) or "", graphs[0].snap.sha, feature=feature, facts=facts)


def impact(project: str, feature: dict | None = None, files: list[dict] | None = None,
           sha: str | None = None) -> dict:
    with session() as s:
        graphs, note = _graphs(s, project, "monolith", sha)
        if not graphs:
            return _result(False, "The monolith isn't indexed yet", files=files or [])
        out_files, callers, hotspots, tables = [], [], [], []
        inside_total = outside_total = 0
        for g in graphs:
            starts: list[Node] = []
            if feature:
                for found in g.match_many(_anchors(s, project, feature["domain"], feature["key"])).values():
                    starts += found
            for f in files or []:
                if f.get("repo") in (None, "", g.repo.repo_id):
                    blobs = select(Manifest.blob_sha).where(Manifest.snapshot_id == g.snap.id,
                                                            Manifest.path == f["path"])
                    starts += list(s.execute(select(Node).where(Node.blob_sha.in_(blobs))).scalars())
            if not starts:
                continue
            entry = _entry(g, starts)
            entry_ids = {n.id for n in entry}
            nodes, _, _, edges = _slice(g, entry)
            g.prefetch(nodes.values())
            code = {nid for nid, n in nodes.items() if n.kind != "table"}
            inside_total += len(code)
            reasons: dict[str, str] = {}
            where: dict[str, dict] = {}  # path -> its lifecycle and domain (a deprecated module's isn't reserved)
            for nid in code:
                path = g.path(nodes[nid].blob_sha)
                if path and path not in reasons:
                    state = g.lifecycle(nodes[nid])
                    reasons[path] = {"module": "in the feature's code (its domain module)",
                                     "deprecated": "in a deprecated module: to delete, not to change"}.get(
                        state, "in the feature's code")
                    where[path] = {"lifecycle": state, "domain": g.domain_of(nodes[nid])}
            incoming = [e for e in g.edges(code, CALLED_BY, reverse=True) if e.src not in nodes]
            sources = g.by_id({e.src for e in incoming})
            g.prefetch(sources.values())
            # who outside the feature uses each file's code (its entry points aside: their callers are to reroute)
            users_of: dict[str, set] = defaultdict(set)
            for e in incoming:
                if e.src in sources and e.dst not in entry_ids:
                    path = g.path(nodes[e.dst].blob_sha)
                    if path:
                        users_of[path].add((sources[e.src].attrs or {}).get("class", sources[e.src].fqn))
            for path in sorted(reasons):
                if len(users_of[path]) >= SHARED_BY:
                    hotspots.append({"repo": g.repo.repo_id, "path": path,
                                     "reason": f"shared: used by {len(users_of[path])} classes outside the feature "
                                               "(not one of its files to reserve)"})
                else:
                    out_files.append({"repo": g.repo.repo_id, "path": path, "reason": reasons[path], **where[path]})
            outside_total += len({e.src for e in incoming})
            fan_in: dict[int, set] = defaultdict(set)  # slice node -> classes outside the feature that use it
            class_fan_in: dict[str, set] = defaultdict(set)  # the same per class (overloads together)
            for e in incoming:
                if e.src in sources:
                    who = (sources[e.src].attrs or {}).get("class", sources[e.src].fqn)
                    fan_in[e.dst].add(who)
                    class_fan_in[_owner(nodes[e.dst])].add(who)
            # Callers of the feature's own code. Code much of the system uses (CommonResult.success, a Util) is a
            # hotspot, listed below, not a reason to list its every caller; nor are getters, setters and generated
            # helpers on the path.
            own = [e for e in incoming if e.src in sources and len(class_fan_in[_owner(nodes[e.dst])]) < WIDELY_USED
                   and not _incidental(nodes[e.dst], False) and not (sources[e.src].attrs or {}).get("generated")]
            reaches: dict[int, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
            sure: dict[int, str] = {}
            for e in own:
                reaches[e.src][e.kind.replace("_", " ")].append(nodes[e.dst].name)
                sure[e.src] = "high" if e.confidence == "high" or sure.get(e.src) == "high" else "low"
            for src_id, how in list(reaches.items())[:MAX_CALLERS]:
                summary = "; ".join(f"{kind} {', '.join(sorted(set(names)))}" for kind, names in how.items())
                callers.append(_fact(g, sources[src_id], sure[src_id], summary, kind="caller"))
            calling = {}
            for e in own:
                path = g.path(sources[e.src].blob_sha)
                if path and path not in calling:
                    calling[path] = sources[e.src]
            for path in sorted(calling):
                state = g.lifecycle(calling[path])
                out_files.append({"repo": g.repo.repo_id, "path": path, "lifecycle": state,
                                  "domain": g.domain_of(calling[path]),
                                  "reason": "in a deprecated module: to delete, not to reroute"
                                  if state == "deprecated" else "calls the feature's code"})
            for nid, who in sorted(fan_in.items(), key=lambda kv: -len(kv[1]))[:15]:
                if len(who) >= SHARED_BY and not _incidental(nodes[nid], False):
                    hotspots.append({"repo": g.repo.repo_id, "path": g.path(nodes[nid].blob_sha) or nodes[nid].name,
                                     "reason": f"{nodes[nid].name}: {len(who)} callers outside the feature"})
            for nid, n in nodes.items():  # tables the rest of the code uses too
                if n.kind != "table":
                    continue
                users = [e for e in g.edges([nid], ("reads", "writes"), reverse=True) if e.src not in nodes]
                if users:
                    tables.append({"kind": "table", "name": n.fqn, "confidence": "high", "lifecycle": "legacy",
                                   "domain": g.domain_of(n),
                                   "summary": f"also used by {len(users)} SQL statement(s) outside the feature",
                                   "citations": []})
        readiness = (round(inside_total / (inside_total + outside_total), 2) if inside_total else None)
        return _result(bool(out_files), note, graphs[0].snap.sha, files=out_files or files or [],
                       callers=callers + tables, hotspots=hotspots, readiness=readiness)


def _words(text: str) -> set[str]:
    return {w for w in "".join(c if c.isalnum() else " " for c in text.lower()).split() if len(w) > 2}


def reuse_check(project: str, capability: str, domain: str | None = None) -> dict:
    """APIs that already exist in the migrated code and look like the capability (its words in their path or
    handler), and every API of the domain's own: the services' endpoints, and the endpoints of the domain modules
    carved out in the monolith (not of a deprecated one: that is code to delete)."""
    words = _words(capability)
    with session() as s:
        services, _ = _graphs(s, project, "service")
        monoliths, _ = _graphs(s, project, "monolith")
        apis, sha = [], None
        for g in services:
            serves = g.repo.domain or (domain if domain and domain.lower() in g.repo.repo_id.lower() else None)
            own = bool(domain) and serves == domain
            for n in g.nodes(Node.kind == "endpoint"):
                text = f"{n.fqn} {(n.attrs or {}).get('handler', '')}".lower()
                if own or any(w in text for w in words):
                    apis.append({"name": n.fqn, "domain": serves, "kind": "rest", "lifecycle": "service",
                                 "citations": g.citation(n)})
            sha = sha or g.snap.sha
        for g in monoliths:
            if not g.modules():
                continue
            endpoints = g.nodes(Node.kind == "endpoint")
            g.prefetch(endpoints)
            for n in endpoints:
                module = g.module_of(n)
                if module is None or module[1]:
                    continue
                text = f"{n.fqn} {(n.attrs or {}).get('handler', '')}".lower()
                if module[0] == domain or any(w in text for w in words):
                    apis.append({"name": n.fqn, "domain": module[0], "kind": "rest", "lifecycle": "module",
                                 "citations": g.citation(n)})
            sha = sha or g.snap.sha
        if not services and not any(g.modules() for g in monoliths):
            return _result(True, "No migrated service or domain module is indexed yet", apis=[])
        return _result(True, "", sha, apis=apis)


def _route(n: Node) -> tuple[str, str]:
    """An endpoint as (verb, path) to compare a module's with a service's: path variables named alike
    ({id}, {loanId} → {}), no trailing slash, no context path before /api."""
    attrs = n.attrs or {}
    path = attrs.get("path") or n.name
    path = "/".join("{}" if p.startswith("{") else p for p in path.rstrip("/").split("/")) or "/"
    return (attrs.get("verb") or "").upper(), path.lower()


def parity(project: str, domain: str) -> dict:
    """The domain's module endpoints (in the monolith) paired with its service's (same verb and path): what the
    parity tests compare and the canary switch routes between, and what one side has that the other doesn't."""
    with session() as s:
        monoliths, _ = _graphs(s, project, "monolith")
        services, _ = _graphs(s, project, "service")
        module: dict[tuple[str, str], dict] = {}
        for g in monoliths:
            endpoints = g.nodes(Node.kind == "endpoint")
            g.prefetch(endpoints)
            for n in endpoints:
                found = g.module_of(n)
                if found and found[0] == domain:
                    module.setdefault(_route(n), _fact(g, n))
        service: dict[tuple[str, str], dict] = {}
        for g in services:
            if g.repo.domain and g.repo.domain != domain:
                continue
            if not g.repo.domain and domain.lower() not in g.repo.repo_id.lower():
                continue
            for n in g.nodes(Node.kind == "endpoint"):
                service.setdefault(_route(n), _fact(g, n))

        def loose(route):  # a verb one side doesn't say (XML-mapped, Struts) matches any
            return route[1]

        pairs, module_only = [], []
        unmatched = dict(service)
        for route, fact in module.items():
            other = unmatched.pop(route, None)
            if other is None and not route[0]:
                other = next((unmatched.pop(r) for r in list(unmatched) if loose(r) == loose(route)), None)
            if other is not None:
                pairs.append({"route": f"{route[0] + ' ' if route[0] else ''}{route[1]}", "module": fact,
                              "service": other})
            else:
                module_only.append(fact)
        state = s.get(DomainState, (project, domain))
        sha = (monoliths[0].snap.sha if monoliths else services[0].snap.sha if services else None)
        message = "" if module or service else f"No endpoints of {domain}'s module or service are indexed yet"
        return _result(bool(module or service), message, sha, domain=domain, pairs=pairs, module_only=module_only,
                       service_only=list(unmatched.values()),
                       module_state=state.module if state is not None else "active")


def set_module_state(project: str, domain: str, state: str) -> dict:
    """The Studio says a domain's module is deprecated (all traffic on its service) or active again."""
    if state not in ("active", "deprecated"):
        return _result(False, "state is active or deprecated", domain=domain, module_state=None)
    with session() as s:
        row = s.get(DomainState, (project, domain)) or DomainState(project=project, domain=domain)
        row.module = state
        s.add(row)
    return _result(True, "", domain=domain, module_state=state)


def task_pack(project: str, run_id: str, stage: str, feature: dict, sha: str | None = None) -> dict:
    """A step's legacy code (the feature's slice and its outside callers) and the migrated APIs of its domain."""
    context = feature_context(project, feature["domain"], feature["key"], sha)
    reach = impact(project, feature=feature, sha=sha)
    apis = reuse_check(project, feature["key"], feature["domain"])["apis"]
    facts = context["facts"] + [f for f in reach.get("callers", [])]
    return _result(bool(facts) or bool(apis), context["message"], context["graph_sha"], run_id=run_id, stage=stage,
                   facts=facts, target_apis=apis)


# --- the Studio's domains and features ------------------------------------------------------------------------------

def register_anchors(project: str, domains: list[dict], features: list[dict],
                     contracts: list[dict] | None = None) -> dict:
    """The Studio's domains, features and (since 1.9) the contracts between domains: each contract's provider,
    status and consumers, and its operations (verb and path), which name the calls between repositories (links.py)."""
    with session() as s:
        s.query(Anchor).filter(Anchor.project == project).delete()
        rows = []
        for d in domains:
            rows += [Anchor(project=project, domain=d["key"], feature=None, kind="package", value=p)
                     for p in d.get("owned_packages") or []]
            rows += [Anchor(project=project, domain=d["key"], feature=None, kind="table", value=t.upper())
                     for t in d.get("owned_tables") or []]
            # classes and methods (of a class split between domains) found from the code map's clusters
            rows += [Anchor(project=project, domain=d["key"], feature=None, kind="class", value=c)
                     for c in d.get("owned_classes") or []]
            rows += [Anchor(project=project, domain=d["key"], feature=None, kind="method", value=m)
                     for m in d.get("owned_methods") or []]
            rows += [Anchor(project=project, domain=d["key"], feature=None, kind="module_package", value=p)
                     for p in d.get("module_packages") or []]
            rows += [Anchor(project=project, domain=d["key"], feature=None, kind="module_path",
                            value=p.strip("/") + "/") for p in d.get("module_paths") or [] if p.strip("/")]
        for f in features:
            ref = f["feature"]
            rows += [Anchor(project=project, domain=ref["domain"], feature=ref["key"], kind="entry_point", value=v)
                     for v in f.get("entry_points") or []]
        for c in contracts or []:
            rows.append(Anchor(project=project, domain=c["provider"], feature=c["key"], kind="contract",
                               value=c.get("status") or "approved"))
            rows += [Anchor(project=project, domain=c["provider"], feature=c["key"], kind="contract_use", value=d)
                     for d in c.get("consumers") or []]
            rows += [Anchor(project=project, domain=c["provider"], feature=c["key"], kind="contract_op",
                            value=f"{(o.get('verb') or '*').upper()} {o['path']}"[:1024])
                     for o in c.get("operations") or [] if o.get("path")]
        if rows:  # one statement for them all: on a remote database, a round trip per anchor is what took time
            s.execute(insert(Anchor), [{"project": a.project, "domain": a.domain, "feature": a.feature,
                                        "kind": a.kind, "value": a.value} for a in rows])
        s.flush()
        graphs, _ = _graphs(s, project, "monolith")
        if not graphs:
            return _result(True, "Registered; the monolith isn't indexed yet, so nothing was matched",
                           registered=len(rows), unresolved=[])
        unresolved = []
        classes = {n.fqn for g in graphs for n in g.nodes(Node.kind.in_(("class", "interface", "enum")))}
        tables = {n.fqn for g in graphs for n in g.by_id({e.dst for e in s.execute(select(Edge).where(
            Edge.snapshot_id.in_([g.snap.id for g in graphs]), Edge.kind.in_(("reads", "writes")))).scalars()
        }).values()}
        values = [v for f in features for v in f.get("entry_points") or []]
        matched = [g.match_many(values) for g in graphs]  # each graph read once for every feature's entry points
        for f in features:
            ref = f["feature"]
            for v in f.get("entry_points") or []:
                if not any(m.get(v) for m in matched):
                    unresolved.append({"feature": ref, "domain": ref["domain"], "value": v,
                                       "reason": "no such entry point in the code"})
        for d in domains:
            for p in d.get("owned_packages") or []:
                if not any(c == p or c.startswith(p + ".") for c in classes):
                    unresolved.append({"domain": d["key"], "value": p, "reason": "no classes in this package"})
            for t in d.get("owned_tables") or []:
                if t.upper() not in tables:
                    unresolved.append({"domain": d["key"], "value": t, "reason": "no SQL uses this table"})
            for c in d.get("owned_classes") or []:
                if c not in classes:
                    unresolved.append({"domain": d["key"], "value": c, "reason": "no such class in the code"})
            for m in d.get("owned_methods") or []:
                if m.split("#", 1)[0] not in classes:
                    unresolved.append({"domain": d["key"], "value": m, "reason": "no such class in the code"})
        answer = _result(True, "", graphs[0].snap.sha, registered=len(rows), unresolved=unresolved)
    warm(project)  # new anchors: a new domain map and drift
    return answer


# --- keeping up with the code ---------------------------------------------------------------------------------------

_syncing: set[tuple[str, str, str]] = set()
_syncing_lock = threading.Lock()


def sync(project: str, repo_id: str, sha: str, wait: bool = False, current: bool = False) -> dict:
    """Index the repository at the commit, in the background (CI doesn't wait for it): its status says when done.
    `current`: the commit becomes the graph's synced one even when it doesn't follow it (the project's branch)."""
    with session() as s:
        if s.execute(select(Repo).where(Repo.project == project, Repo.repo_id == repo_id)).scalar() is None:
            return _result(False, f"Unknown repository {repo_id!r}", accepted=False, repo_id=repo_id, sha=sha)
    key = (project, repo_id, sha)
    with _syncing_lock:
        if key in _syncing:
            return _result(True, "Already syncing", accepted=True, repo_id=repo_id, sha=sha)
        _syncing.add(key)

    def work():
        try:
            indexer.index(project, repo_id, sha, current=current)
        except Exception:  # noqa: BLE001 - recorded on the repository (status shows it)
            pass
        else:
            warm(project, wait=wait)  # the new commit's code map, drift and domain map, before anyone asks
        finally:
            with _syncing_lock:
                _syncing.discard(key)

    if wait:
        work()
    else:
        threading.Thread(target=work, name=f"sync-{repo_id}", daemon=True).start()
    return _result(True, "", accepted=True, repo_id=repo_id, sha=sha)


def _same_url(a: str | None, b: str | None) -> bool:
    def norm(u):
        return (u or "").strip().rstrip("/").removesuffix(".git").lower()
    return bool(a) and norm(a) == norm(b)


def register_repos(project: str, repos: list[dict]) -> dict:
    """Register (or update) repositories the Studio knows about: {repo_id, role, domain, url, path, branch}. One already
    registered with the same URL keeps its id (and its own copy, if it was registered by hand with one).

    Otherwise the Code Brain keeps its own mirror, under CODEBRAIN_DATA_DIR/repos, and never writes to anyone else's:
    cloned from `path` (the Studio's mirror on a shared disk: no credentials needed) or else from the URL, with the URL
    as a second remote so a merge the Studio hasn't fetched yet can still be fetched. Cloning runs in the background
    (status "cloning"), then the project's `branch` is indexed (the default branch without one); a failure shows in
    the repository's status."""
    from pathlib import Path

    from codebrain import config, gitsrc

    results, to_clone, to_sync = [], [], []
    for r in repos:
        repo_id, role, url = r["repo_id"], r.get("role") or "service", r.get("url") or ""
        branch = (r.get("branch") or "").strip() or "HEAD"  # what a repository never synced is indexed at
        given = r.get("path") or ""
        source = given if given and Path(given).exists() else url
        with session() as s:
            existing = next((x for x in s.execute(select(Repo).where(Repo.project == project)).scalars()
                             if x.repo_id == repo_id or _same_url(x.url, url)), None)
            if existing is not None and existing.path and Path(existing.path).exists():
                existing.role, existing.url = role, url or existing.url
                existing.domain = r.get("domain") or existing.domain
                if existing.synced_sha is None and existing.sync_status != "syncing":
                    to_sync.append((existing.repo_id, branch))
                results.append({"repo_id": existing.repo_id, "url": url, "status": "updated", "message": ""})
                continue
            if not source:
                results.append({"repo_id": repo_id, "url": url, "status": "failed",
                                "message": "neither a readable copy nor a URL to clone"})
                continue
            final_id = existing.repo_id if existing is not None else repo_id
            own = config.data_dir() / "repos" / project / f"{final_id}.git"
            if existing is None:
                existing = Repo(project=project, repo_id=final_id, role=role, url=url, path=str(own))
                s.add(existing)
            existing.path, existing.role, existing.url = str(own), role, url or existing.url
            existing.domain = r.get("domain") or existing.domain
            if own.exists():
                if existing.synced_sha is None:
                    to_sync.append((final_id, branch))
                results.append({"repo_id": final_id, "url": url, "status": "updated", "message": ""})
            else:
                existing.sync_status, existing.sync_error = "cloning", None
                to_clone.append((final_id, source, url, own, branch))
                results.append({"repo_id": final_id, "url": url, "status": "cloning", "message": ""})

    def clone(repo_id: str, source: str, url: str, own: Path, branch: str) -> None:
        try:
            gitsrc.clone_mirror(source, own)
            if url and source != url:
                gitsrc.add_remote(own, "upstream", url)  # merges the shared copy hasn't fetched yet
        except (gitsrc.GitError, OSError) as e:
            with session() as s:
                row = s.execute(select(Repo).where(Repo.project == project, Repo.repo_id == repo_id)).scalar()
                row.sync_status, row.sync_error = "failed", f"Couldn't clone {source}: {e}"[:4000]
            return
        sync(project, repo_id, branch, wait=True)

    for job in to_clone:
        threading.Thread(target=clone, args=job, name=f"clone-{job[0]}", daemon=True).start()
    for repo_id, branch in to_sync:
        sync(project, repo_id, branch)
    failed = [r for r in results if r["status"] == "failed"]
    return _result(not failed or len(failed) < len(results),
                   "; ".join(f"{r['repo_id']}: {r['message']}" for r in failed), repos=results)


def status(project: str) -> dict:
    with session() as s:
        repos = [{"repo_id": r.repo_id, "role": r.role, "domain": r.domain, "synced_sha": r.synced_sha,
                  "status": r.sync_status, "message": (r.sync_error or "") if r.sync_status == "failed" else ""}
                 for r in s.execute(select(Repo).where(Repo.project == project)).scalars()]
        deprecated = sorted(d.domain for d in s.execute(select(DomainState).where(
            DomainState.project == project, DomainState.module == "deprecated")).scalars())
    return _result(bool(repos), "" if repos else "No repositories are registered for this project", repos=repos,
                   ui_url=None, deprecated_modules=deprecated, contract_version=CONTRACT_VERSION)
