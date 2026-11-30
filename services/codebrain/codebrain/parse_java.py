"""Java, with tree-sitter: types, their fields and methods, Spring request mappings (endpoints), and the calls
each method makes with what is known about the receiver (a field's, parameter's or local's declared type), so
calls can be resolved across files later (resolve.py). Calls that run an iBatis statement by name
(sqlMapClient.queryForObject("Loan.getLoan", ...)) are kept as SQL references."""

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


def _literal(n: Node | None, constants: dict[str, str] | None = None) -> str | None:
    """The text of a string literal, a string constant of the file, or of those joined with +, other operands
    standing in as ?."""
    if n is None:
        return None
    if n.type == "string_literal":
        return _text(n)[1:-1]
    if n.type == "identifier" and constants:
        return constants.get(_text(n))
    if n.type == "binary_expression" and _text(n.child_by_field_name("operator")) == "+":
        left = _literal(n.child_by_field_name("left"), constants)
        right = _literal(n.child_by_field_name("right"), constants)
        if left is None and right is None:
            return None
        return (left if left is not None else "?") + (right if right is not None else "?")
    return None


class _JavaFile:
    def __init__(self, path: str, content: bytes):
        self.path = path
        self.generated = any(marker in content for marker in GENERATED)  # code a generator wrote (MyBatis, Abator)
        self.web: set[str] = set()  # controller / action classes
        self.supers: dict[str, set[str]] = {}  # class -> the simple names of what it extends and implements
        self.constants: dict[str, str] = {}  # string fields with a constant value: view names, SQL, statement ids
        self.elements: dict[str, str] = {}  # collection variables and fields -> their element type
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
             "generated": self.generated}))
        self.supers[fqn] = {s.rsplit(".", 1)[-1].split("<", 1)[0] for s in [*extends, *implements]}
        names = {_text(a.child_by_field_name("name")).split(".")[-1] for a in annotations}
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
        web = cls in self.web
        for a in _annotations(modifiers):
            mapped = _mapping(a)
            if not mapped:
                continue
            web = True
            paths, verb = mapped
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
                    and parent != "return_statement":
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
        if name in SQL_BY_ID and statement and not SQL_START.match(statement):
            self.out.refs.append(ParsedRef(src, "sql_call", statement, line, attrs))
            return
        if name in ("getMethod", "getDeclaredMethod") and args is not None and args.named_children \
                and args.named_children[0].type == "string_literal":  # a method looked up by its name
            self.out.refs.append(ParsedRef(src, "reflect", _text(args.named_children[0])[1:-1], line))
            return
        self.out.refs.append(ParsedRef(src, "call", name, line, attrs))


def parse_java(path: str, content: bytes) -> ParsedFile:
    return _JavaFile(path, content).run()
