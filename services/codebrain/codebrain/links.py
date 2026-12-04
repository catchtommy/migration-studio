"""Calls between repositories: a method calling another service over HTTP (RestTemplate, RestClient, WebClient, a
Feign client: the parser's `http_call` references, by verb and path) linked to the endpoint that answers it in another
repository, matched by path. Edges stay within one repository's commit; these links are worked out when asked, from
each repository's synced commit, and kept until a sync or a registration changes them.

The contracts the Studio registered with its anchors (each operation's verb and path, the provider, its status) name
the links they cover, and say what doesn't fit, as drift to review, never as something that stops a run:

- unserved operations: a contract its provider is said to provide (provided-by-service or provided-by-monolith) whose
  operation no endpoint answers there;
- undeclared calls: a call from one domain's code to another domain's endpoint that no contract covers, or a call to
  an internal API (/internal/api/...) that nothing answers.

A path matches when its segments match (a path variable, or a part the code builds at run time, {*}, matches any
segment). A call whose URL starts with a base read at run time matches the end of an endpoint's path."""

from collections import defaultdict

from sqlalchemy import select

from codebrain.db import Anchor, Manifest, Node, Ref, session
from codebrain.query import _graphs, _result, once

UNKNOWN = "{*}"
INTERNAL = "/internal/api/"
PROVIDED = ("provided-by-service", "provided-by-monolith")
_links: dict[tuple, dict] = {}


def _segments(path: str) -> tuple[bool, list[str]]:
    """(starts with a part built at run time, the path's segments)."""
    parts = [p for p in path.split("/") if p]
    leading = bool(parts) and parts[0] == UNKNOWN
    while parts and parts[0] == UNKNOWN:
        parts = parts[1:]
    return leading, parts


def _wild(segment: str) -> bool:
    return segment.startswith("{") or UNKNOWN in segment or segment == "*"


def _same(a: str, b: str) -> bool:
    return _wild(a) or _wild(b) or a.lower() == b.lower()


def matches(call: str, endpoint: str) -> str | None:
    """How a call's path matches an endpoint's: "high" (the whole path), "low" (the end of it: the call's base is
    read at run time, or the service has a context path), None (no match)."""
    leading, c = _segments(call)
    _, e = _segments(endpoint)
    literal = [s for s in c if not _wild(s)]
    if len(literal) < 2 or len(c) > len(e):
        return None
    if not all(_same(x, y) for x, y in zip(c, e[len(e) - len(c):])):
        return None
    return "high" if len(c) == len(e) and not leading else "low"


def _verbs_fit(a: str | None, b: str | None) -> bool:
    return not a or not b or a.upper() == b.upper()


def _contracts(s, project: str) -> dict[str, dict]:
    """The contracts registered with the anchors: key -> {provider, status, consumers, operations [(verb, path)]}."""
    out: dict[str, dict] = {}
    for a in s.execute(select(Anchor).where(Anchor.project == project, Anchor.kind.in_(
            ("contract", "contract_op", "contract_use")))).scalars():
        c = out.setdefault(a.feature or "", {"provider": a.domain, "status": "", "consumers": [], "operations": []})
        if a.kind == "contract":
            c["status"] = a.value
        elif a.kind == "contract_use":
            c["consumers"].append(a.value)
        else:
            verb, _, path = a.value.partition(" ")
            c["operations"].append((None if verb in ("", "*") else verb, path))
    return out


def links(project: str) -> dict:
    """The calls between the project's repositories, with the contract each one is under, and the contract gaps.
    Worked out once per set of synced commits and anchors."""
    with session() as s:
        graphs = [*_graphs(s, project, "monolith")[0], *_graphs(s, project, "service")[0]]
        anchors = tuple(sorted((a.kind, a.domain or "", a.feature or "", a.value) for a in s.execute(
            select(Anchor).where(Anchor.project == project)).scalars()))
        key = (project, tuple((g.repo.repo_id, g.snap.sha, str(g.snap.finished_at)) for g in graphs), anchors)
        return once(_links, key, lambda: _work_out(s, project, graphs))


def _work_out(s, project: str, graphs) -> dict:
    contracts = _contracts(s, project)
    endpoints = []  # (graph, node)
    calls = []  # (graph, caller node, verb, path, line)
    for g in graphs:
        for n in g.nodes(Node.kind == "endpoint"):
            endpoints.append((g, n))
        refs = list(s.execute(select(Ref).where(Ref.kind == "http_call", Ref.blob_sha.in_(
            select(Manifest.blob_sha).where(Manifest.snapshot_id == g.snap.id)))).scalars())
        callers = g.by_id({r.src_node for r in refs})
        for r in refs:
            if r.src_node in callers:
                calls.append((g, callers[r.src_node], (r.attrs or {}).get("verb"), r.target, r.line))
    for g in graphs:
        g.prefetch([n for gg, n in endpoints if gg is g] + [c for gg, c, *_ in calls if gg is g])

    def path_of(n: Node) -> str:
        return (n.attrs or {}).get("path") or n.name

    def domain_of(g, n) -> str | None:
        return g.domain_of(n)

    def contract_of(verb: str | None, path: str, domain: str | None) -> str | None:
        """The contract whose operation this endpoint is (its provider's, when the endpoint's domain is known)."""
        for key, c in contracts.items():
            if domain and c["provider"] and c["provider"] != domain:
                continue
            for v, p in c["operations"]:
                if _verbs_fit(v, verb) and matches(p, path) == "high":
                    return key
        return None

    def ref(g, n) -> str:
        return f"{g.repo.repo_id}:{n.id}"

    out_links, undeclared = [], []
    for g, caller, verb, path, line in calls:
        found = []
        for g2, e in endpoints:
            if g2.repo.repo_id == g.repo.repo_id:
                continue  # within a repository the graph's own edges say it
            sure = matches(path, path_of(e)) if _verbs_fit(verb, (e.attrs or {}).get("verb")) else None
            if sure:
                found.append((sure, g2, e))
        if any(sure == "high" for sure, *_ in found):
            found = [f for f in found if f[0] == "high"]
        source = domain_of(g, caller)
        for sure, g2, e in found:
            target = domain_of(g2, e)
            e_verb = (e.attrs or {}).get("verb")
            contract = contract_of(e_verb or verb, path_of(e), target)
            out_links.append({"src": ref(g, caller), "dst": ref(g2, e), "kind": "calls_http",
                              "confidence": sure if len(found) == 1 else "low", "verb": verb or e_verb,
                              "path": path, "contract": contract, "from_domain": source, "to_domain": target,
                              "line": line})
            if contract is None and source and target and source != target:
                undeclared.append({"key": f"undeclared:{g.repo.repo_id}:{caller.name}:{(verb or '').upper()} {path}",
                                   "caller": caller.name, "from_domain": source, "to_domain": target,
                                   "call": f"{(verb or '').upper()} {path}".strip(), "endpoint": e.fqn,
                                   "citations": g.citation(caller)})
        if not found and INTERNAL in path and not path.startswith(UNKNOWN):
            undeclared.append({"key": f"undeclared:{g.repo.repo_id}:{caller.name}:{(verb or '').upper()} {path}",
                               "caller": caller.name, "from_domain": source, "to_domain": None,
                               "call": f"{(verb or '').upper()} {path}".strip(), "endpoint": None,
                               "citations": g.citation(caller)})

    unserved = []
    for key, c in sorted(contracts.items()):
        if c["status"] not in PROVIDED:
            continue
        want_role = "service" if c["status"] == "provided-by-service" else "monolith"
        served = [(g, e) for g, e in endpoints if g.repo.role == want_role and (
            want_role == "monolith" or not g.repo.domain or g.repo.domain == c["provider"])]
        for verb, path in c["operations"]:
            if not any(_verbs_fit(verb, (e.attrs or {}).get("verb")) and matches(path, path_of(e)) == "high"
                       for g, e in served):
                unserved.append({"key": f"unserved:{key}:{(verb or '').upper()} {path}", "contract": key,
                                 "provider": c["provider"], "operation": f"{(verb or '').upper()} {path}".strip(),
                                 "expected_in": want_role})
    sha = graphs[0].snap.sha if graphs else None
    return _result(bool(graphs), "" if graphs else "Nothing is indexed for this project yet", sha,
                   links=out_links, unserved_operations=unserved,
                   undeclared_calls=list({u["key"]: u for u in undeclared}.values()))


def touching(project: str, refs: set[str]) -> list[dict]:
    """The links one of whose ends is among `refs` ("repo:node")."""
    return [link for link in links(project).get("links") or [] if link["src"] in refs or link["dst"] in refs]


def by_domain(project: str) -> dict[tuple[str, str], int]:
    """How many calls go over HTTP from one domain's code to another's (the domain map's links)."""
    out: dict[tuple[str, str], int] = defaultdict(int)
    for link in links(project).get("links") or []:
        a, b = link.get("from_domain"), link.get("to_domain")
        if a and b and a != b:
            out[(a, b)] += 1
    return out
