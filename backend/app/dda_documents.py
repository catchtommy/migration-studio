"""The Modulith design's audit documents (DDA): what changes in the monolith, written for review and audit before any
code is built. Three documents, each with the sections regulation asks for (checked, as `## ` headings):

- Monolith-DDA.md: the feature's END state, the toggle at `service`: every API the monolith calls, end to end from the
  monolith to the microservice, with a sequence diagram per operation the monolith calls.
- Passthrough-DDA.md: the temporary REST endpoints the monolith provides to the microservice for domains not migrated
  yet (the facade endpoints over each contract's integration entry point), one per such contract.
- Wrapper-DDA.md: the monolith's REST endpoint with the microservice's own contract, over the module in monolith, so a
  canary deployment can send part of the traffic to each.

Each also carries the code-level view an architect or lead reviews: "## Code changes", a table with one row per class
of the monolith that changes (file, class, member, change, current, target, why), and "## Target design (code)", the
target shape of the new and changed types as code sketches.

The checks make sure the sections are there, that nothing the design defines is left out of them, and that the code
changes table is complete and names files that exist (for a class it modifies or deletes); what they say is for the
reviewer."""

import re
from pathlib import Path

import yaml

from app.contracts_store import DOMAIN_OPENAPI_FILE, LINKED_CONTRACTS_FILE, ORCHESTRATOR_OPENAPI_FILE

DESIGN_DOC = "domain-design.md"
MONOLITH_DDA, PASSTHROUGH_DDA, WRAPPER_DDA = "Monolith-DDA.md", "Passthrough-DDA.md", "Wrapper-DDA.md"
FILES = (MONOLITH_DDA, PASSTHROUGH_DDA, WRAPPER_DDA)

CODE_CHANGES, TARGET_DESIGN = "Code changes", "Target design (code)"
_COMMON = ("Overview", "Impacted areas of the monolith", "Proposed implementation in the monolith", CODE_CHANGES,
           TARGET_DESIGN, "Tables involved", "Error handling", "Flows", "Risks", "Testing in the monolith")
SECTIONS: dict[str, tuple[str, ...]] = {
    MONOLITH_DDA: ("Overview", "Impacted areas of the monolith", "Entry points to update",
                   "Proposed implementation in the monolith", CODE_CHANGES, TARGET_DESIGN,
                   "Proposed changes in the microservice", "Tables involved",
                   "Error handling", "Toggle", "Routing", "End-state flows", "Risks", "Testing in the monolith"),
    PASSTHROUGH_DDA: _COMMON,
    WRAPPER_DDA: _COMMON,
}
HTTP_METHODS = ("get", "put", "post", "delete", "patch", "head", "options")
_HEADING = re.compile(r"^(#{2,6})[ \t]+(?:\d+(?:\.\d+)*[.)]?[ \t]+)?(.+?)[ \t]*#*[ \t]*$", re.MULTILINE)
_FENCE = re.compile(r"^[ \t]*(```+|~~~+)[ \t]*([\w+-]*)", re.MULTILINE)
_SEQUENCE = re.compile(r"```mermaid\s*\n\s*sequenceDiagram\b")
CHANGE_COLUMNS = ("File", "Class", "Member", "Change", "Current", "Target", "Why")
# Header names a column may also go by (lower case, by prefix).
_COLUMN_NAMES = {"File": ("file", "path"), "Class": ("class", "type"), "Member": ("member", "method"),
                 "Change": ("change",), "Current": ("current", "today"), "Target": ("target",),
                 "Why": ("why", "reason", "design ref")}
CHANGE_KINDS = ("new", "modify", "delete", "config")
# A Java class in an entry point cell: `Class.method` (not a file extension), a fully qualified name's class, or the
# whole cell `Class` in backticks; else its JSP or URL.
_EXTENSIONS = r"(?:jspx?|do|action|html?|xhtml|xml|js|java|faces|jsf)\b"
_CLASS_METHOD = re.compile(rf"(?<![\w$])([A-Z][\w$]*)[.#](?!{_EXTENSIONS})[a-z_$][\w$]*")
_QUALIFIED = re.compile(r"(?<![\w$])(?:[a-z_][\w]*\.)+([A-Z][\w$]*)\b")
_BARE_CLASS = re.compile(r"^`([A-Z][\w$]*)`$")
_PAGE = re.compile(rf"(/[^\s`()|,;]+|[^\s`()|,;/]+\.{_EXTENSIONS})")
_CLASS_NAME = re.compile(r"(?<![\w$])([A-Z][a-z0-9_$]*[A-Z][\w$]*|[A-Z][\w$]*(?=[.#][a-z]))")


def operations(spec: Path) -> list[str]:
    """An OpenAPI document's operations, each by its operationId (else `METHOD path`). [] when it can't be read."""
    try:
        data = yaml.safe_load(spec.read_text(encoding="utf-8")) if spec.is_file() else None
    except (OSError, yaml.YAMLError):
        return []
    paths = data.get("paths") if isinstance(data, dict) else None
    out = []
    for path, item in (paths or {}).items() if isinstance(paths, dict) else []:
        for method, op in (item or {}).items() if isinstance(item, dict) else []:
            if method.lower() in HTTP_METHODS:
                op_id = op.get("operationId") if isinstance(op, dict) else None
                out.append(str(op_id) if op_id else f"{method.upper()} {path}")
    return out


def passthrough_contracts(output_dir: Path) -> list[str]:
    """The keys of the contracts the monolith serves as temporary REST endpoints: an `api` contract of a linked domain
    with a temporary binding (its domain isn't migrated yet)."""
    f = output_dir / LINKED_CONTRACTS_FILE
    try:
        data = yaml.safe_load(f.read_text(encoding="utf-8")) if f.is_file() else None
    except (OSError, yaml.YAMLError):
        return []
    items = data.get("contracts") if isinstance(data, dict) else None
    return [str(c["key"]) for c in items if isinstance(c, dict) and c.get("key") and c.get("kind") == "api"
            and c.get("binding") and not c.get("reuse")] if isinstance(items, list) else []


def canary_api(output_dir: Path) -> tuple[str, list[str]]:
    """The API the monolith calls and the canary splits: the orchestrator's when the design has one, else the
    domain's. (file name, its operations)"""
    orchestrator = operations(output_dir / ORCHESTRATOR_OPENAPI_FILE)
    if orchestrator:
        return ORCHESTRATOR_OPENAPI_FILE, orchestrator
    return DOMAIN_OPENAPI_FILE, operations(output_dir / DOMAIN_OPENAPI_FILE)


def _unfenced(text: str) -> str:
    """The text with every fenced code block's lines blanked (same length, so offsets still match): a `## ` comment
    inside a code block is not a heading."""
    out, fence = [], None
    for line in text.splitlines(keepends=True):
        m = _FENCE.match(line)
        if fence is None and m:
            fence = m.group(1)
            out.append(re.sub(r"[^\n]", " ", line))
        elif fence is not None:
            if line.strip().startswith(fence[0] * len(fence)) and not line.strip().strip(fence[0]):
                fence = None
            out.append(re.sub(r"[^\n]", " ", line))
        else:
            out.append(line)
    return "".join(out)


def _norm(title: str) -> str:
    return re.sub(r"[`*_:]", "", title).strip().lower()


def _section_span(text: str, title: str, level: int | None = None) -> tuple[int, int] | None:
    """Where the body of the section `title` is: its exact title before one that only starts with it, and a `## `
    heading before a deeper one (`level`: that level only). Up to the next heading of the same or a higher level.
    Headings inside code blocks don't count."""
    plain, want = _unfenced(text), title.lower()
    found = [(len(m.group(1)), _norm(m.group(2)), m) for m in _HEADING.finditer(plain)]
    found = [f for f in found if (level is None or f[0] == level) and f[1].startswith(want)]
    if not found:
        return None
    _, _, m = min(found, key=lambda f: (f[1] != want, f[0], f[2].start()))
    depth = len(m.group(1))
    end = re.compile(rf"^#{{1,{depth}}}[ \t]", re.MULTILINE).search(plain, m.end())
    return m.end(), end.start() if end else len(text)


def _section(text: str, title: str) -> str:
    """The body of the section `title` ("" when there is none: see _section_span)."""
    span = _section_span(text, title)
    return text[span[0]:span[1]] if span else ""


def _missing_sections(name: str, text: str, sections: tuple[str, ...]) -> list[str]:
    missing = [s for s in sections if _section_span(text, s, level=2) is None]
    return [f"{name}: missing the section{'s' if len(missing) > 1 else ''} "
            + ", ".join(f'"## {s}"' for s in missing)] if missing else []


def _not_named(name: str, text: str, items: list[str], what: str) -> list[str]:
    absent = [i for i in items if i not in text]
    return [f"{name}: {what} not documented: {', '.join(absent[:10])}" + (" …" if len(absent) > 10 else "")] \
        if absent else []


_SEPARATOR = re.compile(r"^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$")


def _cells(line: str) -> list[str]:
    """A table row's cells: split on unescaped pipes, `\\|` unescaped, bold, backticks and links' brackets dropped."""
    line = line.strip()
    line = line[1:] if line.startswith("|") else line
    line = line[:-1] if line.endswith("|") and not line.endswith("\\|") else line
    cells = re.split(r"(?<!\\)\|", line)
    return [re.sub(r"\[([^\]]*)\]\(([^)]*)\)", r"\2", c.replace("\\|", "|")).replace("**", "").replace("`", "").strip()
            for c in cells]


def tables(text: str) -> list[list[dict[str, str]]]:
    """Every markdown table in the text outside code blocks, each as its rows by header (lower case). A table is a
    header line, a `---` separator, then the lines with a pipe that follow (with or without the outer pipes)."""
    lines = _unfenced(text).splitlines()
    out, i = [], 0
    while i < len(lines) - 1:
        if "|" in lines[i] and _SEPARATOR.match(lines[i + 1]) and "-" in lines[i + 1]:
            header = [c.lower() for c in _cells(lines[i])]
            rows, i = [], i + 2
            while i < len(lines) and lines[i].strip() and re.search(r"(?<!\\)\|", lines[i]):
                cells = _cells(lines[i])
                rows.append(dict(zip(header, cells + [""] * len(header))))
                i += 1
            out.append(rows)
        else:
            i += 1
    return out


def _column(header: list[str], names: tuple[str, ...]) -> str | None:
    return next((h for h in header if h.startswith(names)), None)


def _changes_table(text: str) -> tuple[list[dict[str, str]], list[str]]:
    """The "## Code changes" table: its rows by CHANGE_COLUMNS, and the columns it lacks. The first table of the
    section with a File and a Change column; ([], []) when there is none."""
    for rows in tables(_section(text, CODE_CHANGES)):
        header = list(rows[0]) if rows else []
        if not header or not _column(header, _COLUMN_NAMES["File"]) or not _column(header, _COLUMN_NAMES["Change"]):
            continue
        cols = {c: _column(header, names) for c, names in _COLUMN_NAMES.items()}
        lacking = [c for c, h in cols.items() if h is None]
        return [{c: (r.get(h, "") if h else "") for c, h in cols.items()} for r in rows], lacking
    return [], []


def change_rows(text: str) -> list[dict[str, str]]:
    """The rows of the "## Code changes" table, by CHANGE_COLUMNS (columns found by header name, in any order)."""
    return _changes_table(text)[0]


def _file_path(cell: str) -> tuple[str, bool]:
    """A File cell's path from the repository root (no `./`, leading `/`, `:line` or `#anchor`), and whether it
    names more than one file."""
    parts = [p for p in re.split(r"[,;]\s*|\s+and\s+|<br\s*/?>", cell) if p.strip()]
    first = parts[0].strip().split()[0] if parts else ""
    first = re.split(r"[:#]", first, maxsplit=1)[0].rstrip(".,;)")
    while first.startswith("./"):
        first = first[2:]
    return first.lstrip("/"), len(parts) > 1


def _code_change_problems(name: str, text: str, monolith: Path | None) -> list[str]:
    """The code changes table: present, with its columns and at least one row; every row complete, of one kind and
    one file; the file of a class it modifies or deletes in the monolith, a new one's not (when the checkout is at
    hand); a configuration file it edits with what it holds today."""
    if _section_span(text, CODE_CHANGES, level=2) is None:
        return []  # reported as a missing section already
    rows, lacking = _changes_table(text)
    head = f"`| {' | '.join(CHANGE_COLUMNS)} |`"
    if not rows:
        return [f'{name}: "## {CODE_CHANGES}" has no table: give one row per class or file of the monolith that '
                f"changes, as {head}"]
    out = [f'{name}: "## {CODE_CHANGES}" table has no column {", ".join(lacking)}: use {head}'] if lacking else []
    for i, r in enumerate(rows, 1):
        path, several = _file_path(r["File"])
        where = f"{name}: \"## {CODE_CHANGES}\" row {i} ({r['Class'] or path or '?'})"
        kind = r["Change"].lower().strip()
        if kind not in CHANGE_KINDS:
            out.append(f"{where}: Change is \"{r['Change']}\", not one of {', '.join(CHANGE_KINDS)} (one kind per row: "
                       "a class that is modified and configured gets a row for each)")
            continue
        if several:
            out.append(f"{where}: one file per row: give {r['File']} a row each")
        found = monolith is not None and bool(path) and (monolith / path).is_file()
        needed = ["File", "Target", "Why"] + ([] if kind == "config" else ["Class"])
        empty = [c for c in needed if not r[c].strip(" -") and not (c == "Target" and kind == "delete")]
        if (kind in ("modify", "delete") or (kind == "config" and found)) and not r["Current"].strip(" -"):
            empty.append("Current")
        if empty:
            out.append(f"{where}: empty {', '.join(empty)}")
        if monolith is None or not path:
            continue
        if kind in ("modify", "delete") and not found:
            out.append(f"{where}: {path} is not in the monolith: give the path of the existing file from the "
                       "repository root, or mark it new if a later step creates it")
        elif kind == "new" and (monolith / path).is_dir():
            out.append(f"{where}: {path} is a folder: give the new file's path")
        elif kind == "new" and found:
            out.append(f"{where}: {path} already exists in the monolith: mark it modify, with what it does today")
    return out


def _fence_languages(text: str) -> list[str]:
    """The language of each fenced code block ("" without one), by its opening fence only."""
    out, fence = [], None
    for line in text.splitlines():
        m = _FENCE.match(line)
        if fence is None and m:
            fence = m.group(1)
            out.append(m.group(2).lower())
        elif fence is not None and line.strip() and not line.strip().strip(fence[0]) \
                and line.strip().startswith(fence):
            fence = None
    return out


def _target_design_problems(name: str, text: str) -> list[str]:
    span = _section_span(text, TARGET_DESIGN, level=2)
    if span is None:
        return []  # reported as a missing section already
    body = text[span[0]:span[1]]
    if not any(lang != "mermaid" for lang in _fence_languages(body)):
        return [f'{name}: "## {TARGET_DESIGN}" has no code sketch: give the target signatures of the new and changed '
                "types (interfaces, classes, annotations, bean wiring) as fenced code blocks, e.g. ```java"]
    return []


def _code_problems(name: str, text: str, monolith: Path | None) -> list[str]:
    return _code_change_problems(name, text, monolith) + _target_design_problems(name, text)


def entry_point_name(cell: str) -> tuple[str, str]:
    """An entry point cell's (class, name to look for): its Java class (from `Class.method`, a qualified name or a
    bare `Class`), else ("", its JSP or URL), else ("", the cell)."""
    raw = cell.strip()
    m = _BARE_CLASS.match(raw)
    plain = raw.replace("`", "")
    m = m or _CLASS_METHOD.search(plain) or _QUALIFIED.search(plain)
    if m:
        return m.group(1), m.group(1)
    page = _PAGE.search(plain)
    return "", (page.group(1).rstrip(".") if page else plain)


def _reached(cell: str) -> str:
    """"router" or "toggle", whichever the Reached through cell names first ("" for neither)."""
    low = cell.lower()
    at = {k: low.find(k) for k in ("router", "toggle") if k in low}
    return min(at, key=at.get) if at else ""


def entry_points(output_dir: Path) -> list[dict]:
    """The entry points of domain-design.md's "Entry points" table (found by its header: an "Entry point" column and
    a "Reached through" one), without the unused ones: [{name, cls, find, reached, others}]. `cls`: the Java class it
    starts in ("" for a JSP, a URL or another caller); `find`: what names it; `others`: the classes its other cells
    name (where its toggle branch may go instead)."""
    f = output_dir / DESIGN_DOC
    try:
        text = f.read_text(encoding="utf-8") if f.is_file() else ""
    except OSError:
        return []
    for rows in tables(text):
        header = list(rows[0]) if rows else []
        entry, reached = _column(header, ("entry point",)), _column(header, ("reached",))
        if not entry or not reached:
            continue
        out = []
        for row in rows:
            name = row.get(entry, "")
            if not name or any(v.strip().lower().startswith("unused") for v in row.values()):
                continue
            cls, find = entry_point_name(row[entry] if _BARE_CLASS.match(row[entry]) else name)
            others = {c for k, v in row.items() if k != entry for c in _CLASS_NAME.findall(v)}
            out.append({"name": name, "cls": cls, "find": find, "reached": _reached(row.get(reached, "")),
                        "others": sorted(others)})
        return out
    return []


def _mentions(text: str, name: str) -> bool:
    return re.search(rf"(?<![\w$]){re.escape(name)}(?![\w$])", text) is not None


def entry_point_problems(output_dir: Path, text: str) -> list[str]:
    """Monolith-DDA.md against the design's entry points: each named under "## Entry points to update" (by its class,
    else its JSP or URL); for each one a toggle branch reaches, a row of "## Code changes" for its class or the class
    its row in the design names; and the router, when any goes through it, a row too."""
    eps = entry_points(output_dir)
    if not eps:
        return []
    out = []
    if _section_span(text, "Entry points to update", level=2) is not None:
        update = _section(text, "Entry points to update").replace("`", "")
        absent = [e["name"] for e in eps if not _mentions(update, e["find"])]
        if absent:
            out.append(f'{MONOLITH_DDA}: "## Entry points to update" leaves out entry points of {DESIGN_DOC}: '
                       + ", ".join(absent[:10]) + (" …" if len(absent) > 10 else "")
                       + " (name each by its class, or its JSP or URL when it has none)")
    rows = change_rows(text)
    if not rows:
        return out  # no table: reported already
    classes = " ".join(r["Class"] for r in rows)
    toggled = sorted({e["cls"] for e in eps if e["reached"] == "toggle" and e["cls"]
                      and not any(_mentions(classes, c) for c in [e["cls"], *e["others"]])})
    if toggled:
        out.append(f'{MONOLITH_DDA}: "## {CODE_CHANGES}" has no row for the class that gets the toggle branch of an '
                   f"entry point ({', '.join(toggled)}): give it a row (modify), with the branch as its Target")
    if any(e["reached"] == "router" for e in eps) and "router" not in classes.lower():
        out.append(f'{MONOLITH_DDA}: "## {CODE_CHANGES}" has no row for the router that entry points of '
                   f"{DESIGN_DOC} go through")
    return out


def problems(output_dir: Path, outputs, monolith: Path | None = None) -> list[str]:
    """What the audit documents still lack, for the ones the step must write (its `outputs`) and has written: a
    missing file is reported as a missing required document already. `monolith`: the monolith's checkout, where the
    files of the classes the code changes modify or delete must be (None: not checked)."""
    out: list[str] = []
    api_file, api_ops = canary_api(output_dir)
    for name in (n for n in FILES if n in set(outputs or ())):
        f = output_dir / name
        if not f.is_file():
            continue
        text = f.read_text(encoding="utf-8")
        if name == MONOLITH_DDA:
            out += _missing_sections(name, text, SECTIONS[name])
            out += _code_problems(name, text, monolith)
            out += entry_point_problems(output_dir, text)
            every = operations(output_dir / DOMAIN_OPENAPI_FILE) + operations(output_dir / ORCHESTRATOR_OPENAPI_FILE)
            out += _not_named(name, text, list(dict.fromkeys(every)), "API operations")
            diagrams = len(_SEQUENCE.findall(text))
            if diagrams < max(len(api_ops), 1):
                out.append(f"{name}: {diagrams} sequence diagram(s) for {len(api_ops)} operation(s) of {api_file} "
                           "(what the monolith calls): give each operation its end-state flow, from the monolith to "
                           "the microservice, as a ```mermaid sequenceDiagram``` block under \"## End-state flows\"")
        elif name == PASSTHROUGH_DDA:
            keys = passthrough_contracts(output_dir)
            if keys:  # none: an overview saying the microservice needs no temporary endpoint is enough
                out += _missing_sections(name, text, SECTIONS[name])
                out += _code_problems(name, text, monolith)
                out += _not_named(name, text, keys, f"temporary endpoints (contracts of {LINKED_CONTRACTS_FILE})")
            else:
                out += _missing_sections(name, text, ("Overview",))
        else:
            out += _missing_sections(name, text, SECTIONS[name])
            out += _code_problems(name, text, monolith)
            out += _not_named(name, text, api_ops, f"operations of {api_file} (the wrapper's contract)")
    return out
