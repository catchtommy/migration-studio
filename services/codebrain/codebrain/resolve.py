"""Turning a commit's references into edges: which class a type name means (imports, same package, nested, then a
unique simple name), which method a call reaches (the receiver's declared type, up the superclasses; through an
interface to its only implementation; a MyBatis mapper interface to its SQL statement), which statement an iBatis
call names, which handler a URL routes to, and the tables SQL reads and writes (for JPA: an entity's table, and a
repository's inherited CRUD methods to the statements they run).

An edge found by a guess (a unique simple name, a method name unique in the code, an interface with several
implementations) is marked low confidence."""

from collections import defaultdict

from sqlalchemy import delete, insert, select
from sqlalchemy.orm import Session

from codebrain.db import Edge, Manifest, Node, Ref

TYPES = {"class", "interface", "enum"}


class _Snapshot:
    def __init__(self, s: Session, snapshot_id: int):
        self.s = s
        self.sid = snapshot_id
        blobs = select(Manifest.blob_sha).where(Manifest.snapshot_id == snapshot_id)
        self.nodes = {r.id: r for r in s.execute(
            select(Node.id, Node.kind, Node.fqn, Node.name, Node.attrs).where(Node.blob_sha.in_(blobs)))}
        self.refs = s.execute(select(Ref).where(Ref.blob_sha.in_(blobs))).scalars().all()
        self.classes: dict[str, int] = {}
        self.kind_of: dict[str, str] = {}
        self.by_simple: dict[str, list[str]] = defaultdict(list)
        self.methods: dict[str, dict[str, list[tuple[int, int]]]] = defaultdict(lambda: defaultdict(list))
        self.methods_by_name: dict[str, list[int]] = defaultdict(list)
        self.sql: dict[str, int] = {}
        self.sql_by_id: dict[str, list[int]] = defaultdict(list)
        self.modules: dict[str, int] = {}
        self.beans: dict[str, str] = {}  # Spring bean id or name -> class
        self.views: list[tuple[str, int]] = []  # (path, node) of JSPs
        self.endpoints: dict[str, list[int]] = defaultdict(list)  # URL path -> endpoints (GET, POST, ...)
        self.wiring: dict[tuple[str, str], str] = {}  # (class, field) -> class Spring XML wires into it
        # JPA: an entity's name (as JPQL and the parser name it, upper case) -> (its table, the other tables it is
        # stored in); a repository interface -> its entity
        self.entities: dict[str, tuple[str, list[str]]] = {}
        self.repositories: dict[str, str] = {}
        for nid, n in self.nodes.items():
            if n.kind in TYPES:
                self.classes[n.fqn] = nid
                self.kind_of[n.fqn] = n.kind
                self.by_simple[n.fqn.rsplit(".", 1)[-1]].append(n.fqn)
                attrs = n.attrs or {}
                if attrs.get("entity"):
                    e = attrs["entity"]
                    for key in {e["name"].upper(), n.fqn.rsplit(".", 1)[-1].upper()}:
                        self.entities[key] = (e["table"], e.get("tables") or [])
                if attrs.get("repository_entity"):
                    self.repositories[n.fqn] = attrs["repository_entity"]
            elif n.kind == "method":
                self.methods[n.attrs["class"]][n.attrs["method"]].append((n.attrs["arity"], nid))
                self.methods_by_name[n.attrs["method"]].append(nid)
            elif n.kind == "sql":
                self.sql[n.fqn] = nid
                self.sql_by_id[n.attrs["id"]].append(nid)
            elif n.kind == "module":
                self.modules[n.fqn] = nid
            elif n.kind == "bean":
                for name in (n.attrs or {}).get("names") or [n.fqn]:
                    self.beans[name] = (n.attrs or {}).get("class", "")
            elif n.kind == "view":
                self.views.append((n.fqn, nid))
            elif n.kind == "endpoint":
                path = (n.attrs or {}).get("path") or n.name
                self.endpoints[path.rstrip("/") or "/"].append(nid)
        # method -> names of methods it looks up by reflection (getMethod("insertList")): what an object passed to
        # it runs, as far as the arguments' types tell
        self.reflects: dict[int, set[str]] = defaultdict(set)
        for ref in self.refs:
            if ref.kind == "reflect":
                self.reflects[ref.src_node].add(ref.target)
        self.supers: dict[str, list[str]] = defaultdict(list)  # class -> classes it extends / implements
        self.implementors: dict[str, list[str]] = defaultdict(list)
        self.edges: dict[tuple[int, int, str], dict] = {}
        self.unresolved = 0
        self._globals: dict[tuple[str, str], int] = {}

    # --- what a name means ----------------------------------------------------------------------------------------
    def owner(self, node_id: int) -> str | None:
        n = self.nodes[node_id]
        return n.fqn if n.kind in TYPES else (n.attrs or {}).get("class")

    def type(self, name: str, context: str | None) -> tuple[str | None, str]:
        """The class a type name means where `context` (a class) uses it, and how sure that is."""
        if not name:
            return None, "high"
        if name in self.classes:
            return name, "high"
        attrs = (self.nodes[self.classes[context]].attrs or {}) if context in self.classes else {}
        package, imports = attrs.get("package", ""), attrs.get("imports", [])
        first, _, rest = name.partition(".")
        for imp in imports:
            if imp.endswith("." + first):  # imported, or a nested type of an imported one
                candidate = imp + ("." + rest if rest else "")
                return (candidate, "high") if candidate in self.classes else (None, "high")  # a library's
        outer = context
        while outer:  # nested in this class or an enclosing one
            if f"{outer}.{name}" in self.classes:
                return f"{outer}.{name}", "high"
            outer = outer.rsplit(".", 1)[0] if "." in outer and outer.rsplit(".", 1)[0] in self.classes else None
        if f"{package}.{name}" in self.classes:
            return f"{package}.{name}", "high"
        for imp in imports:
            if imp.endswith(".*") and f"{imp[:-2]}.{name}" in self.classes:
                return f"{imp[:-2]}.{name}", "high"
        same = self.by_simple.get(name.rsplit(".", 1)[-1], [])
        if len(same) == 1:
            return same[0], "low"
        return None, "high"

    def lineage(self, cls: str) -> list[str]:
        """The class and its superclasses and interfaces, nearest first."""
        out, todo = [], [cls]
        while todo:
            c = todo.pop(0)
            if c not in out:
                out.append(c)
                todo += self.supers.get(c, [])
        return out

    def method(self, cls: str, name: str, arity: int, args: list | None = None) -> list[int]:
        """The method a call reaches in the class or the nearest ancestor that has one by that name: the overload
        with as many parameters, and among several such, the one whose parameter types fit the known arguments."""
        for c in self.lineage(cls):
            found = self.methods.get(c, {}).get(name)
            if found:
                exact = [nid for a, nid in found if a == arity]
                if len(exact) > 1 and args and any(args):
                    fitting = [nid for nid in exact if self._fits(nid, args)]
                    exact = fitting or exact
                return exact or [nid for _, nid in found]
        return []

    def _fits(self, method: int, args: list) -> bool:
        params = (self.nodes[method].attrs or {}).get("params") or []
        numeric = {"int", "long", "short", "byte", "double", "float", "Integer", "Long", "Double", "BigDecimal"}
        for arg, param in zip(args, params):
            if arg is None or param in ("Object", arg) or (arg in numeric and param in numeric):
                continue
            if arg == "boolean" and param == "Boolean" or arg == "char" and param == "Character":
                continue
            if arg in self.by_simple and param in {p.rsplit(".", 1)[-1] for c in self.by_simple[arg]
                                                   for p in self.lineage(c)}:
                continue  # a subclass or implementation of the parameter's type
            return False
        return True

    def receiver(self, attrs: dict, cls: str | None, depth: int = 0) -> tuple[str | None, str]:
        """The class a call's receiver is, and how sure that is: a declared type, or the return type of the call
        it is made on (resolved the same way, inner call first)."""
        recv = attrs.get("recv")
        if recv == "type":
            return self.type(attrs.get("recv_type", ""), cls)
        if recv == "self":
            return cls, "high"
        if recv == "super" and cls:
            return next(iter(self.supers.get(cls, [])), None), "high"
        if recv == "call" and depth < 6:
            inner = attrs["inner"]
            start, sure = self.receiver(inner, cls, depth + 1)
            if start is None:
                return None, sure
            methods = self.method(start, inner["name"], inner.get("arity", 0), inner.get("args"))
            returns = {((self.nodes[m].attrs or {}).get("returns"), self.nodes[m].attrs["class"]) for m in methods}
            returns.discard((None, None))
            if not returns:
                return None, sure
            ret, owner = next(iter(returns))
            target, sure2 = self.type(ret or "", owner)
            return target, "low" if "low" in (sure, sure2) or len(returns) > 1 else "high"
        return None, "high"

    def global_node(self, kind: str, fqn: str) -> int:
        """A table or library: named by what uses it, shared by every commit."""
        key = (kind, fqn)
        if key not in self._globals:
            found = self.s.execute(select(Node.id).where(Node.blob_sha == "", Node.kind == kind,
                                                         Node.fqn == fqn)).scalar()
            if found is None:
                node = Node(blob_sha="", kind=kind, fqn=fqn, name=fqn, attrs={})
                self.s.add(node)
                self.s.flush()
                found = node.id
            self._globals[key] = found
        return self._globals[key]

    def edge(self, src: int, dst: int, kind: str, line: int | None, confidence: str = "high") -> None:
        key = (src, dst, kind)
        known = self.edges.get(key)
        if known is None or (known["confidence"] == "low" and confidence == "high"):
            self.edges[key] = {"snapshot_id": self.sid, "src": src, "dst": dst, "kind": kind, "line": line,
                               "confidence": confidence}

    # --- the references, in order: types first (calls go up the hierarchy) ----------------------------------------
    def run(self) -> dict:
        for ref in self.refs:
            if ref.kind in ("extends", "implements"):
                cls = self.owner(ref.src_node)
                target, sure = self.type(ref.target, cls)
                if target is None:
                    continue
                self.supers[cls].append(target)
                if ref.kind == "implements" or self.kind_of.get(target) == "interface":
                    self.implementors[target].append(cls)
                self.edge(ref.src_node, self.classes[target], ref.kind, ref.line, sure)
        for ref in self.refs:
            if ref.kind == "wires":
                self._wires(ref)
        for ref in self.refs:
            if ref.kind == "wires":
                continue
            handler = getattr(self, f"_{ref.kind}", None)
            if handler is not None:
                handler(ref)
        self.s.execute(delete(Edge).where(Edge.snapshot_id == self.sid))
        if self.edges:
            self.s.execute(insert(Edge), list(self.edges.values()))
        return {"nodes": len(self.nodes), "refs": len(self.refs), "edges": len(self.edges),
                "unresolved_calls": self.unresolved}

    def _call(self, ref: Ref) -> None:
        attrs = ref.attrs or {}
        cls = self.owner(ref.src_node)
        recv, arity, name = attrs.get("recv"), attrs.get("arity", 0), ref.target
        found: list[int] = []
        sure = "high"
        if recv in ("self", "super") and cls:
            start = cls if recv == "self" else next(iter(self.supers.get(cls, [])), None)
            found = self.method(start, name, arity, attrs.get("args")) if start else []
        elif recv in ("type", "call"):
            target, sure = self.receiver(attrs, cls)
            if target is None:
                return  # a library's type (String, List, a framework class): not in the graph
            sql = self.sql.get(f"{target}.{name}")
            if sql is not None:  # a MyBatis mapper interface: the method runs the statement of the same id
                self.edge(ref.src_node, sql, "executes", ref.line, sure)
            wired = self.wiring.get((cls, attrs.get("field"))) if attrs.get("field") else None
            if wired and wired in self.classes:  # Spring XML says which class this field gets
                found = self.method(wired, name, arity, attrs.get("args"))
                if found:
                    for nid in self.method(target, name, arity, attrs.get("args")):
                        self.edge(ref.src_node, nid, "calls", ref.line, sure)  # the interface's method too
                    for nid in found:
                        self.edge(ref.src_node, nid, "calls", ref.line, sure)
                    return
            found = self.method(target, name, arity, attrs.get("args"))
            if not found and self._inherited_crud(ref, target, name, sure):
                return
            if not found and name == "<init>":  # no constructor written: it creates an instance of the class
                self.edge(ref.src_node, self.classes[target], "instantiates", ref.line, sure)
                return
            if self.kind_of.get(target) == "interface":
                impls = self.implementors.get(target, [])
                for impl in impls:
                    for nid in self.method(impl, name, arity, attrs.get("args")):
                        self.edge(ref.src_node, nid, "calls", ref.line, sure if len(impls) == 1 else "low")
        else:  # receiver unknown: a method name found in one class only
            candidates = {self.nodes[nid].attrs["class"]: nid for nid in self.methods_by_name.get(name, [])}
            if len(candidates) == 1:
                found, sure = list(candidates.values()), "low"
        if not found and self.sql.get(f"{attrs.get('recv_type')}.{name}") is None:
            self.unresolved += 1
        for nid in found:
            self.edge(ref.src_node, nid, "calls", ref.line, sure if len(found) == 1 else "low")
            if nid in self.reflects:
                self._reflected(ref, nid, cls)

    def _reflected(self, ref: Ref, callee: int, cls: str | None) -> None:
        """A call passing objects to a method that runs a method of theirs by name: the caller reaches that method
        of each argument whose type has it (low confidence: it depends on what the callee does at run time)."""
        for arg in (ref.attrs or {}).get("args") or []:
            target, _ = self.type(arg or "", cls)
            if target is None:
                continue
            for name in self.reflects[callee]:
                for nid in self.method(target, name, 1):
                    self.edge(ref.src_node, nid, "calls", ref.line, "low")
                sql = self.sql.get(f"{target}.{name}")
                if sql is not None:
                    self.edge(ref.src_node, sql, "executes", ref.line, "low")

    def _sql_call(self, ref: Ref) -> None:
        nid = self.sql.get(ref.target)
        if nid is not None:
            self.edge(ref.src_node, nid, "executes", ref.line)
            return
        same = self.sql_by_id.get(ref.target.rsplit(".", 1)[-1], [])
        for nid in same:
            self.edge(ref.src_node, nid, "executes", ref.line, "high" if len(same) == 1 else "low")
        if not same:
            self.unresolved += 1

    def _routes_to(self, ref: Ref) -> None:
        attrs = ref.attrs or {}
        if "dst" in attrs:  # a Spring mapping: the method it annotates
            self.edge(ref.src_node, attrs["dst"], "routes_to", ref.line)
            return
        if attrs.get("bean"):  # a controller mapped in Spring XML: the request-handling methods it has
            cls = self.beans.get(ref.target, "")
            if cls not in self.classes:
                return
            from codebrain.parse_xml import CONTROLLER_METHODS
            handlers = [nid for m in CONTROLLER_METHODS for nid in self.methods_in(cls, m)] or [self.classes[cls]]
        else:  # a Struts action: its class's execute method
            cls = ref.target
            if cls not in self.classes:
                return
            handlers = self.method(cls, "execute", 4) or [self.classes[cls]]
        for nid in handlers:
            self.edge(ref.src_node, nid, "routes_to", ref.line)

    def methods_in(self, cls: str, name: str) -> list[int]:
        for c in self.lineage(cls):
            found = self.methods.get(c, {}).get(name)
            if found:
                return [nid for _, nid in found]
        return []

    def _wires(self, ref: Ref) -> None:
        """<property name="loanService" ref="loanServiceImpl"/>: the field gets that bean's class."""
        owner = self.beans.get(self.nodes[ref.src_node].fqn, "")
        target = self.beans.get(ref.target, "")
        if owner in self.classes and target in self.classes:
            prop = (ref.attrs or {}).get("property")
            if prop:
                self.wiring[(owner, prop)] = target
            self.edge(self.classes[owner], self.classes[target], "injects", ref.line)

    def _executes(self, ref: Ref) -> None:
        dst = (ref.attrs or {}).get("dst")
        if dst is not None:  # SQL written in the method
            self.edge(ref.src_node, dst, "executes", ref.line)

    def _renders(self, ref: Ref) -> None:
        """A page a controller or action shows: a JSP path, or a view name (cart/Cart -> .../cart/Cart.jsp)."""
        name = ref.target.strip("/")
        exact = [nid for path, nid in self.views if path.endswith(name)]
        named = exact or [nid for path, nid in self.views if path.rsplit(".", 1)[0].endswith("/" + name)]
        for nid in named:
            self.edge(ref.src_node, nid, "renders", ref.line, "high" if len(named) == 1 else "low")

    def _links_to(self, ref: Ref) -> None:
        """A URL a page (or a redirect) calls: the endpoints that answer it."""
        url = ref.target.rstrip("/") or "/"
        found = self.endpoints.get(url) or self.endpoints.get(url.removesuffix(".do")) or \
            self.endpoints.get(url + ".do") or []
        for nid in found:
            self.edge(ref.src_node, nid, "links_to", ref.line)

    def _includes(self, ref: Ref) -> None:
        page = ref.target.strip("/")
        for path, nid in self.views:
            if path.endswith(page):
                self.edge(ref.src_node, nid, "includes", ref.line)

    def _inherited_crud(self, ref: Ref, target: str, name: str, sure: str) -> bool:
        """A call of a method a Spring Data repository inherits (save, findById, deleteAll): the statement its
        reads or its writes run. Whether it was one."""
        repository = next((c for c in self.lineage(target) if c in self.repositories), None)
        if repository is None:
            return False
        from codebrain.parse_java import CRUD_READ, CRUD_WRITE
        kind = "write" if CRUD_WRITE.fullmatch(name) else "read" if CRUD_READ.fullmatch(name) else None
        sql = self.sql.get(f"{repository}#crud-{kind}") if kind else None
        if sql is None:
            return False
        self.edge(ref.src_node, sql, "executes", ref.line, sure)
        return True

    def _tables(self, ref: Ref, written: bool) -> list[str]:
        """The tables a read or write names: for a JPA statement, an entity's name stands for its table (and a write
        stores the entity's secondary, join and collection tables too); other names are tables."""
        if not (self.nodes[ref.src_node].attrs or {}).get("jpa"):
            return [ref.target]
        found = self.entities.get(ref.target.upper())
        if found is None:
            return [ref.target]
        table, others = found
        return [table, *others] if written else [table]

    def _reads(self, ref: Ref) -> None:
        for table in self._tables(ref, False):
            self.edge(ref.src_node, self.global_node("table", table), "reads", ref.line)

    def _writes(self, ref: Ref) -> None:
        for table in self._tables(ref, True):
            self.edge(ref.src_node, self.global_node("table", table), "writes", ref.line)

    def _injects(self, ref: Ref) -> None:
        target, sure = self.type(ref.target, self.owner(ref.src_node))
        if target is not None:
            self.edge(ref.src_node, self.classes[target], "injects", ref.line, sure)

    def _depends_on(self, ref: Ref) -> None:
        module = self.modules.get(ref.target)
        self.edge(ref.src_node, module if module is not None else self.global_node("library", ref.target),
                  "depends_on", ref.line)


def resolve_snapshot(s: Session, snapshot_id: int) -> dict:
    return _Snapshot(s, snapshot_id).run()
