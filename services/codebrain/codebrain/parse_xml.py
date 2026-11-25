"""XML the monolith is wired with: MyBatis / iBatis mappers (SQL statements and the tables they read and write),
Struts action mappings (URLs to action classes) and Maven poms (modules and the libraries they use)."""

import re
import xml.etree.ElementTree as ET

import sqlglot
from sqlglot import exp

from codebrain.parsing import ParsedFile, ParsedNode, ParsedRef

STATEMENTS = {"select", "insert", "update", "delete", "statement", "procedure"}
WRITES = {"insert", "update", "delete"}


def _xml(content: bytes) -> ET.Element:
    # DOCTYPEs name DTDs on the internet: drop them rather than let a parser go looking
    text = re.sub(rb"<!DOCTYPE[^>]*(\[[^\]]*\])?\s*>", b"", content, count=1)
    return ET.fromstring(text)


def _line(text: str, needle: str) -> int | None:
    at = text.find(needle)
    return text.count("\n", 0, at) + 1 if at >= 0 else None


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def tables(sql: str) -> tuple[set[str], set[str]]:
    """(tables read, tables written) by an SQL statement. Dynamic SQL is flattened to its text first; what sqlglot
    can't parse falls back to the words after FROM / JOIN / INTO / UPDATE."""
    sql = re.sub(r"[#$]\{[^}]*\}|#[\w.:]+#|\$[\w.]+\$", "1", sql)  # MyBatis #{x} / ${x}, iBatis #x# / $x$
    reads: set[str] = set()
    writes: set[str] = set()
    try:
        for tree in sqlglot.parse(sql, read="oracle"):
            if tree is None:
                continue
            written = None
            if isinstance(tree, (exp.Insert, exp.Update, exp.Delete, exp.Merge)):
                target = tree.this
                written = target.find(exp.Table) if not isinstance(target, exp.Table) else target
                if written is not None:
                    writes.add(written.name.upper())
            ctes = {c.alias.upper() for c in tree.find_all(exp.CTE)}
            for table in tree.find_all(exp.Table):
                if table is not written and table.name and table.name.upper() not in ctes:
                    reads.add(table.name.upper())
    except Exception:  # noqa: BLE001 - not SQL sqlglot knows: the plain reading below
        for word in re.findall(r"\b(?:FROM|JOIN)\s+([A-Za-z_][\w$#.]*)", sql, re.I):
            reads.add(word.split(".")[-1].upper())
        for word in re.findall(r"\b(?:INTO|UPDATE)\s+([A-Za-z_][\w$#.]*)", sql, re.I):
            writes.add(word.split(".")[-1].upper())
    reads -= {"DUAL"}
    return reads - writes, writes


def _statement_text(element: ET.Element, fragments: dict[str, ET.Element], depth: int = 0) -> str:
    """A statement's SQL with its <include refid="..."/> fragments put in (iBatis and MyBatis)."""
    parts = [element.text or ""]
    for child in element:
        if _local(child.tag) == "include":
            refid = child.get("refid", "")
            fragment = fragments.get(refid)
            if fragment is None:  # "Namespace.id": a fragment of this file named with its namespace
                fragment = fragments.get(refid.rsplit(".", 1)[-1])
            if fragment is not None and depth < 5:
                parts.append(_statement_text(fragment, fragments, depth + 1))
        else:
            parts.append(_statement_text(child, fragments, depth))
        parts.append(child.tail or "")
    return "".join(parts)


def parse_mapper(path: str, content: bytes) -> ParsedFile:
    out = ParsedFile()
    root = _xml(content)
    text = content.decode("utf-8", errors="replace")
    namespace = root.get("namespace", "")
    stem = path.rsplit("/", 1)[-1]
    fragments = {e.get("id"): e for e in root.iter() if _local(e.tag) == "sql" and e.get("id")}
    for element in root.iter():
        op = _local(element.tag)
        sid = element.get("id")
        if op not in STATEMENTS or not sid:
            continue
        sql = " ".join(_statement_text(element, fragments).split())
        read, written = tables(sql)
        line = _line(text, f'id="{sid}"')
        node = out.add(ParsedNode("sql", f"{namespace}.{sid}" if namespace else sid, f"{stem}#{sid}", line, line,
                                  {"op": op, "namespace": namespace, "id": sid, "path": path,
                                   "sql": sql[:2000]}))
        for table in sorted(read):
            out.refs.append(ParsedRef(node, "reads", table, line))
        for table in sorted(written):
            out.refs.append(ParsedRef(node, "writes", table, line))
    return out


def parse_struts(path: str, content: bytes) -> ParsedFile:
    out = ParsedFile()
    root = _xml(content)
    text = content.decode("utf-8", errors="replace")
    for action in root.iter("action"):
        url, handler = action.get("path"), action.get("type")
        if not url:
            continue
        line = _line(text, f'path="{url}"')
        forwards = {f.get("name"): f.get("path") for f in action.iter("forward") if f.get("path")}
        endpoint = out.add(ParsedNode("endpoint", f"{url}.do", f"{url}.do", line, line,
                                      {"path": f"{url}.do", "struts_path": url, "handler": handler or "",
                                       "forwards": forwards}))
        if handler:
            out.refs.append(ParsedRef(endpoint, "routes_to", handler, line, {"struts": True}))
        pages = set(forwards.values()) | {action.get("input"), action.get("forward")}
        for page in sorted(p for p in pages if p):
            # a page (or another action) it shows: JSPs are matched by path, .do by URL
            out.refs.append(ParsedRef(endpoint, "renders" if not page.split("?")[0].endswith(".do") else "links_to",
                                      page.split("?")[0], line))
    return out


# Spring 2/3 controllers mapped in XML: the methods a request reaches, by the base class they extend
CONTROLLER_METHODS = ("handleRequestInternal", "handleRequest", "onSubmit", "doSubmitAction", "processFormSubmission",
                      "formBackingObject", "referenceData", "showForm", "handle")


def parse_spring(path: str, content: bytes) -> ParsedFile:
    """Spring XML: beans and what is wired into them (<property ref>, <constructor-arg ref>), which decides the
    class a field really gets; and controllers mapped to URLs by bean name or a SimpleUrlHandlerMapping."""
    out = ParsedFile()
    root = _xml(content)
    text = content.decode("utf-8", errors="replace")
    beans: dict[str, int] = {}
    url_maps: list[tuple[str, str, int | None]] = []
    for bean in root.iter():
        if _local(bean.tag) != "bean":
            continue
        cls = bean.get("class", "")
        ids = [bean.get("id")] if bean.get("id") else []
        ids += [n for n in re.split(r"[,;\s]+", bean.get("name", "")) if n]
        if not cls:
            continue
        line = _line(text, f'"{ids[0]}"') if ids else _line(text, f'"{cls}"')
        node = None
        if ids:  # an anonymous bean (a handler mapping) can't be wired into others
            node = out.add(ParsedNode("bean", ids[0], ids[0], line, line, {"class": cls, "names": ids,
                                                                           "path": path}))
        for name in ids:
            beans[name] = node
            if name.startswith("/"):  # <bean name="/loan/create.do" class="...Controller">
                url_maps.append((name, ids[0], line))
        for child in bean:
            tag = _local(child.tag)
            if tag in ("property", "constructor-arg"):
                ref = child.get("ref") or next((r.get("bean") or r.get("local") for r in child
                                                if _local(r.tag) == "ref"), None)
                if ref and node is not None:
                    out.refs.append(ParsedRef(node, "wires", ref, line, {"property": child.get("name") or ""}))
                if tag == "property" and child.get("name") == "mappings":  # SimpleUrlHandlerMapping
                    for prop in child.iter():
                        if _local(prop.tag) == "prop" and prop.get("key"):
                            url_maps.append((prop.get("key"), (prop.text or "").strip(), line))
                        elif _local(prop.tag) == "value" and prop.text:
                            for entry in prop.text.splitlines():
                                key, _, target = entry.strip().partition("=")
                                if key.startswith("/") and target:
                                    url_maps.append((key.strip(), target.strip(), line))
    for url, bean_id, line in url_maps:
        endpoint = out.add(ParsedNode("endpoint", url, url, line, line, {"path": url, "bean": bean_id}))
        out.refs.append(ParsedRef(endpoint, "routes_to", bean_id, line, {"bean": True}))
    return out


JSP_LINKS = [
    re.compile(r"""<form\b[^>]*?\baction\s*=\s*["']([^"']+)["']""", re.I),
    re.compile(r"""<(?:html|s|stripes|form):form\b[^>]*?\baction\s*=\s*["']([^"']+)["']""", re.I),
    re.compile(r"""<(?:html|s):link\b[^>]*?\b(?:action|page|href)\s*=\s*["']([^"']+)["']""", re.I),
    re.compile(r"""<a\b[^>]*?\bhref\s*=\s*["']([^"'#][^"']*)["']""", re.I),
    re.compile(r"""<c:url\b[^>]*?\bvalue\s*=\s*["']([^"']+)["']""", re.I),
    re.compile(r"""["']([^"'\s<>]+\.do)(?:\?[^"']*)?["']"""),  # a .do URL anywhere: scripts, onclick
]
JSP_INCLUDES = [
    re.compile(r"""<jsp:(?:include|forward)\b[^>]*?\bpage\s*=\s*["']([^"']+)["']""", re.I),
    re.compile(r"""<%@\s*include\s+file\s*=\s*["']([^"']+)["']""", re.I),
]


def _url(raw: str, struts: bool) -> str | None:
    """A link as the server sees it: without ${contextPath}, the host, the query string; a Struts action gets
    its .do."""
    url = re.sub(r"\$\{[^}]*\}|<%=[^%]*%>", "", raw).split("?")[0].split("#")[0].strip()
    url = re.sub(r"^https?://[^/]+", "", url)
    if not url or url.startswith(("javascript:", "mailto:")) or re.search(r"\.(css|js|gif|png|jpg|ico)$", url, re.I):
        return None
    if not url.startswith("/"):
        url = "/" + url
    if struts and "." not in url.rsplit("/", 1)[-1]:
        url += ".do"
    return url


def parse_jsp(path: str, content: bytes) -> ParsedFile:
    """A page: the URLs its forms, links and scripts call, and the pages it includes."""
    out = ParsedFile()
    text = content.decode("utf-8", errors="replace")
    node = out.add(ParsedNode("view", path, path.rsplit("/", 1)[-1], 1, text.count("\n") + 1, {"path": path}))
    seen: set[tuple[str, str]] = set()
    for i, pattern in enumerate(JSP_LINKS):
        for m in pattern.finditer(text):
            url = _url(m.group(1), struts=i in (1, 2) and m.group(0).lower().startswith("<html"))
            if url and ("links_to", url) not in seen:
                seen.add(("links_to", url))
                out.refs.append(ParsedRef(node, "links_to", url, text.count("\n", 0, m.start()) + 1))
    for pattern in JSP_INCLUDES:
        for m in pattern.finditer(text):
            page = re.sub(r"\$\{[^}]*\}", "", m.group(1)).split("?")[0]
            if page and ("includes", page) not in seen:
                seen.add(("includes", page))
                out.refs.append(ParsedRef(node, "includes", page, text.count("\n", 0, m.start()) + 1))
    return out


def parse_pom(path: str, content: bytes) -> ParsedFile:
    out = ParsedFile()
    root = _xml(content)
    ns = {"m": root.tag[1:].split("}")[0]} if root.tag.startswith("{") else {}

    def find(el, name):
        found = el.find(f"m:{name}", ns) if ns else el.find(name)
        return (found.text or "").strip() if found is not None and found.text else ""

    parent = root.find("m:parent", ns) if ns else root.find("parent")
    group = find(root, "groupId") or (find(parent, "groupId") if parent is not None else "")
    artifact = find(root, "artifactId")
    module = out.add(ParsedNode("module", f"{group}:{artifact}", artifact, 1, None,
                                {"path": path, "dir": path.rsplit("/", 1)[0] if "/" in path else ""}))
    deps = root.find("m:dependencies", ns) if ns else root.find("dependencies")
    for dep in (list(deps) if deps is not None else []):
        g, a = find(dep, "groupId"), find(dep, "artifactId")
        if a:
            out.refs.append(ParsedRef(module, "depends_on", f"{g}:{a}", None,
                                      {"version": find(dep, "version"), "scope": find(dep, "scope")}))
    return out
