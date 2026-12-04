"""Java, with tree-sitter: types, their fields and methods, Spring request mappings (endpoints), and the calls
each method makes with what is known about the receiver (a field's, parameter's or local's declared type), so
calls can be resolved across files later (resolve.py). Calls that run an iBatis statement by name
(sqlMapClient.queryForObject("Loan.getLoan", ...)) are kept as SQL references.

JPA (a modernised service): an @Entity's table; a Spring Data repository's queries (each declared method, by its
@Query or its derived name, and the CRUD methods it inherits) and EntityManager calls become SQL statements that read
and write the entity's table, like iBatis SQL, so tables, drift and ownership see them. Their table names are the
entities' names (upper case) where the file can't know the table: the resolver puts the entity's table in."""

import re

import tree_sitter_java
from tree_sitter import Language, Node, Parser

from codebrain.parsing import ParsedFile, ParsedNode, ParsedRef

JAVA = Language(tree_sitter_java.language())
_parser = Parser(JAVA)

TYPE_DECLS = {"class_declaration": "class", "interface_declaration": "interface", "enum_declaration": "enum",
              "record_declaration": "class", "annotation_type_declaration": "interface"}
# Annotations that make a method an entry point a scheduler or a broker calls: what triggers it
TRIGGERS = {"Scheduled": "scheduled", "Schedules": "scheduled", "JmsListener": "message", "KafkaListener": "message",
            "RabbitListener": "message", "StreamListener": "message", "SqsListener": "message",
            "EventListener": "event", "TransactionalEventListener": "event"}
QUARTZ = {"Job", "QuartzJobBean", "StatefulJob", "InterruptableJob"}  # a Quartz job's execute(...) is an entry point
MAPPINGS = {"RequestMapping": None, "GetMapping": "GET", "PostMapping": "POST", "PutMapping": "PUT",
            "DeleteMapping": "DELETE", "PatchMapping": "PATCH"}
INJECT = {"Autowired", "Resource", "Inject"}
# iBatis (SqlMapClient, SqlMapClientTemplate) and MyBatis (SqlSession) calls naming a statement by its id
SQL_BY_ID = {"queryForObject", "queryForList", "queryForMap", "queryWithRowHandler", "queryForPaginatedList",
             "insert", "update", "delete", "selectOne", "selectList", "selectMap", "selectCursor"}
# JPA: Spring Data's repository interfaces (the entity is their first type argument), the CRUD methods a repository
# inherits, a derived query's verb, and EntityManager's methods
SPRING_DATA = {"Repository", "CrudRepository", "ListCrudRepository", "PagingAndSortingRepository",
               "ListPagingAndSortingRepository", "JpaRepository", "JpaSpecificationExecutor",
               "QuerydslPredicateExecutor", "RevisionRepository"}
CRUD_READ = re.compile(r"(find|get|read|query|search|stream|count|exists)\w*")
CRUD_WRITE = re.compile(r"(save|delete|remove|flush|insert|update)\w*")
EM_WRITE = {"persist", "merge", "remove"}
EM_READ = {"find", "getReference", "refresh", "lock"}
EM_QUERY = {"createQuery": False, "createNativeQuery": True}  # name -> native SQL (else JPQL)
# HTTP calls to another service: RestTemplate's methods (verb, or None: the arguments say), the verbs RestClient and
# WebClient chain before .uri(...), and Feign client interfaces (their mappings are calls, not endpoints)
REST_TEMPLATE = {"getForObject": "GET", "getForEntity": "GET", "postForObject": "POST", "postForEntity": "POST",
                 "postForLocation": "POST", "put": "PUT", "patchForObject": "PATCH", "delete": "DELETE",
                 "exchange": None, "execute": None}
REST_TEMPLATES = {"RestTemplate", "RestOperations", "TestRestTemplate", "OAuth2RestTemplate"}
CHAINED_VERBS = {"get": "GET", "post": "POST", "put": "PUT", "delete": "DELETE", "patch": "PATCH"}
UNKNOWN = "{*}"  # a part of a URL the code builds at run time (a base URL from configuration, a variable)


def http_path(url: str | None) -> str | None:
    """The path a call's URL names, without scheme, host and query: http://customer/api/x?id={*} -> /api/x. A URL
    built from a base the code reads at run time starts with {*}. None when it isn't a URL path."""
    if not url or " " in url.strip() or "/" not in url:
        return None
    url = url.strip()
    m = re.match(r"^[a-z][a-z0-9+.-]*://[^/]*(.*)$", url, re.I)
    if m:
        url = m.group(1) or "/"
    url = url.split("?", 1)[0].split("#", 1)[0]
    if not url.startswith(("/", UNKNOWN)):
        url = f"{UNKNOWN}/{url}" if url[:1] not in ("{", "$") else url
    url = re.sub(r"\$\{[^}]*\}", UNKNOWN, url)  # ${customer.url} placeholders
    return url if len([p for p in url.split("/") if p and UNKNOWN not in p and not p.startswith("{")]) else None


def snake_table(name: str) -> str:
    """The table Spring Boot's naming gives an entity without @Table: LoanApplication -> LOAN_APPLICATION."""
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", "_", name).upper()


def _args_of(annotation: Node) -> dict[str, list[str]]:
    """An annotation's values by key ("value" for the unnamed one), as the string literals each holds; a key whose
    value isn't a string (nativeQuery = true) maps to its text."""
    out: dict[str, list[str]] = {}
    args = annotation.child_by_field_name("arguments")
    for arg in (args.named_children if args is not None else []):
        if arg.type == "element_value_pair":
            value = arg.child_by_field_name("value")
            out[_text(arg.child_by_field_name("key"))] = _strings(value) or [_text(value)]
        else:
            out["value"] = _strings(arg) or [_text(arg)]
    return out


def _named(annotations: list[Node], name: str) -> Node | None:
    return next((a for a in annotations if _text(a.child_by_field_name("name")).split(".")[-1] == name), None)


def _first_type_argument(node: Node) -> str | None:
    """JpaRepository<Loan, Long> -> Loan."""
    m = re.search(r"<\s*([\w.]+)", _text(node))
    return m.group(1).rsplit(".", 1)[-1] if m else None


def _text(node: Node | None) -> str:
    return node.text.decode("utf-8", errors="replace") if node is not None else ""


def _type_name(node: Node | None) -> str:
    """A declared type without generics or array brackets: List<Loan> -> List, com.x.Loan[] -> com.x.Loan."""
    text = re.sub(r"<.*>", "", _text(node))
    return text.replace("[]", "").replace("...", "").strip()


COLLECTIONS = {"List", "ArrayList", "LinkedList", "Set", "HashSet", "TreeSet", "LinkedHashSet", "Collection",
               "Iterable", "Iterator", "ListIterator", "Optional", "Queue", "Deque", "Vector", "Stack",
               "Enumeration", "Map", "HashMap", "TreeMap", "LinkedHashMap", "Hashtable", "SortedSet"}
# methods that hand out an element of the collection they are called on
ELEMENT_GETTERS = {"get", "next", "getFirst", "getLast", "peek", "poll", "pop", "remove", "elementAt",
                   "firstElement", "lastElement", "nextElement", "orElse", "orElseThrow", "orElseGet", "first",
                   "last", "previous"}


def _element(node: Node | None) -> str | None:
    """The element type of a collection type: List<CartItem> -> CartItem, Map<String, Order> -> Order."""
    text = _text(node)
    m = re.fullmatch(r"\s*([\w.]+)\s*<(.*)>\s*", text)
    if not m or m.group(1).rsplit(".", 1)[-1] not in COLLECTIONS:
        return None
    args, depth, cur = [], 0, ""
    for ch in m.group(2):  # split the type arguments at top-level commas
        depth += ch == "<"
        depth -= ch == ">"
        if ch == "," and depth == 0:
            args.append(cur)
            cur = ""
        else:
            cur += ch
    args.append(cur)
    last = re.sub(r"<.*>", "", args[-1]).replace("? extends", "").strip()
    return last or None


def _annotations(modifiers: Node | None) -> list[Node]:
    if modifiers is None:
        return []
    return [c for c in modifiers.named_children if c.type in ("annotation", "marker_annotation")]


def _strings(node: Node | None) -> list[str]:
    """String literals in an annotation value: "/a", {"/a", "/b"}."""
    if node is None:
        return []
    if node.type == "string_literal":
        return [_text(node)[1:-1]]
    out = []
    for c in node.named_children:
        out += _strings(c)
    return out


def _mapping(annotation: Node) -> tuple[list[str], str | None] | None:
    """(paths, HTTP verb) of a Spring mapping annotation, or None if it isn't one."""
    name = _text(annotation.child_by_field_name("name")).split(".")[-1]
    if name not in MAPPINGS:
        return None
    verb = MAPPINGS[name]
    args = annotation.child_by_field_name("arguments")
    paths: list[str] = []
    if args is not None:
        for arg in args.named_children:
            if arg.type == "element_value_pair":
                key = _text(arg.child_by_field_name("key"))
                if key in ("value", "path"):
                    paths += _strings(arg.child_by_field_name("value"))
                elif key == "method":
                    found = re.search(r"\b(GET|POST|PUT|DELETE|PATCH)\b", _text(arg.child_by_field_name("value")))
                    verb = found.group(1) if found else verb
            else:
                paths += _strings(arg)
    return paths or [""], verb


def _join(base: str, path: str) -> str:
    joined = "/" + "/".join(p.strip("/") for p in (base, path) if p.strip("/"))
    return joined


LITERALS = {"string_literal": "String", "text_block": "String", "true": "boolean", "false": "boolean",
            "character_literal": "char", "decimal_integer_literal": "int", "hex_integer_literal": "int",
            "decimal_floating_point_literal": "double"}


def _arg_types(args: Node | None, locals_: dict[str, str], fields: dict[str, str]) -> list[str | None]:
    """What is known of each argument's type (simple name), None where unknown: a literal, a declared variable or
    field, a `new X()`. Lets a call choose between overloads with the same number of parameters."""
    out: list[str | None] = []
    for a in (args.named_children if args is not None else []):
        known = LITERALS.get(a.type)
        if known is None and a.type == "identifier":
            var = _text(a)
            known = locals_.get(var) or fields.get(var)
        elif known is None and a.type == "object_creation_expression":
            known = _type_name(a.child_by_field_name("type"))
        out.append(known.rsplit(".", 1)[-1] if known else None)
    return out


GENERATED = (b"@mbg.generated", b"MyBatis Generator", b"ibatorgenerated", b"abatorgenerated", b"@Generated",
             b"class GeneratedCriteria")  # MyBatis Generator's / Abator's Example classes, with or without comments
ACCESSOR = re.compile(r"(get|set|is)[A-Z]\w*")


SQL_START = re.compile(r"\s*(select|insert|update|delete|merge|with)\s", re.I)


def _literal(n: Node | None, constants: dict[str, str] | None = None, unknown: str = "?") -> str | None:
    """The text of a string literal, a string constant of the file, or of those joined with +, other operands
    standing in as `unknown`."""
    if n is None:
        return None
    if n.type == "string_literal":
        return _text(n)[1:-1]
    if n.type == "identifier" and constants:
        return constants.get(_text(n))
    if n.type == "binary_expression" and _text(n.child_by_field_name("operator")) == "+":
        left = _literal(n.child_by_field_name("left"), constants, unknown)
        right = _literal(n.child_by_field_name("right"), constants, unknown)
        if left is None and right is None:
            return None
        return (left if left is not None else unknown) + (right if right is not None else unknown)
    return None


class _JavaFile:
    def __init__(self, path: str, content: bytes):
        self.path = path
        self.generated = any(marker in content for marker in GENERATED)  # code a generator wrote (MyBatis, Abator)
        self.web: set[str] = set()  # controller / action classes
        self.supers: dict[str, set[str]] = {}  # class -> the simple names of what it extends and implements
        self.constants: dict[str, str] = {}  # string fields with a constant value: view names, SQL, statement ids
        self.elements: dict[str, str] = {}  # collection variables and fields -> their element type
        self.repositories: dict[str, str] = {}  # Spring Data repository interface -> its entity (simple name)
        self.clients: set[str] = set()  # Feign client interfaces: their mappings are calls to another service
        self.consumed: set[int] = set()  # string literals read as a JPA query already (not inline SQL again)
        self.out = ParsedFile()
        self.package = ""
        self.imports: list[str] = []
        self.root = _parser.parse(content).root_node

    def run(self) -> ParsedFile:
        for child in self.root.named_children:
            if child.type == "package_declaration":
                self.package = _text(child.named_children[0]) if child.named_children else ""
            elif child.type == "import_declaration":
                text = _text(child).removeprefix("import").removesuffix(";").strip()
                if not text.startswith("static "):
                    self.imports.append(text.replace(" ", ""))
        for child in self.root.named_children:
            if child.type in TYPE_DECLS:
                self._type(child, None)
        return self.out

    def _type(self, decl: Node, outer: str | None) -> None:
        name = _text(decl.child_by_field_name("name"))
        fqn = f"{outer}.{name}" if outer else (f"{self.package}.{name}" if self.package else name)
        modifiers = next((c for c in decl.children if c.type == "modifiers"), None)
        annotations = _annotations(modifiers)
        bases = [""]
        for a in annotations:
            mapped = _mapping(a)
            if mapped:
                bases = mapped[0]
        extends = [_type_name(t) for t in self._supertypes(decl, "superclass")]
        implements = [_type_name(t) for t in self._supertypes(decl, "super_interfaces")]
        if decl.type == "interface_declaration":  # an interface's `extends` lists interfaces
            implements, extends = [_type_name(t) for t in self._supertypes(decl, "extends_interfaces")], []
        body = decl.child_by_field_name("body")
        fields: dict[str, str] = {}
        injected: list[tuple[str, int]] = []
        entity = self._entity(name, annotations, body)
        repository = None
        if decl.type == "interface_declaration":
            for t in self._supertypes(decl, "extends_interfaces"):
                base = _type_name(t).rsplit(".", 1)[-1]
                if base in SPRING_DATA or (base.endswith("Repository") and "<" in _text(t)):
                    repository = repository or _first_type_argument(t)
        for member in (body.named_children if body is not None else []):
            if member.type == "field_declaration":
                ftype = _type_name(member.child_by_field_name("type"))
                fmods = next((c for c in member.children if c.type == "modifiers"), None)
                inject = any(_text(a.child_by_field_name("name")).split(".")[-1] in INJECT
                             for a in _annotations(fmods))
                element = _element(member.child_by_field_name("type"))
                for declarator in member.children_by_field_name("declarator"):
                    fields[_text(declarator.child_by_field_name("name"))] = ftype
                    if element:
                        self.elements[_text(declarator.child_by_field_name("name"))] = element
                    value = _literal(declarator.child_by_field_name("value"), self.constants)
                    if ftype == "String" and value is not None:
                        self.constants[_text(declarator.child_by_field_name("name"))] = value
                if inject:
                    injected.append((ftype, member.start_point[0] + 1))
        node = self.out.add(ParsedNode(
            TYPE_DECLS[decl.type], fqn, fqn.rsplit(".", 1)[-1] if not outer else f"{outer.rsplit('.', 1)[-1]}.{name}",
            decl.start_point[0] + 1, decl.end_point[0] + 1,
            {"package": self.package, "imports": self.imports, "fields": fields,
             "annotations": [_text(a.child_by_field_name("name")) for a in annotations], "path": self.path,
             "generated": self.generated, **({"entity": entity} if entity else {}),
             **({"repository_entity": repository} if repository else {})}))
        if repository:
            self.repositories[fqn] = repository
            self._crud(node, fqn, repository, decl)
        self.supers[fqn] = {s.rsplit(".", 1)[-1].split("<", 1)[0] for s in [*extends, *implements]}
        names = {_text(a.child_by_field_name("name")).split(".")[-1] for a in annotations}
        feign = _named(annotations, "FeignClient")
        if feign is not None:
            self.clients.add(fqn)
            base = (_args_of(feign).get("path") or [""])[0]
            bases = [_join(base, b) for b in bases] if base else bases
            node_attrs = self.out.nodes[node].attrs
            node_attrs["http_client"] = (_args_of(feign).get("name") or _args_of(feign).get("value") or [""])[0]
        if names & {"Controller", "RestController"} or name.endswith(("Controller", "Action")):
            self.web.add(fqn)  # its methods' returned view names are pages
        for target in extends:
            self.out.refs.append(ParsedRef(node, "extends", target, decl.start_point[0] + 1))
        for target in implements:
            self.out.refs.append(ParsedRef(node, "implements", target, decl.start_point[0] + 1))
        for target, line in injected:
            self.out.refs.append(ParsedRef(node, "injects", target, line))
        for member in (body.named_children if body is not None else []):
            if member.type in ("method_declaration", "constructor_declaration"):
                self._method(member, fqn, node, fields, bases)
            elif member.type in TYPE_DECLS:
                self._type(member, fqn)
            elif member.type == "enum_body_declarations":
                for inner in member.named_children:
                    if inner.type in ("method_declaration", "constructor_declaration"):
                        self._method(inner, fqn, node, fields, bases)

    @staticmethod
    def _entity(name: str, annotations: list[Node], body: Node | None) -> dict | None:
        """An @Entity's name (as JPQL names it), its table, and the other tables it is stored in (secondary, join
        and collection tables)."""
        marker = _named(annotations, "Entity")
        if marker is None:
            return None
        named = (_args_of(marker).get("name") or [""])[0].strip('"') or name
        table_ann = _named(annotations, "Table")
        table = (_args_of(table_ann).get("name") or [""])[0].strip('"\\') if table_ann is not None else ""
        others = []
        secondary = _named(annotations, "SecondaryTable")
        if secondary is not None:
            others += _args_of(secondary).get("name") or []
        for member in (body.named_children if body is not None else []):
            if member.type in ("field_declaration", "method_declaration"):
                mods = next((c for c in member.children if c.type == "modifiers"), None)
                for kind in ("JoinTable", "CollectionTable"):
                    found = _named(_annotations(mods), kind)
                    if found is not None:
                        others += _args_of(found).get("name") or []
        return {"name": named, "table": (table or snake_table(name)).upper(),
                "tables": sorted({t.strip('"').upper() for t in others if t.strip('"')})}

    def _jpa_sql(self, src: int, fqn: str, label: str, op: str, line: int, end: int, reads: set[str],
                 writes: set[str], query: str = "", local_src: bool = True) -> int:
        """A JPA statement: an SQL node reading and writing tables (entities' names where the file can't know the
        table: `jpa` tells the resolver to put the entity's table in)."""
        node = self.out.add(ParsedNode("sql", fqn, label, line, end,
                                       {"op": op, "id": label, "jpa": True, "path": self.path,
                                        **({"sql": query[:2000]} if query else {})}))
        if local_src:
            self.out.refs.append(ParsedRef(src, "executes", fqn, line, {"local": node}))
        for table in sorted(reads):
            self.out.refs.append(ParsedRef(node, "reads", table, line))
        for table in sorted(writes):
            self.out.refs.append(ParsedRef(node, "writes", table, line))
        return node

    def _crud(self, repo_node: int, fqn: str, entity: str, decl: Node) -> None:
        """What a repository inherits: reading its entity (find..., count, exists) and writing it (save, delete):
        the statements its inherited methods run (resolve.py points calls of them here)."""
        short, line, end = fqn.rsplit(".", 1)[-1], decl.start_point[0] + 1, decl.end_point[0] + 1
        table = entity.upper()
        self._jpa_sql(repo_node, f"{fqn}#crud-read", f"{short} (inherited reads)", "select", line, end, {table}, set(),
                      local_src=False)
        self._jpa_sql(repo_node, f"{fqn}#crud-write", f"{short} (inherited writes)", "update", line, end, set(),
                      {table}, local_src=False)

    def _repository_method(self, decl: Node, cls: str, name: str, method_node: int, annotations: list[Node]) -> None:
        """A method a repository interface declares: its @Query (native SQL, or JPQL naming entities), else what
        its name derives (findBy..., deleteBy...); @Modifying makes a query a write."""
        from codebrain.parse_xml import tables
        entity = self.repositories[cls].upper()
        short, line, end = cls.rsplit(".", 1)[-1], decl.start_point[0] + 1, decl.end_point[0] + 1
        query = _named(annotations, "Query")
        modifying = _named(annotations, "Modifying") is not None
        if query is not None:
            args = _args_of(query)
            text = " ".join(" ".join(args.get("value") or args.get("query") or [""]).split())
            native = "true" in " ".join(args.get("nativeQuery") or [])
            read, written = tables(text) if text else ({entity}, set())
            if modifying and not written:
                written = set(read) or {entity}
            op = text.split(None, 1)[0].lower() if text else "select"
            node = self._jpa_sql(method_node, f"{cls}#{name}@{line}", f"{short}.{name} query", op, line, end, read,
                                 written, text)
            if native:
                self.out.nodes[node].attrs["jpa"] = False  # table names as written: not entities
            return
        if CRUD_WRITE.fullmatch(name):
            self._jpa_sql(method_node, f"{cls}#{name}@{line}", f"{short}.{name} query", "delete", line, end,
                          {entity}, {entity})
        else:
            self._jpa_sql(method_node, f"{cls}#{name}@{line}", f"{short}.{name} query", "select", line, end,
                          {entity}, set())

    @staticmethod
    def _supertypes(decl: Node, field_type: str) -> list[Node]:
        for child in decl.children:
            if child.type == field_type:
                types = [c for c in child.named_children if c.type == "type_list"]
                return (types[0].named_children if types else child.named_children)
        return []

    def _method(self, decl: Node, cls: str, cls_node: int, fields: dict[str, str], bases: list[str]) -> None:
        name = "<init>" if decl.type == "constructor_declaration" else _text(decl.child_by_field_name("name"))
        params = decl.child_by_field_name("parameters")
        locals_: dict[str, str] = {}
        arity = 0
        param_types: list[str] = []
        for p in (params.named_children if params is not None else []):
            if p.type in ("formal_parameter", "spread_parameter"):
                arity += 1
                pname = p.child_by_field_name("name")
                if pname is None:  # spread_parameter: type then variable_declarator
                    declarator = next((c for c in p.named_children if c.type == "variable_declarator"), None)
                    pname = declarator.child_by_field_name("name") if declarator is not None else None
                ptype = p.child_by_field_name("type") or next((c for c in p.named_children if c.type.endswith(
                    "type") or c.type == "type_identifier"), None)
                locals_[_text(pname)] = _type_name(ptype)
                if _element(ptype):
                    self.elements[_text(pname)] = _element(ptype)
                param_types.append(_type_name(ptype).rsplit(".", 1)[-1])
        short = cls.rsplit(".", 1)[-1]
        node = self.out.add(ParsedNode("method", f"{cls}#{name}/{arity}", f"{short}.{name}",
                                       decl.start_point[0] + 1, decl.end_point[0] + 1,
                                       {"class": cls, "method": name, "arity": arity, "params": param_types,
                                        "returns": _type_name(decl.child_by_field_name("type")) or None,
                                        "path": self.path, "generated": self.generated,
                                        "accessor": self._accessor(name, decl)}))
        modifiers = next((c for c in decl.children if c.type == "modifiers"), None)
        if cls in self.repositories and decl.type == "method_declaration" and (
                decl.child_by_field_name("body") is None or _named(_annotations(modifiers), "Query") is not None):
            self._repository_method(decl, cls, name, node, _annotations(modifiers))
        web = cls in self.web
        for a in _annotations(modifiers):
            mapped = _mapping(a)
            if not mapped:
                continue
            paths, verb = mapped
            if cls in self.clients:  # a Feign client's method: a call to the service that serves the mapping
                for base in bases:
                    for path in paths:
                        self.out.refs.append(ParsedRef(node, "http_call", _join(base, path), a.start_point[0] + 1,
                                                       {"verb": verb, "client": "feign"}))
                continue
            web = True
            for base in bases:
                for path in paths:
                    url = _join(base, path)
                    endpoint = self.out.add(ParsedNode("endpoint", f"{verb + ' ' if verb else ''}{url}", url,
                                                       a.start_point[0] + 1, a.end_point[0] + 1,
                                                       {"verb": verb, "path": url, "handler": f"{short}.{name}"}))
                    self.out.refs.append(ParsedRef(endpoint, "routes_to", f"{cls}#{name}/{arity}",
                                                   a.start_point[0] + 1, {"local": node}))
        # Code nothing calls but a scheduler or a message broker: entry points, like URLs
        triggers = [(a, TRIGGERS[n]) for a in _annotations(modifiers)
                    if (n := _text(a.child_by_field_name("name")).split(".")[-1]) in TRIGGERS]
        if not triggers and name in ("execute", "executeInternal") and self.supers.get(cls, set()) & QUARTZ:
            triggers = [(decl, "scheduled")]
        for a, trigger in triggers:
            label = _text(a.child_by_field_name("name")).split(".")[-1] if a is not decl else "Quartz"
            job = self.out.add(ParsedNode("job", f"@{label} {short}.{name}", f"{short}.{name}",
                                          a.start_point[0] + 1, a.end_point[0] + 1,
                                          {"trigger": trigger, "annotation": label, "handler": f"{short}.{name}"}))
            self.out.refs.append(ParsedRef(job, "routes_to", f"{cls}#{name}/{arity}", a.start_point[0] + 1,
                                           {"local": node}))
        body = decl.child_by_field_name("body")
        if body is not None:
            self._calls(body, node, locals_, fields, web, f"{short}.{name}")

    def _http_call(self, name: str, args: Node | None, attrs: dict, src: int, line: int) -> bool:
        """restTemplate.getForObject("/customers/{id}", ...), restClient.get().uri(base + "/customers/" + id), a
        WebClient alike: a call to another service's endpoint, by its path (resolved against the other repositories'
        endpoints when asked, links.py). Whether the call was one."""
        first = args.named_children[0] if args is not None and args.named_children else None
        verb = None
        if name in REST_TEMPLATE and attrs.get("recv_type", "").rsplit(".", 1)[-1] in REST_TEMPLATES:
            verb = REST_TEMPLATE[name]
            if verb is None:
                found = re.search(r"HttpMethod\.(GET|POST|PUT|DELETE|PATCH)\b", _text(args))
                verb = found.group(1) if found else None
        elif name == "uri" and attrs.get("recv") == "call":
            inner = attrs["inner"]
            verb = CHAINED_VERBS.get(inner.get("name", ""))
            if verb is None and inner.get("name") != "method":
                return False
        else:
            return False
        path = http_path(_literal(first, self.constants, UNKNOWN))
        if path is None:
            return False
        self.consumed.add(first.start_byte)
        self.out.refs.append(ParsedRef(src, "http_call", path, line, {"verb": verb}))
        return True

    @staticmethod
    def _accessor(name: str, decl: Node) -> bool:
        """A getter or setter: get/set/is with at most one statement."""
        body = decl.child_by_field_name("body")
        return bool(ACCESSOR.fullmatch(name)) and body is not None and len(body.named_children) <= 1

    def _calls(self, body: Node, src: int, locals_: dict[str, str], fields: dict[str, str], web: bool = False,
               label: str = "") -> None:
        stack: list[tuple[Node, str]] = [(body, "")]
        while stack:
            n, parent = stack.pop()
            if n.type == "local_variable_declaration":
                vtype = _type_name(n.child_by_field_name("type"))
                element = _element(n.child_by_field_name("type"))
                for declarator in n.children_by_field_name("declarator"):
                    locals_[_text(declarator.child_by_field_name("name"))] = vtype
                    if element:
                        self.elements[_text(declarator.child_by_field_name("name"))] = element
            elif n.type == "enhanced_for_statement":  # for (CartItem item : items)
                vtype = _type_name(n.child_by_field_name("type"))
                if vtype in ("var", ""):  # for (var item : items): the collection's element type
                    vtype = self.elements.get(_text(n.child_by_field_name("value")), "")
                if vtype:
                    locals_[_text(n.child_by_field_name("name"))] = vtype
            elif n.type == "catch_formal_parameter":
                types = [c for c in n.named_children if c.type == "catch_type"]
                name = n.child_by_field_name("name")
                if types and name is not None:
                    locals_[_text(name)] = _type_name(types[0].named_children[0] if types[0].named_children
                                                      else types[0])
            elif n.type == "formal_parameter" and parent == "formal_parameters":  # (CartItem c) -> ...
                locals_[_text(n.child_by_field_name("name"))] = _type_name(n.child_by_field_name("type"))
            elif n.type == "method_invocation":
                self._call(n, src, locals_, fields)
            elif n.type == "object_creation_expression":
                created = _type_name(n.child_by_field_name("type"))
                args = n.child_by_field_name("arguments")
                self.out.refs.append(ParsedRef(src, "call", "<init>", n.start_point[0] + 1,
                                               {"recv": "type", "recv_type": created,
                                                "arity": len(args.named_children) if args is not None else 0,
                                                "args": _arg_types(args, locals_, fields)}))
                view = _literal(args.named_children[0], self.constants) \
                    if args is not None and args.named_children else None
                if web and created.rsplit(".", 1)[-1] == "ModelAndView" and view:
                    self._view(src, view, n)
            elif n.type == "return_statement" and web and n.named_children \
                    and _literal(n.named_children[0], self.constants):
                self._view(src, _literal(n.named_children[0], self.constants), n)
            elif n.type in ("string_literal", "binary_expression", "identifier") and parent != "concat" \
                    and parent != "return_statement" and n.start_byte not in self.consumed:
                sql = _literal(n, self.constants)
                if sql and SQL_START.match(sql):
                    self._inline_sql(src, sql, n, label)
            kind = "concat" if n.type == "binary_expression" and _text(n.child_by_field_name("operator")) == "+" \
                else n.type
            stack.extend((c, kind) for c in reversed(n.named_children))

    def _view(self, src: int, name: str, at: Node) -> None:
        """A view a controller returns: a page, or a redirect/forward to another URL."""
        line = at.start_point[0] + 1
        if name.startswith(("redirect:", "forward:")):
            url = name.split(":", 1)[1].split("?")[0]
            if url:
                self.out.refs.append(ParsedRef(src, "links_to", url if url.startswith("/") else "/" + url, line))
        elif name and " " not in name:
            self.out.refs.append(ParsedRef(src, "renders", name, line))

    def _inline_sql(self, src: int, sql: str, at: Node, label: str) -> None:
        """SQL written in Java (JdbcTemplate, a PreparedStatement): a statement of its own, run by the method."""
        from codebrain.parse_xml import tables
        line = at.start_point[0] + 1
        text = " ".join(sql.split())
        read, written = tables(text)
        op = text.split(None, 1)[0].lower()
        node = self.out.add(ParsedNode("sql", f"{self.out.nodes[src].fqn}@{line}", f"{label} SQL:{line}", line,
                                       at.end_point[0] + 1, {"op": op, "id": f"{label}:{line}", "inline": True,
                                                             "path": self.path, "sql": text[:2000]}))
        self.out.refs.append(ParsedRef(src, "executes", text[:200], line, {"local": node}))
        for table in sorted(read):
            self.out.refs.append(ParsedRef(node, "reads", table, line))
        for table in sorted(written):
            self.out.refs.append(ParsedRef(node, "writes", table, line))

    def _receiver(self, obj: Node | None, locals_: dict[str, str], fields: dict[str, str], depth: int = 0) -> dict:
        """What is known of the object a method is called on: itself, its superclass, a declared type, or another
        call whose return type it is (a.getB().getC(), example.createCriteria().andIdIn(ids))."""
        while obj is not None and obj.type == "parenthesized_expression" and obj.named_children:
            obj = obj.named_children[0]
        if obj is None or obj.type == "this":
            return {"recv": "self"}
        if obj.type == "super":
            return {"recv": "super"}
        if obj.type == "identifier":
            var = _text(obj)
            if var in locals_:
                return {"recv": "type", "recv_type": locals_[var]}
            if var in fields:
                return {"recv": "type", "recv_type": fields[var], "field": var}
            if var[:1].isupper():  # a static call: Util.ok()
                return {"recv": "type", "recv_type": var}
            return {"recv": "unknown"}
        if obj.type == "field_access" and _text(obj.child_by_field_name("object")) == "this":
            field = _text(obj.child_by_field_name("field"))
            return ({"recv": "type", "recv_type": fields[field], "field": field} if field in fields
                    else {"recv": "unknown"})
        if obj.type in ("scoped_identifier", "field_access") and _text(obj)[:1].islower() and \
                _text(obj).split(".")[-1][:1].isupper():  # com.acme.Util.ok()
            return {"recv": "type", "recv_type": _text(obj)}
        if obj.type in ("object_creation_expression", "cast_expression"):  # new X().foo(), ((X) y).foo()
            return {"recv": "type", "recv_type": _type_name(obj.child_by_field_name("type"))}
        if obj.type == "method_invocation" and _text(obj.child_by_field_name("name")) in ELEMENT_GETTERS:
            inner = obj.child_by_field_name("object")  # items.get(0).getItem(): an element of the collection
            if inner is not None and inner.type == "identifier" and _text(inner) in self.elements:
                return {"recv": "type", "recv_type": self.elements[_text(inner)]}
        if obj.type == "method_invocation" and depth < 6:
            args = obj.child_by_field_name("arguments")
            inner = {"name": _text(obj.child_by_field_name("name")),
                     "arity": len(args.named_children) if args is not None else 0,
                     "args": _arg_types(args, locals_, fields),
                     **self._receiver(obj.child_by_field_name("object"), locals_, fields, depth + 1)}
            return {"recv": "call", "inner": inner}
        return {"recv": "unknown"}

    def _call(self, n: Node, src: int, locals_: dict[str, str], fields: dict[str, str]) -> None:
        name = _text(n.child_by_field_name("name"))
        args = n.child_by_field_name("arguments")
        arity = len(args.named_children) if args is not None else 0
        line = n.start_point[0] + 1
        attrs: dict = {"arity": arity, "args": _arg_types(args, locals_, fields),
                       **self._receiver(n.child_by_field_name("object"), locals_, fields)}
        statement = _literal(args.named_children[0], self.constants) if args is not None and args.named_children \
            else None
        if self._http_call(name, args, attrs, src, line):  # before iBatis: RestTemplate has a delete(...) too
            return
        if name in SQL_BY_ID and statement and not SQL_START.match(statement):
            self.out.refs.append(ParsedRef(src, "sql_call", statement, line, attrs))
            return
        if attrs.get("recv_type", "").rsplit(".", 1)[-1] == "EntityManager" and self._entity_manager(
                n, name, src, args, locals_, fields, line):
            return
        if name in ("getMethod", "getDeclaredMethod") and args is not None and args.named_children \
                and args.named_children[0].type == "string_literal":  # a method looked up by its name
            self.out.refs.append(ParsedRef(src, "reflect", _text(args.named_children[0])[1:-1], line))
            return
        self.out.refs.append(ParsedRef(src, "call", name, line, attrs))


    def _entity_manager(self, n: Node, name: str, src: int, args: Node | None, locals_: dict[str, str],
                 fields: dict[str, str], line: int) -> bool:
        """entityManager.persist / merge / remove (writes), find / getReference (reads), createQuery (JPQL) and
        createNativeQuery (SQL): statements the method runs. Whether the call was one."""
        from codebrain.parse_xml import tables
        method = self.out.nodes[src]
        label = f"{method.name} {name}:{line}"
        if name in EM_QUERY:
            query = _literal(args.named_children[0], self.constants) if args is not None and args.named_children else None
            if not query:
                return False
            self.consumed.add(args.named_children[0].start_byte)
            text = " ".join(query.split())
            read, written = tables(text)
            node = self._jpa_sql(src, f"{method.fqn}@{line}", label, text.split(None, 1)[0].lower(), line,
                                 n.end_point[0] + 1, read, written, text)
            if EM_QUERY[name]:
                self.out.nodes[node].attrs["jpa"] = False
            return True
        if name not in EM_WRITE | EM_READ:
            return False
        entity = _em_entity(args, locals_, fields)
        if not entity:
            return False
        write = name in EM_WRITE
        self._jpa_sql(src, f"{method.fqn}@{line}", label, "update" if write else "select", line, n.end_point[0] + 1,
                      set() if write else {entity.upper()}, {entity.upper()} if write else set())
        return True

def _em_entity(args: Node | None, locals_: dict[str, str], fields: dict[str, str]) -> str | None:
    """The entity an EntityManager call is about: find(Loan.class, id), persist(loan)."""
    if args is None or not args.named_children:
        return None
    first = args.named_children[0]
    if first.type == "class_literal":
        return _type_name(first.named_children[0] if first.named_children else None).rsplit(".", 1)[-1] or None
    known = _arg_types(args, locals_, fields)[0]
    return known if known and known not in LITERALS.values() else None


def parse_java(path: str, content: bytes) -> ParsedFile:
    return _JavaFile(path, content).run()
