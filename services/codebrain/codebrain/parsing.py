"""What parsing one file gives: the things it defines (nodes) and the references it makes (refs), each ref naming
its source node by its position in the nodes list. Which parser reads a file depends on its path and content."""

from dataclasses import dataclass, field

# Raised whenever a parser changes what it extracts: files parsed by an older version are parsed again on the next
# index or sync, so improvements reach the graph without a rebuild.
PARSER_VERSION = "11"  # 10: scheduled jobs and message listeners as entry points (kind "job"); 11: JPA, HTTP calls


@dataclass
class ParsedNode:
    kind: str
    fqn: str
    name: str
    start_line: int | None = None
    end_line: int | None = None
    attrs: dict = field(default_factory=dict)


@dataclass
class ParsedRef:
    src: int  # index of the node in ParsedFile.nodes
    kind: str
    target: str
    line: int | None = None
    attrs: dict = field(default_factory=dict)


@dataclass
class ParsedFile:
    nodes: list[ParsedNode] = field(default_factory=list)
    refs: list[ParsedRef] = field(default_factory=list)

    def add(self, node: ParsedNode) -> int:
        self.nodes.append(node)
        return len(self.nodes) - 1


def language(path: str, head: bytes) -> str | None:
    """Which parser reads the file (None: not indexed). `head`: the start of its content."""
    lower = path.lower()
    if lower.endswith(".java"):
        return "java"
    if lower.endswith((".jsp", ".jspf", ".tag")):
        return "jsp"
    if lower.endswith("pom.xml"):
        return "maven"
    if lower.endswith(".xml"):
        if b"<mapper" in head:
            return "mybatis"
        if b"<sqlMap" in head:
            return "ibatis"
        if b"<struts-config" in head:
            return "struts"
        if b"<beans" in head:
            return "spring"
    return None


def parse(lang: str, path: str, content: bytes) -> ParsedFile:
    if lang == "java":
        from codebrain.parse_java import parse_java
        return parse_java(path, content)
    from codebrain import parse_xml
    return {"mybatis": parse_xml.parse_mapper, "ibatis": parse_xml.parse_mapper, "struts": parse_xml.parse_struts,
            "spring": parse_xml.parse_spring, "jsp": parse_xml.parse_jsp, "maven": parse_xml.parse_pom}[lang](path,
                                                                                                           content)
