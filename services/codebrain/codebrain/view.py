"""Answering the Studio's Code Graph view (contracts/codebrain/v1, v1.1 endpoints): find any node, walk the graph one
or more hops either way, a feature's flow, the shortest path between two nodes, what changed between two commits, the
domains and what crosses between them, the source a node cites, and the code a document's names point to.

A node is named by a `ref`, "<repo_id>:<node id>", valid at the commit the answer gives (graph_sha): a file that
didn't change keeps its nodes from commit to commit, so a ref usually outlives a sync."""

from collections import defaultdict
from pathlib import Path

from sqlalchemy import func, or_, select

from codebrain import gitsrc
from codebrain.db import Anchor, DomainState, Edge, Manifest, Node, Repo, Snapshot, session
from codebrain.query import TYPES, _anchors, _entry, _Graph, _graphs, _result, _slice, once

ALL_KINDS = ("calls", "routes_to", "executes", "reads", "writes", "renders", "links_to", "includes", "injects",
             "instantiates", "extends", "implements", "depends_on")
LIMIT = 300  # nodes in one answer: a view stays readable, and expands from there
SOURCE_LINES = 120


def _all_graphs(s, project: str, sha: str | None = None, repo: str | None = None) -> list[_Graph]:
    graphs = []
    for role in ("monolith", "service"):
        found, _ = _graphs(s, project, role, sha if role == "monolith" else None)
        graphs += [g for g in found if repo in (None, "", g.repo.repo_id)]
    return graphs


def _node(g: _Graph, n: Node) -> dict:
    module = g.module_of(n)
    return {"ref": f"{g.repo.repo_id}:{n.id}", "kind": n.kind, "name": n.name if n.kind != "endpoint" else n.fqn,
            "fqn": n.fqn, "repo": g.repo.repo_id, "lifecycle": g.lifecycle(n),
            "domain": module[0] if module else g.repo.domain if g.repo.role == "service" else None,
            "confidence": "high", "citations": g.citation(n)}


def _edge(e: Edge, g: _Graph) -> dict:
    return {"src": f"{g.repo.repo_id}:{e.src}", "dst": f"{g.repo.repo_id}:{e.dst}", "kind": e.kind,
            "confidence": e.confidence}


def _across(s, project: str, refs: set[str], direction: str = "both") -> tuple[list[dict], list[dict]]:
    """The calls between repositories (links.py) leaving these nodes (out), reaching them (in), or both: the
    other end's node and the link, as the view shows nodes and edges. Never fails the view it is added to."""
    from codebrain import links

    try:
        found = links.touching(project, refs)
    except Exception:  # noqa: BLE001 - the view without the calls between repositories
        return [], []
    found = [link for link in found if (direction in ("out", "both") and link["src"] in refs)
             or (direction in ("in", "both") and link["dst"] in refs)]
    others = {end for link in found for end in (link["src"], link["dst"]) if end not in refs}
    graphs = {g.repo.repo_id: g for g in _all_graphs(s, project)}
    nodes = []
    by_repo: dict[str, list[int]] = defaultdict(list)
    for other in others:
        parsed = _parse(other)
        if parsed and parsed[0] in graphs:
            by_repo[parsed[0]].append(parsed[1])
    for repo, ids in by_repo.items():
        g = graphs[repo]
        found_nodes = g.by_id(ids)
        g.prefetch(found_nodes.values())
        nodes += [_node(g, n) for n in found_nodes.values()]
    edges = [{"src": link["src"], "dst": link["dst"], "kind": "calls_http", "confidence": link["confidence"],
              **({"contract": link["contract"]} if link.get("contract") else {})} for link in found]
    return nodes, edges


def _parse(ref: str) -> tuple[str, int] | None:
    repo, _, nid = (ref or "").rpartition(":")
    return (repo, int(nid)) if repo and nid.isdigit() else None


def _graph_of(s, project: str, ref: str, sha: str | None = None) -> tuple[_Graph | None, Node | None]:
    parsed = _parse(ref)
    if parsed is None:
        return None, None
    g = next((g for g in _all_graphs(s, project, sha, parsed[0])), None)
    return (g, s.get(Node, parsed[1])) if g is not None else (None, None)


def search(project: str, q: str, kinds: list[str] | None = None, repo: str | None = None,
           limit: int = 50) -> dict:
    """Nodes whose name or full name contains `q` (case aside): classes, methods, endpoints, SQL, tables, pages."""
    q = (q or "").strip()
    if len(q) < 2:
        return _result(False, "Type at least two characters", nodes=[])
    with session() as s:
        graphs = _all_graphs(s, project, repo=repo)
        if not graphs:
            return _result(False, "Nothing is indexed for this project yet", nodes=[])
        like = f"%{q.lower()}%"
        out, seen_tables = [], set()
        for g in graphs:
            where = [or_(func.lower(Node.name).like(like), func.lower(Node.fqn).like(like))]
            if kinds:
                where.append(Node.kind.in_(kinds))
            rows = list(s.execute(select(Node).where(Node.blob_sha.in_(g.blobs), *where)
                                  .order_by(func.length(Node.name)).limit(limit)).scalars())
            if not kinds or "table" in kinds:  # tables belong to no file: the ones this commit's SQL uses
                used = select(Edge.dst).where(Edge.snapshot_id == g.snap.id, Edge.kind.in_(("reads", "writes")))
                rows += [t for t in s.execute(select(Node).where(Node.kind == "table", Node.id.in_(used),
                                                                  func.lower(Node.fqn).like(like)).limit(limit))
                         .scalars() if t.id not in seen_tables]
                seen_tables |= {t.id for t in rows if t.kind == "table"}
            g.prefetch(rows)
            out += [_node(g, n) for n in rows]
        exact = q.lower()
        out.sort(key=lambda n: (n["name"].lower() != exact, not n["name"].lower().startswith(exact), len(n["name"])))
        return _result(True, "", graphs[0].snap.sha, nodes=out[:limit])


def neighbors(project: str, ref: str, direction: str = "both", kinds: list[str] | None = None, hops: int = 1,
              sha: str | None = None) -> dict:
    """The node and what it reaches (out), what reaches it (in), or both, `hops` steps away along edges of `kinds`."""
    kinds = tuple(kinds or ALL_KINDS)
    with session() as s:
        g, start = _graph_of(s, project, ref, sha)
        if start is None:
            return _result(False, f"No node {ref} in the graph", nodes=[], edges=[])
        nodes = {start.id: start}
        edges: dict[int, Edge] = {}
        frontier = [start.id]
        for _ in range(max(1, min(hops, 6))):
            found: set[int] = set()
            if direction in ("out", "both"):
                for e in g.edges(frontier, kinds):
                    edges[e.id] = e
                    found.add(e.dst)
            if direction in ("in", "both"):
                for e in g.edges(frontier, kinds, reverse=True):
                    edges[e.id] = e
                    found.add(e.src)
            new = found - set(nodes)
            if not new:
                break
            room = LIMIT - len(nodes)
            nodes.update(g.by_id(sorted(new)[:max(room, 0)]))
            frontier = [n for n in new if n in nodes]
            if len(nodes) >= LIMIT:
                break
        g.prefetch(nodes.values())
        kept = [e for e in edges.values() if e.src in nodes and e.dst in nodes]
        cut = len(nodes) >= LIMIT
        if "calls" in kinds:  # and the calls over HTTP to (or from) another repository
            more_nodes, more_edges = _across(s, project, {f"{g.repo.repo_id}:{n}" for n in nodes}, direction)
        else:
            more_nodes, more_edges = [], []
        return _result(True, f"Cut at {LIMIT} nodes: expand from a node to see more" if cut else "", g.snap.sha,
                       nodes=[_node(g, n) for n in nodes.values()] + more_nodes,
                       edges=[_edge(e, g) for e in kept] + more_edges)


def subgraph(project: str, domain: str, key: str, sha: str | None = None) -> dict:
    """A feature's flow: its entry points down to the SQL and tables, as nodes and edges (the feature context's
    graph)."""
    with session() as s:
        graphs, note = _graphs(s, project, "monolith", sha)
        values = _anchors(s, project, domain, key)
        if not graphs or not values:
            return _result(False, "The monolith isn't indexed yet" if not graphs else
                           f"No entry points are registered for {domain}/{key}", nodes=[], edges=[])
        out_nodes, out_edges, missing = [], [], []
        for g in graphs:
            starts = []
            for v, found in g.match_many(values).items():
                starts += found
                if not found:
                    missing.append(v)
            if not starts:
                continue
            nodes, depth, _, edges = _slice(g, _entry(g, starts))
            g.prefetch(nodes.values())
            out_nodes += [{**_node(g, n), "depth": depth[nid], "entry": nid in {x.id for x in starts}}
                          for nid, n in nodes.items()]
            out_edges += [_edge(e, g) for e in edges if e.src in nodes and e.dst in nodes]
            more_nodes, more_edges = _across(s, project, {f"{g.repo.repo_id}:{n}" for n in nodes}, "out")
            out_nodes += [{**n, "depth": None, "entry": False} for n in more_nodes]
            out_edges += more_edges
        message = "; ".join(filter(None, [note, ("Entry points not found: " + ", ".join(sorted(set(missing))))
                                          if missing else ""]))
        return _result(bool(out_nodes), message, graphs[0].snap.sha, nodes=out_nodes, edges=out_edges)


def path(project: str, src: str, dst: str, max_hops: int = 8, kinds: list[str] | None = None,
         undirected: bool = False) -> dict:
    """The shortest path from one node to another along edges of `kinds` (as the code runs: calls, routes, SQL,
    tables), or in either direction with `undirected` (how two pieces of code are connected at all)."""
    kinds = tuple(kinds or ALL_KINDS)
    with session() as s:
        g, a = _graph_of(s, project, src)
        g2, b = _graph_of(s, project, dst)
        if a is None or b is None:
            return _result(False, "Both nodes must be in the graph", nodes=[], edges=[])
        if g.repo.repo_id != g2.repo.repo_id:
            return _across_path(s, project, g, a, g2, b, max_hops, kinds, undirected)
        found_path = _shortest(g, a, b, max_hops, kinds, undirected)
        if found_path is None:
            return _result(False, f"No path within {max_hops} steps", g.snap.sha, nodes=[], edges=[])
        chain, edges = found_path
        nodes = g.by_id(chain)
        return _result(True, "", g.snap.sha, nodes=[_node(g, nodes[i]) for i in chain],
                       edges=[_edge(e, g) for e in edges])


def _across_path(s, project, g, a, g2, b, max_hops, kinds, undirected) -> dict:
    """A path from a node in one repository to one in another: within the first to a call over HTTP, the call, and
    within the second from the endpoint it reaches (links.py). The shortest such."""
    from codebrain import links

    best = None
    for link in links.links(project).get("links") or []:
        src, dst = _parse(link["src"]), _parse(link["dst"])
        if not src or not dst or src[0] != g.repo.repo_id or dst[0] != g2.repo.repo_id:
            continue
        first = _shortest(g, a, s.get(Node, src[1]), max_hops, kinds, undirected)
        second = _shortest(g2, s.get(Node, dst[1]), b, max_hops, kinds, undirected) if first else None
        if first and second and (best is None or len(first[0]) + len(second[0]) < best[0]):
            best = (len(first[0]) + len(second[0]), first, second, link)
    if best is None:
        return _result(False, "No path: the nodes are in different repositories, and no call over HTTP from the "
                              "first's code to the second's is on the way", nodes=[], edges=[])
    _, (chain1, edges1), (chain2, edges2), link = best
    n1, n2 = g.by_id(chain1), g2.by_id(chain2)
    return _result(True, "", g2.snap.sha,
                   nodes=[_node(g, n1[i]) for i in chain1] + [_node(g2, n2[i]) for i in chain2],
                   edges=[_edge(e, g) for e in edges1] + [{"src": link["src"], "dst": link["dst"], "kind": "calls_http",
                                                          "confidence": link["confidence"],
                                                          **({"contract": link["contract"]} if link.get("contract")
                                                             else {})}]
                   + [_edge(e, g2) for e in edges2])


def _shortest(g, a, b, max_hops, kinds, undirected) -> tuple[list[int], list] | None:
    """The shortest path from a to b within one repository: (node ids in order, edges in order), or None."""
    if a is None or b is None:
        return None
    back: dict[int, tuple[int, Edge] | None] = {a.id: None}
    frontier, found = [a.id], a.id == b.id
    for _ in range(max(1, min(max_hops, 12))):
        if found or not frontier:
            break
        step: list[int] = []
        moves = [(e, e.dst) for e in g.edges(frontier, kinds)]
        if undirected:
            moves += [(e, e.src) for e in g.edges(frontier, kinds, reverse=True)]
        for e, nxt in moves:
            if nxt not in back:
                back[nxt] = ((e.src if nxt == e.dst else e.dst), e)
                step.append(nxt)
                if nxt == b.id:
                    found = True
                    break
        frontier = step
    if not found:
        return None
    chain, edges, at = [b.id], [], b.id
    while back[at] is not None:
        prev, e = back[at]
        edges.append(e)
        chain.append(prev)
        at = prev
    return list(reversed(chain)), list(reversed(edges))

def diff(project: str, repo: str, sha_a: str, sha_b: str) -> dict:
    """What changed between two indexed commits of a repository: files added, removed and changed, with the types
    each declares (what carving out a module moved, what a merge brought)."""
    with session() as s:
        r = s.execute(select(Repo).where(Repo.project == project, Repo.repo_id == repo)).scalar()
        if r is None:
            return _result(False, f"Unknown repository {repo}", added=[], removed=[], changed=[])
        snaps = {}
        for sha in (sha_a, sha_b):
            snaps[sha] = s.execute(select(Snapshot).where(Snapshot.repo_pk == r.id, Snapshot.sha.like(f"{sha}%"),
                                                          Snapshot.status == "ready")).scalar()
            if snaps[sha] is None:
                return _result(False, f"{repo} isn't indexed at {sha[:10]}: sync it first", added=[], removed=[],
                               changed=[])
        a, b = snaps[sha_a], snaps[sha_b]

        def files(snap):
            return {p: b for p, b in s.execute(select(Manifest.path, Manifest.blob_sha).where(Manifest.snapshot_id == snap.id))}

        fa, fb = files(a), files(b)
        g = _Graph(s, r, b)

        def entry(path_, blob, graph):
            types = [n for n in s.execute(select(Node).where(Node.blob_sha == blob, Node.kind.in_(TYPES))).scalars()]
            return {"path": path_, "types": [n.fqn for n in types],
                    "lifecycle": graph.lifecycle(types[0]) if types else None}

        ga = _Graph(s, r, a)
        added = [entry(p, fb[p], g) for p in sorted(set(fb) - set(fa))]
        removed = [entry(p, fa[p], ga) for p in sorted(set(fa) - set(fb))]
        changed = [entry(p, fb[p], g) for p in sorted(set(fa) & set(fb)) if fa[p] != fb[p]]
        return _result(True, "", b.sha, repo=repo, sha_a=a.sha, sha_b=b.sha, added=added, removed=removed,
                       changed=changed)


_maps: dict[tuple, dict] = {}  # (project, each repository's commit, the domains' anchors and states) -> its map


def domain_map(project: str) -> dict:
    """The domains with how much of their code is still legacy, carved into their module, or in their service, and
    what crosses between them: calls from one domain's code into another's, and tables several use. Worked out once
    per commit and set of anchors (the whole graph is read): the same answer until a sync or a registration."""
    with session() as s:
        anchors = list(s.execute(select(Anchor).where(Anchor.project == project, Anchor.feature.is_(None),
                                                      Anchor.kind.in_(("package", "class", "method",
                                                                       "module_package")))).scalars())
        if not anchors:
            return _result(False, "No domains are registered: connect the project's domains first", domains=[],
                           links=[], tables=[])
        graphs = _all_graphs(s, project)
        owners = sorted((a.kind, a.domain or "", a.value) for a in s.execute(select(Anchor).where(
            Anchor.project == project, Anchor.feature.is_(None))).scalars())
        states = sorted((d.domain, d.module or "") for d in s.execute(
            select(DomainState).where(DomainState.project == project)).scalars())
        key = (project, tuple((g.repo.repo_id, g.snap.sha, str(g.snap.finished_at)) for g in graphs),
               tuple(owners), tuple(states))
        return once(_maps, key, lambda: _domain_map(anchors, graphs, project))


def _domain_map(anchors, graphs, project: str | None = None) -> dict:
    """domain_map's answer, worked out from the graph (inside the request's session)."""
    prefixes = sorted(((a.value, a.domain, a.kind) for a in anchors), key=lambda p: -len(p[0]))
    counts: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    links: dict[tuple[str, str], int] = defaultdict(int)
    table_users: dict[str, set[str]] = defaultdict(set)
    sha = None
    for g in graphs:
        sha = sha or g.snap.sha
        if g.repo.role == "service":
            if g.repo.domain:
                counts[g.repo.domain]["service"] += len(g.nodes(Node.kind == "endpoint"))
            continue
        domain_of: dict[int, str] = {}
        code_nodes = g.nodes(Node.kind.in_(("class", "interface", "enum", "method", "endpoint")))
        g.prefetch(code_nodes)
        for n in code_nodes:
            domain = g.domain_of(n)  # module, then the owned method, class, longest package
            if domain is None:
                continue
            domain_of[n.id] = domain
            if n.kind in TYPES:
                counts[domain][g.lifecycle(n)] += 1
        ids = list(domain_of)
        for e in g.edges(ids, ("calls", "injects", "instantiates")):
            a, b = domain_of.get(e.src), domain_of.get(e.dst)
            if a and b and a != b:
                links[(a, b)] += 1
        runs = defaultdict(set)  # sql node -> domains whose code runs it
        for e in g.edges(ids, ("executes",)):
            runs[e.dst].add(domain_of[e.src])
        touches = g.edges(list(runs), ("reads", "writes"))
        tables = g.by_id({e.dst for e in touches})  # in a few queries, not one per edge
        for e in touches:
            table = tables.get(e.dst)
            if table is not None:
                table_users[table.fqn] |= runs[e.src]
    http: dict[tuple[str, str], int] = {}
    if project:  # and the calls over HTTP between the domains' services and the monolith (links.py)
        from codebrain import links as between

        try:
            http = between.by_domain(project)
        except Exception:  # noqa: BLE001 - the map without them
            http = {}
    pairs = set(links) | set(http)
    domains = sorted({d for _, d, _ in prefixes} | set(counts))
    return _result(True, "", sha,
                   domains=[{"key": d, "classes": dict(counts.get(d, {}))} for d in domains],
                   links=[{"from": a, "to": b, "calls": links.get((a, b), 0), "http_calls": http.get((a, b), 0)}
                          for (a, b) in sorted(pairs, key=lambda k: -(links.get(k, 0) + http.get(k, 0)))],
                   tables=[{"table": t, "domains": sorted(ds)} for t, ds in sorted(table_users.items())
                           if len(ds) > 1])


def source(project: str, ref: str) -> dict:
    """The lines a node cites, read from the repository at the indexed commit."""
    with session() as s:
        g, n = _graph_of(s, project, ref)
        if n is None or not n.blob_sha:
            return _result(False, "No source for this node (a table, or not in the graph)", lines=[])
        path_ = g.path(n.blob_sha)
        try:
            data = gitsrc.read_blobs(Path(g.repo.path), [n.blob_sha]).get(n.blob_sha, b"")
        except Exception as e:  # noqa: BLE001 - the repository copy moved or is gone
            return _result(False, f"Couldn't read the source: {e}", lines=[])
        text = data.decode("utf-8", "replace").splitlines()
        start = max(1, (n.start_line or 1))
        end = min(len(text), (n.end_line or start), start + SOURCE_LINES - 1)
        return _result(True, "", g.snap.sha, repo=g.repo.repo_id, path=path_, start_line=start,
                       lines=text[start - 1:end], truncated=(n.end_line or start) > end)


def resolve(project: str, names: list[str], sha: str | None = None) -> dict:
    """The code each name points to (as documents write them: LoanService.create, /loan/create.do,
    LoanMapper.xml#insertLoan, LoanApiTest.rejectsLargeAmounts, a class), across the monolith and the services."""
    with session() as s:
        graphs = _all_graphs(s, project, sha)
        if not graphs:
            return _result(False, "Nothing is indexed for this project yet", found={})
        found: dict[str, list[dict]] = {}
        wanted = list(dict.fromkeys(n.strip().strip("`") for n in names if n and n.strip()))
        found = {name: [] for name in wanted}
        for g in graphs:
            try:
                matched = g.match_many(wanted)  # the graph read once for all the names
            except Exception:  # noqa: BLE001 - a name the matcher can't read: one by one, skipping those
                matched = {}
                for name in wanted:
                    try:
                        matched[name] = g.match(name)
                    except Exception:  # noqa: BLE001 - not found
                        matched[name] = []
            hits = {name: ns[:5] for name, ns in matched.items()}
            g.prefetch([n for ns in hits.values() for n in ns])
            for name in wanted:
                found[name] += [_node(g, n) for n in hits.get(name, [])]
        return _result(True, "", graphs[0].snap.sha, found=found)
