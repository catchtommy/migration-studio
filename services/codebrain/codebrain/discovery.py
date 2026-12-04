"""What discovery needs from the graph, before any domain exists: the monolith's code grouped by how it hangs together
(candidate bounded contexts), and a domain's entry points with what each reaches (candidate features).

Clusters come from the code itself: classes that call, inject or create one another, and the tables their SQL writes
and reads, grouped by community detection (Louvain, fixed seed: the same commit gives the same clusters). Code used
from all over (results, utilities, DTOs) would glue everything into one cluster, so it is set apart as shared. The
clusters are a starting point with evidence, not the answer: people decide the boundaries at the gate."""

import logging
import re
from collections import Counter, defaultdict

from sqlalchemy import select

from codebrain.db import Node, session
from codebrain.query import TYPES, _chunks, _entry, _graphs, _result, _slice, once

ENTRY_KINDS = ("endpoint", "job")
LINKS = ("calls", "injects", "instantiates")
# What binds code together: a class and what it implements or extends most (one unit: calls reach the interface,
# the implementation writes the tables), then writing a table, then a call or a read
WRITE, READ, CALL, INHERIT = 3.0, 1.0, 1.0, 5.0
_env = __import__("os").environ.get
# a class used by (or using) this share of all classes, at least SHARED_MIN, is shared (or a hub), no one context's
SHARED_SHARE = float(_env("CODEBRAIN_SHARED_SHARE", "0.05"))
SHARED_MIN = 8
SMALL = 3  # clusters with fewer classes, and no entry point or table, are listed as leftovers
GOD_METHODS = int(_env("CODEBRAIN_GOD_METHODS", "25"))  # this many real methods: clustered method by method
SPLIT_SHARE = 0.15  # a god class is "split" when this share of its methods or more goes to another cluster
CORE_READ = 0.2  # a read of a table read all over binds this much (writes keep their weight)
SEED = 1
RESOLUTION = float(_env("CODEBRAIN_CLUSTER_RESOLUTION", "0.6"))  # below 1: fewer, larger clusters
SHOW = {"classes": 12, "entry_points": 10, "packages": 6, "writes": 15, "reads": 10, "depends_on": 6}
MAX_CLUSTERS = 60
MAX_ENTRIES = 300
log = logging.getLogger(__name__)
_maps: dict[tuple, dict] = {}  # (project, repo, commit, when indexed) -> its code map (node ids are that index's)
GENERIC = {"controller", "service", "impl", "dao", "mapper", "dto", "param", "result", "vo", "po", "bo", "entity",
           "model", "example", "criteria", "util", "utils", "helper", "manager", "config", "action", "form", "bean",
           "repository", "api", "client", "request", "response", "query", "detail", "list", "info", "item", "base",
           "abstract", "default", "common", "handler", "task", "job", "listener", "exception", "test", "ext"}


def _words(name: str) -> list[str]:
    """A class name's words, generic ones aside: OmsOrderReturnApplyController -> oms, order, return, apply."""
    return [w for w in (p.lower() for p in re.findall(r"[A-Z]+(?=[A-Z][a-z]|\d|$)|[A-Z]?[a-z]+|\d+", name))
            if len(w) > 1 and w not in GENERIC and not w.isdigit()]


def code_map(project: str, sha: str | None = None) -> dict:
    """The monolith's code as candidate bounded contexts, with the evidence for each."""
    with session() as s:
        graphs, note = _graphs(s, project, "monolith", sha)
        if not graphs:
            return _result(False, "The monolith isn't indexed yet", clusters=[], shared=[], contested_tables=[],
                           packages=[], tables=[])
        g = graphs[0]
        key = (project, g.repo.repo_id, g.snap.sha, str(g.snap.finished_at))  # re-indexed: new ids
        found = once(_maps, key, lambda: _code_map(g))
        return {k: v for k, v in {**found, "message": note}.items() if not k.startswith("_")}


def _code_map(g) -> dict:
    """The clusters, worked out on *units*: a class, or for a god class (GOD_METHODS methods or more) each of its
    methods, so one class serving several business areas doesn't glue them together; it is placed where most of its
    methods go, and said to be split. Hubs (classes calling a large share of the code) and shared code (called by a
    large share) are set apart; reads of core tables (read all over) count for less."""
    import networkx as nx
    from networkx.algorithms.community import louvain_communities, modularity

    types = [n for n in g.nodes(Node.kind.in_(TYPES))
             if not (n.attrs or {}).get("generated") or not n.name.endswith(("Example", "Criteria"))]
    type_of = {n.fqn: n for n in types}
    members = g.nodes(Node.kind.in_(("method", *ENTRY_KINDS)))
    owner: dict[int, str] = {n.id: n.fqn for n in types}  # node -> the class it belongs to
    method_name: dict[int, str] = {}
    sizes: Counter = Counter()  # class -> its real methods (accessors and generated code aside)
    for n in members:
        attrs = n.attrs or {}
        cls = attrs.get("class")
        if n.kind == "method" and cls in type_of:
            owner[n.id] = cls
            method_name[n.id] = attrs.get("method") or n.name.rsplit(".", 1)[-1]
            if not attrs.get("accessor") and not attrs.get("generated"):
                sizes[cls] += 1
    god = {c for c, k in sizes.items() if k >= GOD_METHODS}

    def unit(node_id: int) -> str | None:
        cls = owner.get(node_id)
        if cls is None or cls not in god:
            return cls
        return f"{cls}#{method_name[node_id]}" if node_id in method_name else None  # its fields glue nothing

    def class_of(u: str) -> str:
        return u.split("#", 1)[0]

    ids = list(owner)
    entry_nodes = {n.id: n for n in members if n.kind in ENTRY_KINDS}
    edges = g.edges(ids, (*LINKS, "extends", "implements", "executes")) + g.edges(list(entry_nodes), ("routes_to",))
    entries: dict[str, list[Node]] = defaultdict(list)  # unit -> the entry points that route to it
    links: Counter = Counter()  # (unit, unit) -> calls, injections, creations
    inherits: Counter = Counter()  # (class, what it extends or implements)
    runs: dict[int, set[str]] = defaultdict(set)  # sql node -> units that run it
    for e in edges:
        if e.kind == "routes_to":
            u = unit(e.dst) if e.src in entry_nodes else None
            if u:
                entries[u].append(entry_nodes[e.src])
            continue
        if e.kind == "executes":
            u = unit(e.src)
            if u:
                runs[e.dst].add(u)
            continue
        if e.kind in ("extends", "implements"):
            a, b = owner.get(e.src), owner.get(e.dst)
            if a and b and a != b and a not in god and b not in god:
                inherits[(a, b)] += 1
            continue
        a, b = unit(e.src), unit(e.dst)
        if a and b and a != b:
            links[(a, b)] += 1
    table_use: dict[tuple[str, str], float] = defaultdict(float)  # (unit, table) -> weight
    writers: dict[str, set[str]] = defaultdict(set)  # table -> units writing it
    readers: dict[str, set[str]] = defaultdict(set)
    sql_edges = g.edges(list(runs), ("reads", "writes"))
    tables = g.by_id({e.dst for e in sql_edges})
    for e in sql_edges:
        table = tables.get(e.dst)
        if table is None:
            continue
        for u in runs[e.src]:
            table_use[(u, table.fqn)] += WRITE if e.kind == "writes" else READ
            (writers if e.kind == "writes" else readers)[table.fqn].add(u)

    # Code used from all over (shared) and code that uses all over (hubs) would glue every context into one
    limit = max(SHARED_MIN, int(SHARED_SHARE * len(types)))
    users: dict[str, set[str]] = defaultdict(set)
    uses: dict[str, set[str]] = defaultdict(set)
    for (a, b) in links:
        users[b].add(class_of(a))  # by class: 14 methods of one god class are one user, not 14
        uses[a].add(b)  # by unit: a facade calling both halves of a split class glues them
    entry_classes = {class_of(u) for u in entries}
    shared = {u for u, who in users.items() if len(who) >= limit and class_of(u) not in entry_classes}
    hubs = {u for u, what in uses.items() if len(what) >= limit and u not in shared and not entries.get(u)}
    apart = shared | hubs
    core = {t for t, who in readers.items() if len(who) >= limit}  # read all over: a weak sign of belonging

    # Built in name order, so the clusters depend on the code only (not on database ids): Louvain's result depends
    # on the order it meets the nodes in
    graph = nx.Graph()

    def add(a: str, b: str, w: float) -> None:
        graph.add_edge(a, b, weight=graph.get_edge_data(a, b, {}).get("weight", 0.0) + w)

    for (a, b), n in sorted(links.items()):
        if a not in apart and b not in apart:
            add(a, b, CALL * n)
    for (a, b), n in sorted(inherits.items()):
        if a not in apart and b not in apart:
            add(a, b, INHERIT * n)
    for (u, table), w in sorted(table_use.items()):
        if u not in apart:
            if table in core and u not in writers[table]:
                w *= CORE_READ
            add(u, f"table:{table}", w)
    for u in sorted(entries):
        if u not in apart:
            graph.add_node(u)
    communities = (louvain_communities(graph, weight="weight", seed=SEED, resolution=RESOLUTION)
                   if graph.number_of_nodes() else [])
    score = round(modularity(graph, communities, weight="weight"), 2) if graph.number_of_edges() else None

    cluster_of: dict[str, int] = {}  # unit -> cluster
    found = []
    for group in communities:
        units = sorted(m for m in group if not m.startswith("table:"))
        if units:
            found.append(units)
    found.sort(key=lambda us: (-len({class_of(u) for u in us}), us[0]))
    for i, units in enumerate(found):
        for u in units:
            cluster_of[u] = i

    # A class goes where its units go; a god class where most of its methods go, and is said to be split
    placed: dict[int, list[str]] = defaultdict(list)
    split = []
    by_class: dict[str, Counter] = defaultdict(Counter)
    for u, i in cluster_of.items():
        by_class[class_of(u)][i] += 1
    for cls, counts in by_class.items():
        i, _ = counts.most_common(1)[0]
        placed[i].append(cls)
        if cls in god and len(counts) > 1:
            total = sum(counts.values())
            big = [(j, n) for j, n in counts.most_common() if n >= max(2, SPLIT_SHARE * total)]
            if len(big) > 1:
                split.append((cls, total, big))

    g.prefetch([type_of[c] for c in type_of])
    package_total = Counter((n.attrs or {}).get("package") or "" for n in types)
    between: Counter = Counter()
    internal: Counter = Counter()  # cluster -> calls inside it
    external: Counter = Counter()  # cluster -> calls in or out of it (code set apart aside)
    degree: Counter = Counter()  # class -> calls within its cluster
    for (a, b), n in links.items():
        ca, cb = cluster_of.get(a), cluster_of.get(b)
        if ca is not None and ca == cb:
            internal[ca] += n
            degree[class_of(a)] += n
            degree[class_of(b)] += n
        elif a not in apart and b not in apart:
            for c in {ca, cb} - {None}:
                external[c] += n
            if ca is not None and cb is not None:
                between[(ca, cb)] += n

    clusters, leftovers, members_of = [], [], {}
    for i, units in enumerate(found):
        classes = sorted(set(placed.get(i, [])))
        inside = set(units)
        entry_list = [n for u in units for n in entries.get(u, [])]
        writes = sorted({t for t in writers if writers[t] & inside},
                        key=lambda t: -sum(table_use[(u, t)] for u in inside))
        reads = sorted({t for t in readers if readers[t] & inside} - set(writes))
        if len(classes) < SMALL and not entry_list and not writes:
            leftovers += classes
            continue
        if len(clusters) >= MAX_CLUSTERS:
            leftovers += classes
            continue
        central = sorted(classes or {class_of(u) for u in units},
                         key=lambda c: (-degree[c] - 3 * sum(len(entries.get(u, [])) for u in units
                                                             if class_of(u) == c), c))
        packages = Counter((type_of[c].attrs or {}).get("package") or "" for c in classes)
        words = Counter(w for c in classes for w in _words(c.rsplit(".", 1)[-1]))
        cid = f"c{len(clusters) + 1}"
        members_of[cid] = {"units": sorted(inside), "entries": sorted(n.id for n in entry_list)}
        clusters.append({
            "id": cid,
            "hint": [w for w, _ in words.most_common(4)],
            "classes": len(classes),
            "central": [{"name": c.rsplit(".", 1)[-1], "fqn": c, "citations": g.citation(type_of[c])}
                        for c in central[:SHOW["classes"]] if c in type_of],
            "packages": [{"package": p, "classes": n, "of": package_total[p], "whole": n == package_total[p]}
                         for p, n in packages.most_common(SHOW["packages"])],
            "entry_points": len(entry_list),
            "entry_samples": [n.fqn for n in entry_list[:SHOW["entry_points"]]],
            "writes": writes[:SHOW["writes"]], "writes_total": len(writes),
            "reads": reads[:SHOW["reads"]], "reads_total": len(reads),
            "cohesion": (round(internal[i] / (internal[i] + external[i]), 2)
                         if internal[i] + external[i] else None),
            "_index": i,
        })
    by_index = {c["_index"]: c["id"] for c in clusters}
    for c in clusters:
        deps = Counter({by_index[b]: n for (a, b), n in between.items() if a == c["_index"] and b in by_index})
        c["depends_on"] = [{"cluster": k, "calls": n} for k, n in deps.most_common(SHOW["depends_on"])]
        c.pop("_index")
    written_by = {t: {by_index.get(cluster_of.get(u)) for u in us} - {None} for t, us in writers.items()}
    contested = [{"table": t, "clusters": sorted(cs)} for t, cs in sorted(written_by.items()) if len(cs) > 1]
    shared_list = sorted(shared, key=lambda u: (-len(users[u]), u))
    hub_list = sorted(hubs, key=lambda u: (-len(uses[u]), u))
    god_list = [{"name": cls.rsplit(".", 1)[-1], "fqn": cls, "methods": total, "clusters": shown}
                for cls, total, big in sorted(split, key=lambda s: -s[1])
                if len(shown := [{"cluster": by_index[j], "methods": n} for j, n in big if j in by_index]) > 1]
    sizes_ = sorted((c["classes"] for c in clusters), reverse=True)
    stats = {"clusters": len(clusters), "classes": len(types),
             "largest_share": round(sizes_[0] / len(types), 2) if sizes_ and types else None,
             "modularity": score, "shared": len(shared), "hubs": len(hubs), "god_classes": len(god),
             "split_classes": len(god_list), "core_tables": len(core), "leftovers": len(leftovers),
             "entry_points": len(entry_nodes),
             "entry_points_in_clusters": sum(c["entry_points"] for c in clusters)}
    return _result(True, "", g.snap.sha, repo_id=g.repo.repo_id, classes=len(types), stats=stats,
                   clusters=clusters,
                   shared=[{"name": class_of(u).rsplit(".", 1)[-1] + (f".{u.split('#', 1)[1]}" if "#" in u else ""),
                            "fqn": u, "used_by": len(users[u])} for u in shared_list[:30]],
                   shared_total=len(shared), leftovers=len(leftovers),
                   hubs=[{"name": class_of(u).rsplit(".", 1)[-1] + (f".{u.split('#', 1)[1]}" if "#" in u else ""),
                          "fqn": u, "uses": len(uses[u])} for u in hub_list[:20]],
                   god_classes=god_list[:30], core_tables=sorted(core),
                   contested_tables=contested,
                   packages=[{"package": p, "classes": n} for p, n in sorted(package_total.items()) if p],
                   tables=[{"table": t, "written": t in writers, "writers": len(writers.get(t, ()))}
                           for t in sorted(set(writers) | set(readers))],
                   _members=members_of)


def entry_points(project: str, packages: list[str] | None = None, files: list[str] | None = None,
                 sha: str | None = None, clusters: list[str] | None = None) -> dict:
    """The URLs, scheduled jobs and message listeners of a domain, each with the tables it writes and reads and the
    code outside the domain it reaches: candidate features. The domain is the code map's `clusters` it was made of
    (at commit `sha`: ids are a commit's), which holds however the code is packaged; else its handlers' `packages`
    (prefixes) or `files`."""
    prefixes = [p.strip().rstrip(".") for p in packages or [] if p.strip()]
    paths = {f.strip().lstrip("/") for f in files or [] if f.strip()}
    with session() as s:
        graphs, note = _graphs(s, project, "monolith", sha)
        if not graphs:
            return _result(False, "The monolith isn't indexed yet", entries=[])
        g = graphs[0]
        in_clusters: set[int] | None = None
        own_classes: set[str] = set()
        if clusters:
            key = (project, g.repo.repo_id, g.snap.sha, str(g.snap.finished_at))  # re-indexed: new ids
            if key not in _maps:
                _maps[key] = _code_map(g)
            members = _maps[key].get("_members") or {}
            unknown = [c for c in clusters if c not in members]
            if unknown and len(unknown) == len(clusters):
                return _result(False, f"The code map at {g.snap.sha[:10]} has no cluster {', '.join(unknown)}",
                               entries=[])
            in_clusters = {i for c in clusters for i in (members.get(c) or {}).get("entries", [])}
            own_classes = {u.split("#", 1)[0] for c in clusters for u in (members.get(c) or {}).get("units", [])}
        candidates = g.nodes(Node.kind.in_(ENTRY_KINDS))
        routes = g.edges([n.id for n in candidates], ("routes_to",))
        handlers = g.by_id({e.dst for e in routes})
        g.prefetch([*candidates, *handlers.values()])
        handler_of: dict[int, Node] = {}
        for e in routes:
            if e.dst in handlers:
                handler_of.setdefault(e.src, handlers[e.dst])

        def ours(n: Node) -> bool:
            package = g.package(n) or ""
            return (any(package == p or package.startswith(p + ".") for p in prefixes)
                    or (g.path(n.blob_sha) or "") in paths)

        if in_clusters is not None:  # the clusters', and any the packages or files add
            chosen = [n for n in candidates if n.id in handler_of
                      and (n.id in in_clusters or ((prefixes or paths) and ours(handler_of[n.id])))]
        elif prefixes or paths:
            chosen = [n for n in candidates if n.id in handler_of and ours(handler_of[n.id])]
        else:
            chosen = [n for n in candidates if n.id in handler_of]
        chosen.sort(key=lambda n: ((handler_of[n.id].attrs or {}).get("class", ""), n.fqn))
        out = []
        for n in chosen[:MAX_ENTRIES]:
            nodes, _, _, edges = _slice(g, _entry(g, [n]))
            g.prefetch(nodes.values())
            writes = sorted({nodes[e.dst].fqn for e in edges if e.kind == "writes" and e.dst in nodes})
            reads = sorted({nodes[e.dst].fqn for e in edges if e.kind == "reads" and e.dst in nodes} - set(writes))
            outside = Counter()
            for m in nodes.values():
                if m.kind in TYPES or m.kind == "method":
                    package = g.package(m) or ""
                    cls = m.fqn if m.kind in TYPES else (m.attrs or {}).get("class", "")
                    if own_classes:
                        if package and cls not in own_classes and not any(
                                package == p or package.startswith(p + ".") for p in prefixes):
                            outside[package] += 1
                    elif package and prefixes and not any(package == p or package.startswith(p + ".")
                                                          for p in prefixes):
                        outside[package] += 1
            h = handler_of[n.id]
            attrs = n.attrs or {}
            out.append({"kind": "url" if n.kind == "endpoint" else attrs.get("trigger") or "job",
                        "name": n.fqn,
                        "handler": attrs.get("handler") or h.name,
                        "handler_class": (h.attrs or {}).get("class", ""),
                        "writes": writes, "reads": reads,
                        "sql": sum(1 for m in nodes.values() if m.kind == "sql"),
                        "outside": [p for p, _ in outside.most_common(4)],
                        "citations": g.citation(n)})
        message = note
        if len(chosen) > MAX_ENTRIES:
            message = "; ".join(filter(None, [note, f"the first {MAX_ENTRIES} of {len(chosen)} entry points"]))
        return _result(True, message, g.snap.sha, entries=out, total=len(chosen))



# --- drift: the code against the approved domains and features ------------------------------------------------------

_drift: dict[tuple, dict] = {}  # (project, repo, commit, the anchors) -> its drift


def drift(project: str, sha: str | None = None) -> dict:
    """Where the monolith's code no longer fits the domains and features registered with the graph: packages and
    written tables no domain owns, feature entry points that match no code, entry points in a domain's code that no
    feature covers, and tables one domain owns that another's code writes. The current state, each item with a stable
    key: the Studio keeps the ones people have reviewed, so what is new after a sync stands out."""
    from codebrain.db import Anchor

    with session() as s:
        graphs, note = _graphs(s, project, "monolith", sha)
        if not graphs:
            return _result(False, "The monolith isn't indexed yet", **_EMPTY)
        anchors = sorted((a.kind, a.domain or "", a.feature or "", a.value)
                         for a in s.execute(select(Anchor).where(Anchor.project == project)).scalars())
        if not any(k in ("package", "table", "class", "method", "module_package", "module_path") for k, *_ in anchors):
            return _result(False, "No domains are registered with the code graph yet: drift is measured against "
                                  "the approved domains", **_EMPTY)
        g = graphs[0]
        key = (project, g.repo.repo_id, g.snap.sha, str(g.snap.finished_at), tuple(anchors))
        found = once(_drift, key, lambda: _measure(g, anchors))
    return _result(True, note, g.snap.sha, **found, **_contract_gaps(project))


def _contract_gaps(project: str) -> dict:
    """The contracts' gaps (links.py): operations their provider doesn't answer, calls no contract covers. Shown
    with drift to review; a graph that can't work them out shows none."""
    from codebrain import links

    try:
        found = links.links(project)
    except Exception:  # noqa: BLE001 - drift without them
        log.exception("Working out the calls between %s's repositories failed", project)
        return {"unserved_operations": [], "undeclared_calls": []}
    return {"unserved_operations": found.get("unserved_operations") or [],
            "undeclared_calls": found.get("undeclared_calls") or []}


_EMPTY = {"unowned_packages": [], "unowned_tables": [], "broken_entry_points": [], "uncovered_entry_points": [],
          "foreign_writes": [], "unserved_operations": [], "undeclared_calls": []}


def _measure(g, anchors: list[tuple[str, str, str, str]]) -> dict:
    owned_tables = {v.upper(): d for k, d, _, v in anchors if k == "table"}
    split_owned = {v.split("#", 1)[0] for k, _, _, v in anchors if k == "method"}  # classes owned method by method

    types = [n for n in g.nodes(Node.kind.in_(TYPES))
             if not (n.attrs or {}).get("generated") or not n.name.endswith(("Example", "Criteria"))]
    g.prefetch(types)
    owner = {t.fqn: g.domain_of(t) for t in types}  # the graph's own rule: module, class, package
    by_package: dict[str, list[str]] = defaultdict(list)
    for t in types:
        if owner[t.fqn] is None and t.fqn not in split_owned:
            by_package[(t.attrs or {}).get("package") or ""].append(t.fqn)
    unowned_packages = [{"key": f"package:{p}", "package": p, "classes": len(cs)}
                        for p, cs in sorted(by_package.items()) if p]

    # who writes each table: the domain of each method running SQL that writes it (a split class's by method)
    methods = {m.id: m for m in g.nodes(Node.kind == "method")}
    g.prefetch(list(methods.values()))
    runs = g.edges(list(methods), ("executes",))
    sql_domains: dict[int, set[str | None]] = defaultdict(set)
    for e in runs:
        sql_domains[e.dst].add(g.domain_of(methods[e.src]))
    writes = g.edges(list(sql_domains), ("writes",))
    tables = g.by_id({e.dst for e in writes})
    writers: dict[str, set[str | None]] = defaultdict(set)
    for e in writes:
        table = tables.get(e.dst)
        if table is not None:
            writers[table.fqn] |= sql_domains[e.src]
    unowned_tables = [{"key": f"table:{t}", "table": t, "written_by": sorted(d for d in ds if d)}
                      for t, ds in sorted(writers.items()) if t.upper() not in owned_tables]
    foreign = [{"key": f"foreign:{t}:{d}", "table": t, "owner": owned_tables[t.upper()], "written_by": d}
               for t, ds in sorted(writers.items()) if t.upper() in owned_tables
               for d in sorted(x for x in ds if x and x != owned_tables[t.upper()])]

    # feature entry points: the code each names, and the entry points that code covers
    entries = g.nodes(Node.kind.in_(ENTRY_KINDS))
    routes = g.edges([n.id for n in entries], ("routes_to",))
    handler = g.by_id({e.dst for e in routes})
    entry_handler = {e.src: handler[e.dst] for e in routes if e.dst in handler}
    by_method: dict[int, list[int]] = defaultdict(list)
    by_class: dict[str, list[int]] = defaultdict(list)
    for eid, h in entry_handler.items():
        by_method[h.id].append(eid)
        by_class[(h.attrs or {}).get("class", "")].append(eid)
    covered: set[int] = set()
    broken = []
    matched = g.match_many(v for k, _, _, v in anchors if k == "entry_point")
    for kind, domain, feature, value in anchors:
        if kind != "entry_point":
            continue
        found = matched[value]
        if not found:
            broken.append({"key": f"entry:{domain}/{feature}:{value}", "domain": domain, "feature": feature,
                           "value": value})
        for n in found:
            if n.kind in ENTRY_KINDS:
                covered.add(n.id)
            elif n.kind == "method":
                covered.update(by_method.get(n.id, []))
            elif n.kind in TYPES:
                covered.update(by_class.get(n.fqn, []))
    entry_nodes = {n.id: n for n in entries}
    g.prefetch(list(entry_nodes.values()) + list(handler.values()))
    uncovered = []
    for eid, h in sorted(entry_handler.items(), key=lambda kv: entry_nodes[kv[0]].fqn):
        if eid in covered:
            continue
        cls = (h.attrs or {}).get("class", "")
        domain = g.domain_of(h)
        if domain is None:
            continue  # unowned code: listed with its package above
        n = entry_nodes[eid]
        uncovered.append({"key": f"uncovered:{domain}:{n.fqn}", "domain": domain, "name": n.fqn,
                          "handler": (n.attrs or {}).get("handler") or h.name, "handler_class": cls,
                          "citations": g.citation(n)})
    return {"unowned_packages": unowned_packages, "unowned_tables": unowned_tables, "broken_entry_points": broken,
            "uncovered_entry_points": uncovered, "foreign_writes": foreign}


def code_map_report(project: str, sha: str | None = None) -> dict:
    """The code map in numbers only (no class, package, table or URL name): safe to send out of the bank, to judge
    how well the monolith clusters and tune the settings."""
    m = code_map(project, sha)
    if not m["available"]:
        return {"available": False, "message": m["message"]}
    sizes = sorted((c["classes"] for c in m["clusters"]), reverse=True)
    cohesion = sorted(c["cohesion"] for c in m["clusters"] if c["cohesion"] is not None)

    def quartiles(values: list) -> list | None:
        if not values:
            return None
        return [values[0], values[len(values) // 4], values[len(values) // 2], values[(3 * len(values)) // 4],
                values[-1]]
    return {"available": True, "commit": m["graph_sha"], "resolution": RESOLUTION, **m["stats"],
            "cluster_sizes": sizes[:15], "cluster_size_quartiles": quartiles(sorted(sizes)),
            "cohesion_quartiles": quartiles(cohesion),
            "clusters_without_entry_points": sum(1 for c in m["clusters"] if not c["entry_points"]),
            "clusters_writing_no_table": sum(1 for c in m["clusters"] if not c["writes_total"]),
            "contested_tables": len(m["contested_tables"]),
            "split_class_spread": [len(x["clusters"]) for x in m["god_classes"]][:15]}


def report_text(r: dict) -> str:
    if not r.get("available"):
        return f"No code map: {r.get('message')}"
    share = r["largest_share"]
    lines = [
        f"Code map at {r['commit'][:10]} (resolution {r['resolution']}), numbers only",
        f"  classes {r['classes']}, clusters {r['clusters']}, leftovers {r['leftovers']}",
        f"  largest cluster: {round(share * 100) if share is not None else '-'}% of the classes "
        "(well above 25% means the code is tangled: lower god/hub thresholds or raise the resolution)",
        f"  modularity {r['modularity']} (0.3 and below: weak structure; 0.6 and above: clear structure)",
        f"  cluster sizes (largest first): {r['cluster_sizes']}",
        f"  cohesion quartiles (min, 25%, median, 75%, max): {r['cohesion_quartiles']}",
        f"  set apart: shared {r['shared']}, hubs {r['hubs']}; god classes {r['god_classes']}, "
        f"of which split across clusters {r['split_classes']}; core tables {r['core_tables']}",
        f"  entry points {r['entry_points']}, in clusters {r['entry_points_in_clusters']}; clusters without entry "
        f"points {r['clusters_without_entry_points']}, writing no table {r['clusters_writing_no_table']}",
        f"  tables several clusters write: {r['contested_tables']}",
    ]
    return "\n".join(lines)


# --- what each domain owns, by the clusters it was found from --------------------------------------------------------

def cluster_members(project: str, clusters: list[str], sha: str | None = None) -> dict:
    """The code of the code map's `clusters` at commit `sha`: whole classes, and the methods of classes clustered
    method by method (god classes), as "Class#method". Names, not ids: they stay meaningful after later commits."""
    with session() as s:
        graphs, note = _graphs(s, project, "monolith", sha)
        if not graphs:
            return _result(False, "The monolith isn't indexed yet", members={})
        g = graphs[0]
        if sha and g.snap.sha != sha:
            return _result(False, f"{sha[:10]} isn't indexed any more: its cluster ids can't be read", members={})
        key = (project, g.repo.repo_id, g.snap.sha, str(g.snap.finished_at))
        members = once(_maps, key, lambda: _code_map(g)).get("_members") or {}
        out = {}
        for c in clusters:
            units = (members.get(c) or {}).get("units") or []
            out[c] = {"classes": sorted(u for u in units if "#" not in u),
                      "methods": sorted(u for u in units if "#" in u)}
        missing = [c for c in clusters if c not in members]
        return _result(True, f"No cluster {', '.join(missing)} at {g.snap.sha[:10]}" if missing else note,
                       g.snap.sha, members=out)


def owners(project: str, refs: list[str], sha: str | None = None) -> dict:
    """The domain that owns the code at each reference ("path" or "path:line": the method around that line, else
    the file's class), by the graph's rule (module, method, class, package). None where no domain owns it or the
    reference matches no code."""
    with session() as s:
        graphs, note = _graphs(s, project, "monolith", sha)
        if not graphs:
            return _result(False, "The monolith isn't indexed yet", owners={})
        g = graphs[0]
        from codebrain.db import Manifest

        out: dict[str, dict] = {}
        asked = [(ref, *ref.strip().partition(":")[::2]) for ref in refs[:500]]
        paths = {path.lstrip("/") for _, path, _ in asked}
        blob_of: dict[str, str] = {}
        for chunk in _chunks(paths):  # a few queries for all of them, not two per reference
            blob_of.update(dict(s.execute(select(Manifest.path, Manifest.blob_sha).where(
                Manifest.snapshot_id == g.snap.id, Manifest.path.in_(chunk))).all()))
        code_of: dict[str, list] = defaultdict(list)
        for chunk in _chunks(set(blob_of.values())):
            for n in s.execute(select(Node).where(Node.blob_sha.in_(chunk), Node.kind.in_(("method", *TYPES)))).scalars():
                code_of[n.blob_sha].append(n)
        g.prefetch([n for ns in code_of.values() for n in ns])
        for ref, path, line in asked:
            blob = blob_of.get(path.lstrip("/"))
            if blob is None:
                out[ref] = {"domain": None, "code": None, "found": False}
                continue
            nodes = code_of.get(blob, [])
            at = int(line) if line.strip().isdigit() else None
            around = [n for n in nodes if at is not None and n.kind == "method" and n.start_line and n.end_line
                      and n.start_line <= at <= n.end_line]
            node = min(around, key=lambda n: n.end_line - n.start_line) if around else next(
                (n for n in nodes if n.kind in TYPES), None)
            out[ref] = {"domain": g.domain_of(node) if node is not None else None,
                        "code": node.name if node is not None else None, "found": node is not None}
        return _result(True, note, g.snap.sha, owners=out)
