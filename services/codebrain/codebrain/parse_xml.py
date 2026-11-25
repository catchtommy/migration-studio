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


def parse_mapper(path: str, content: bytes) -> ParsedFile:
    out = ParsedFile()
    root = _xml(content)
    text = content.decode("utf-8", errors="replace")
    namespace = root.get("namespace", "")
    stem = path.rsplit("/", 1)[-1]
    for element in root.iter():
        op = _local(element.tag)
        sid = element.get("id")
        if op not in STATEMENTS or not sid:
            continue
        sql = " ".join("".join(element.itertext()).split())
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
        if not url or not handler:
            continue
        line = _line(text, f'path="{url}"')
        endpoint = out.add(ParsedNode("endpoint", f"{url}.do", f"{url}.do", line, line,
                                      {"path": f"{url}.do", "struts_path": url, "handler": handler}))
        out.refs.append(ParsedRef(endpoint, "routes_to", handler, line, {"struts": True}))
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
