"""How well the graph covers a repository, in numbers only: what share of calls, URLs, pages, views and SQL it
resolved, and which kinds of files it doesn't read yet are present. Made to be run where the code can't leave
(inside the bank) and its output sent back: by default it names no class, method, table, page or path. With
`names=True` it adds the most-missed names, for the people who can look at the code."""

from collections import Counter, defaultdict
from pathlib import Path

from sqlalchemy import select

from codebrain import gitsrc, indexer
from codebrain.db import Edge, Manifest, Node, Ref, Repo, Snapshot, session

IGNORED_CALLS = {"getClass", "hashCode", "equals", "toString"}

# Kinds of files or code the graph doesn't read yet: (what, files to look in, extended regex)
UNREAD = [
    ("Tiles definitions", ("*.xml",), r"<tiles-definitions|<definition +name="),
    ("Spring Web Flow", ("*.xml",), r"<flow( |>)"),
    ("web.xml servlet mappings", ("*web.xml",), r"<servlet-mapping"),
    ("MultiActionController / method-name resolvers", ("*.java", "*.xml"), r"MultiActionController|MethodNameResolver"),
    ("SQL assembled in StringBuilder / StringBuffer", ("*.java",), r"append\( *\"[[:space:]]*(SELECT|INSERT|UPDATE|DELETE|select|insert|update|delete)[[:space:]]"),
    ("Lombok accessors", ("*.java",), r"@(Data|Getter|Setter|Value)\b"),
    ("URLs in JavaScript files", ("*.js",), r"\.do['\"?]"),
    ("Spring annotations config (@Configuration)", ("*.java",), r"@Configuration\b"),
    ("JPA / Hibernate mappings", ("*.java", "*.hbm.xml"), r"@Entity\b|<hibernate-mapping"),
    ("Stored procedures called", ("*.java", "*.xml"), r"\{ *call |\{ *\? *= *call |StoredProcedure|SimpleJdbcCall"),
]


def _pct(part: int, whole: int) -> str:
    return f"{part / whole:.1%}" if whole else "n/a"


def build(project: str, repo_id: str, ref: str, names: bool = False, index: bool = True) -> dict:
    """`index` False: `ref` is a commit already indexed, read as it is (nothing fetched, the repository's sync state
    untouched)."""
    stats = indexer.index(project, repo_id, ref) if index else {"sha": ref}
    with session() as s:
        repo = s.execute(select(Repo).where(Repo.project == project, Repo.repo_id == repo_id)).scalar()
        snap = s.execute(select(Snapshot).where(Snapshot.repo_pk == repo.id, Snapshot.sha == stats["sha"])).scalar()
        blobs = select(Manifest.blob_sha).where(Manifest.snapshot_id == snap.id)
        nodes = {n.id: n for n in s.execute(select(Node).where(Node.blob_sha.in_(blobs)))
                 .scalars()}
        tables = {n.id: n for n in s.execute(select(Node).where(Node.blob_sha == "")).scalars()}
        refs = list(s.execute(select(Ref).where(Ref.blob_sha.in_(blobs))).scalars())
        edges = list(s.execute(select(Edge).where(Edge.snapshot_id == snap.id)).scalars())
        paths = [p for p, in s.execute(select(Manifest.path).where(Manifest.snapshot_id == snap.id))]
        from codebrain.db import Blob
        errors = s.execute(select(Blob.blob_sha).where(Blob.blob_sha.in_(blobs), Blob.error.is_not(None))).all()
    every = gitsrc.files(Path(repo.path), stats["sha"])
    nodes_all = {**nodes, **tables}
    kinds = Counter(n.kind for n in nodes.values())
    out_of = defaultdict(set)
    reached = defaultdict(set)  # node -> names of methods / statements it reaches
    for e in edges:
        out_of[(e.src, e.kind)].add(e.dst)
        d = nodes_all.get(e.dst)
        if d is None:
            continue
        if e.kind == "calls" and d.kind == "method":
            reached[e.src].add(d.attrs["method"])
        elif e.kind == "executes":
            reached[e.src].add((d.attrs or {}).get("id", ""))
        elif e.kind == "instantiates":
            reached[e.src].add("<init>")

    # calls into the application's own code
    classes = {n.fqn.rsplit(".", 1)[-1] for n in nodes.values() if n.kind in ("class", "interface", "enum")}
    own_methods = {n.attrs["method"] for n in nodes.values() if n.kind == "method"}

    def own(r: Ref) -> bool:
        a = r.attrs or {}
        if a.get("recv") == "type":
            return a.get("recv_type", "").rsplit(".", 1)[-1] in classes
        return r.target in own_methods and r.target not in IGNORED_CALLS

    calls = [r for r in refs if r.kind == "call" and own(r)]
    missed = [r for r in calls if r.target not in reached[r.src_node]]
    sql_calls = [r for r in refs if r.kind == "sql_call"]
    sql_missed = [r for r in sql_calls if r.target.rsplit(".", 1)[-1] not in reached[r.src_node]]

    endpoints = [n for n in nodes.values() if n.kind == "endpoint"]
    sources = Counter("Struts" if (n.attrs or {}).get("struts_path") else "Spring XML" if (n.attrs or {}).get("bean")
                      else "Spring annotations" for n in endpoints)
    routed = {e.src for e in edges if e.kind == "routes_to"}
    views = [n for n in nodes.values() if n.kind == "view"]
    view_ids = {n.id for n in views}
    rendered = {e.dst for e in edges if e.kind == "renders"}
    included = {e.dst for e in edges if e.kind == "includes"}
    linking = {e.src for e in edges if e.kind == "links_to"} & view_ids
    links = [r for r in refs if r.kind == "links_to"]
    links_missed = [r for r in links if not out_of[(r.src_node, "links_to")]]
    renders = [r for r in refs if r.kind == "renders"]
    renders_missed = [r for r in renders if not out_of[(r.src_node, "renders")]]
    sql = [n for n in nodes.values() if n.kind == "sql"]
    with_tables = {e.src for e in edges if e.kind in ("reads", "writes")}
    executed = {e.dst for e in edges if e.kind == "executes"}
    wires = [r for r in refs if r.kind == "wires"]
    bean_class = {name: (n.attrs or {}).get("class") for n in nodes.values() if n.kind == "bean"
                  for name in (n.attrs or {}).get("names") or [n.fqn]}
    known = {n.fqn for n in nodes.values() if n.kind in ("class", "interface", "enum")}
    code_edges = [e for e in edges if e.kind in ("calls", "executes", "routes_to", "renders", "links_to")]

    report = {
        "repository": {"files": len(every), "indexed": len(paths), "parse_errors": len(errors),
                       "file_types": dict(Counter(p.rsplit(".", 1)[-1].lower() if "." in p.rsplit("/", 1)[-1]
                                                  else "(none)" for p, _ in every).most_common(12)),
                       "index_seconds": round((snap.finished_at - snap.started_at).total_seconds(), 1)},
        "code": {"classes": kinds["class"] + kinds["interface"] + kinds["enum"], "methods": kinds["method"],
                 "edges": len(edges), "low_confidence_edges": _pct(sum(e.confidence == "low" for e in code_edges),
                                                                   len(code_edges))},
        "calls": {"into_own_code": len(calls), "resolved": _pct(len(calls) - len(missed), len(calls)),
                  "missed_by_receiver": dict(Counter(_receiver(r) for r in missed).most_common())},
        "ibatis_calls": {"by_statement_id": len(sql_calls), "resolved": _pct(len(sql_calls) - len(sql_missed),
                                                                            len(sql_calls))},
        "endpoints": {"total": len(endpoints), "by_source": dict(sources),
                      "routed_to_a_handler": _pct(len([n for n in endpoints if n.id in routed]), len(endpoints))},
        "pages": {"total": len(views), "linking_to_an_endpoint": len(linking),
                  "rendered_by_a_controller": len(rendered & view_ids), "only_included": len((included - rendered)
                                                                                           & view_ids),
                  "neither_rendered_nor_included": len(view_ids - rendered - included)},
        "page_links": {"total": len(links), "resolved_to_an_endpoint": _pct(len(links) - len(links_missed),
                                                                           len(links))},
        "views_returned": {"total": len(renders), "resolved_to_a_page": _pct(len(renders) - len(renders_missed),
                                                                           len(renders))},
        "sql": {"statements": len(sql), "in_java_strings": sum(1 for n in sql if (n.attrs or {}).get("inline")),
                "with_tables": _pct(len([n for n in sql if n.id in with_tables]), len(sql)),
                "run_by_some_code": _pct(len([n for n in sql if n.id in executed]), len(sql)),
                "tables": len({e.dst for e in edges if e.kind in ("reads", "writes")})},
        "spring_xml": {"beans": kinds["bean"], "wirings": len(wires),
                       "between_application_classes": sum(1 for r in wires if bean_class.get(r.target) in known
                                                          and bean_class.get(nodes[r.src_node].fqn) in known),
                       "to_or_from_framework_beans": sum(1 for r in wires if not (
                           bean_class.get(r.target) in known and bean_class.get(nodes[r.src_node].fqn) in known))},
        "not_read_yet": {what: count for what, globs, pattern in UNREAD
                         if (count := gitsrc.grep_files(Path(repo.path), stats["sha"], pattern, globs))},
    }
    if names:  # for the people inside: what was missed, by name
        report["names"] = {
            "missed_calls": Counter(f"{(r.attrs or {}).get('recv_type') or '?'}.{r.target}"
                                    for r in missed).most_common(30),
            "missed_statement_ids": Counter(r.target for r in sql_missed).most_common(20),
            "unresolved_page_links": Counter(r.target for r in links_missed).most_common(20),
            "unresolved_views": Counter(r.target for r in renders_missed).most_common(20),
        }
    return report


def _receiver(r: Ref) -> str:
    recv = (r.attrs or {}).get("recv")
    return {"type": "declared type, method not found (Lombok, generated, library base class)",
            "unknown": "receiver type unknown (lambda parameter, unresolved chain)",
            "call": "chained call whose return type is unknown", "self": "own class or its parents",
            "super": "superclass"}.get(recv, recv or "?")


def text(report: dict) -> str:
    lines = []
    for section, values in report.items():
        lines.append(section.replace("_", " ").capitalize())
        if section == "names":
            for key, items in values.items():
                lines.append(f"  {key.replace('_', ' ')}:")
                lines += [f"    {count:>5}  {name}" for name, count in items] or ["    (none)"]
            continue
        for key, value in values.items():
            if isinstance(value, dict):
                lines.append(f"  {key.replace('_', ' ')}:")
                lines += [f"    {k}: {v}" for k, v in value.items()] or ["    (none)"]
            else:
                lines.append(f"  {key.replace('_', ' ')}: {value}")
    return "\n".join(lines)


# --- the coverage figures the Studio shows (GET /v1/repos/{repo_id}/coverage) --------------------------------------

_cache: dict[tuple, dict] = {}  # (project, repo, sha, copy) -> figures: a commit's never change


def coverage(project: str, repo_id: str) -> dict:
    """How well the graph covers a repository at its synced commit, as labelled figures (numbers only, no names)."""
    from codebrain.query import _result

    with session() as s:
        repo = s.execute(select(Repo).where(Repo.project == project, Repo.repo_id == repo_id)).scalar()
        sha = repo.synced_sha if repo is not None else None
        path = repo.path if repo is not None else None
    if repo is None:
        return _result(False, f"Unknown repository {repo_id!r}", repo_id=repo_id, sha=None, metrics=[],
                       not_read_yet=[])
    if not sha:
        return _result(False, f"{repo_id} isn't indexed yet", repo_id=repo_id, sha=None, metrics=[], not_read_yet=[])
    key = (project, repo_id, sha, path)  # the copy too: the same commit re-registered elsewhere is read again
    if key not in _cache:
        try:
            r = build(project, repo_id, sha, index=False)
        except Exception as e:  # noqa: BLE001 - e.g. the copy it reads is gone: say so, change nothing
            return _result(False, f"Couldn't work out {repo_id}'s coverage: {str(e).splitlines()[0][:300]}",
                           repo_id=repo_id, sha=sha, metrics=[], not_read_yet=[])
        files = r["repository"]

        def of(share: str, total: int) -> str:
            return f"{share} of {total}" if total else "none in this repository"

        metrics = [
            ("files", "Files indexed", f"{files['indexed']} of {files['files']}"),
            ("parse_errors", "Files that couldn't be parsed", str(files["parse_errors"])),
            ("classes", "Classes", str(r["code"]["classes"])),
            ("methods", "Methods", str(r["code"]["methods"])),
            ("calls", "Calls into the application's own code resolved",
             of(r["calls"]["resolved"], r["calls"]["into_own_code"])),
            ("ibatis", "iBatis/MyBatis calls resolved to their statement",
             of(r["ibatis_calls"]["resolved"], r["ibatis_calls"]["by_statement_id"])),
            ("endpoints", "URLs routed to a handler",
             of(r["endpoints"]["routed_to_a_handler"], r["endpoints"]["total"])),
            ("page_links", "Page links resolved to a URL",
             of(r["page_links"]["resolved_to_an_endpoint"], r["page_links"]["total"])),
            ("views", "Views returned resolved to a page",
             of(r["views_returned"]["resolved_to_a_page"], r["views_returned"]["total"])),
            ("sql_tables", "SQL statements linked to tables",
             of(r["sql"]["with_tables"], r["sql"]["statements"])),
            ("sql_run", "SQL statements run by some code", of(r["sql"]["run_by_some_code"], r["sql"]["statements"])),
            ("tables", "Tables", str(r["sql"]["tables"])),
            ("low_confidence", "Links resolved by heuristics (low confidence)", r["code"]["low_confidence_edges"]),
        ]
        _cache[key] = {"metrics": [{"key": k, "label": label, "value": v} for k, label, v in metrics],
                       "not_read_yet": [{"what": what, "files": n} for what, n in r["not_read_yet"].items()]}
    return _result(True, "", sha, repo_id=repo_id, sha=sha, **_cache[key])
