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


class _JavaFile:
    def __init__(self, path: str, content: bytes):
        self.path = path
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
                for declarator in member.children_by_field_name("declarator"):
                    fields[_text(declarator.child_by_field_name("name"))] = ftype
                if inject:
                    injected.append((ftype, member.start_point[0] + 1))
        node = self.out.add(ParsedNode(
            TYPE_DECLS[decl.type], fqn, fqn.rsplit(".", 1)[-1] if not outer else f"{outer.rsplit('.', 1)[-1]}.{name}",
            decl.start_point[0] + 1, decl.end_point[0] + 1,
            {"package": self.package, "imports": self.imports, "fields": fields,
             "annotations": [_text(a.child_by_field_name("name")) for a in annotations], "path": self.path}))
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
        short = cls.rsplit(".", 1)[-1]
        node = self.out.add(ParsedNode("method", f"{cls}#{name}/{arity}", f"{short}.{name}",
                                       decl.start_point[0] + 1, decl.end_point[0] + 1,
                                       {"class": cls, "method": name, "arity": arity, "path": self.path}))
        modifiers = next((c for c in decl.children if c.type == "modifiers"), None)
        for a in _annotations(modifiers):
            mapped = _mapping(a)
            if not mapped:
                continue
            paths, verb = mapped
            for base in bases:
                for path in paths:
                    url = _join(base, path)
                    endpoint = self.out.add(ParsedNode("endpoint", f"{verb + ' ' if verb else ''}{url}", url,
                                                       a.start_point[0] + 1, a.end_point[0] + 1,
                                                       {"verb": verb, "path": url, "handler": f"{short}.{name}"}))
                    self.out.refs.append(ParsedRef(endpoint, "routes_to", f"{cls}#{name}/{arity}",
                                                   a.start_point[0] + 1, {"local": node}))
        body = decl.child_by_field_name("body")
        if body is not None:
            self._calls(body, node, locals_, fields)

    def _calls(self, body: Node, src: int, locals_: dict[str, str], fields: dict[str, str]) -> None:
        stack = [body]
        while stack:
            n = stack.pop()
            if n.type == "local_variable_declaration":
                vtype = _type_name(n.child_by_field_name("type"))
                for declarator in n.children_by_field_name("declarator"):
                    locals_[_text(declarator.child_by_field_name("name"))] = vtype
            elif n.type == "method_invocation":
                self._call(n, src, locals_, fields)
            elif n.type == "object_creation_expression":
                created = _type_name(n.child_by_field_name("type"))
                args = n.child_by_field_name("arguments")
                self.out.refs.append(ParsedRef(src, "call", "<init>", n.start_point[0] + 1,
                                               {"recv": "type", "recv_type": created,
                                                "arity": len(args.named_children) if args is not None else 0}))
            stack.extend(reversed(n.named_children))

    def _call(self, n: Node, src: int, locals_: dict[str, str], fields: dict[str, str]) -> None:
        name = _text(n.child_by_field_name("name"))
        obj = n.child_by_field_name("object")
        args = n.child_by_field_name("arguments")
        arity = len(args.named_children) if args is not None else 0
        line = n.start_point[0] + 1
        attrs: dict = {"arity": arity}
        if obj is None or obj.type == "this":
            attrs["recv"] = "self"
        elif obj.type == "super":
            attrs["recv"] = "super"
        elif obj.type == "identifier":
            var = _text(obj)
            if var in locals_:
                attrs.update(recv="type", recv_type=locals_[var])
            elif var in fields:
                attrs.update(recv="type", recv_type=fields[var])
            elif var[:1].isupper():  # a static call: Util.ok()
                attrs.update(recv="type", recv_type=var)
            else:
                attrs["recv"] = "unknown"
        elif obj.type == "field_access" and _text(obj.child_by_field_name("object")) == "this":
            field = _text(obj.child_by_field_name("field"))
            attrs.update(recv="type", recv_type=fields[field]) if field in fields else attrs.update(recv="unknown")
        elif obj.type in ("scoped_identifier", "field_access") and _text(obj)[:1].islower() and \
                _text(obj).split(".")[-1][:1].isupper():  # com.acme.Util.ok()
            attrs.update(recv="type", recv_type=_text(obj))
        else:
            attrs["recv"] = "unknown"
        if name in SQL_BY_ID and args is not None and args.named_children \
                and args.named_children[0].type == "string_literal":
            self.out.refs.append(ParsedRef(src, "sql_call", _text(args.named_children[0])[1:-1], line, attrs))
            return
        self.out.refs.append(ParsedRef(src, "call", name, line, attrs))


def parse_java(path: str, content: bytes) -> ParsedFile:
    return _JavaFile(path, content).run()
