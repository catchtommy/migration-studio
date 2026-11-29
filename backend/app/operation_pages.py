"""The operation pages (`operation-pages.md`): one page per REST operation, in the architecture team's layout.

The Operation pages step writes them after the design is approved, from `as-is.md` (the code steps in order),
`functional-allocation.yaml` (where each goes and why) and the design. What the studio checks before the step may finish:

- every page has its heading (`# METHOD Name`), Status, PassThrough Status, Monolith implementation, the seven Technical
  Specs entries and a Steps table with the six columns, numbered from 1 without gaps;
- every step's Target Component is one of the allowed components, agrees with the placement of the functionality it
  cites (the id in square brackets at the end of its rationale), and a domain call or a question to another domain names
  the other domain in Cross-Domain;
- every functionality of the approved allocation is cited by at least one step, and no step cites an unknown one;
- the pages stay within the feature: one page per operation of `openapi.yaml` (no page twice, none for another
  endpoint), and Cross-Domain names only domains the approved allocation names (`calls`, `owner`);
- the legacy application is called "the Monolith": "I-prompt" and its spellings never appear outside code.

What people still have to fill in is written as `<to be completed>` or `<link to be added>` and listed at the end of the
document; they are not problems.
"""

import re
from pathlib import Path

import yaml

PAGES_FILE = "operation-pages.md"
COMPONENTS = ("Domain", "Orchestrator", "Event handler", "Other domain", "UI (unchanged)")
# The component each allocation placement gives a step.
PLACEMENT_COMPONENT = {"domain": "Domain", "domain-call": "Domain", "orchestrator": "Orchestrator",
                       "event-handler": "Event handler", "other-domain": "Other domain",
                       "ui-unchanged": "UI (unchanged)", "other": None}
COLUMNS = ["#", "Phase", "Step", "Target Component", "Cross-Domain", "Rationale"]
SPEC_ENTRIES = ("Orchestrator design page", "Domain Service Design Page", "Monolith wrapper", "APIM Design", "Events",
                "Event Handler(s)", "Pass through APIs consumed")
HEADER_ENTRIES = ("Status", "PassThrough Status", "Monolith implementation")
_HEADING = re.compile(r"^# (GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS) \S.*$", re.M)
_ID = re.compile(r"\[(F\d+)\]\s*$")
_LEGACY_NAME = re.compile(r"\bi[\s-]?prompt\b", re.I)
_CODE = re.compile(r"```.*?```|`[^`\n]*`", re.S)
_NA = re.compile(r"^(na|n/a|none|-)\b", re.I)


def pages(text: str) -> list[tuple[str, str]]:
    """(heading, body) of each page: a page starts at a heading `# METHOD Name`."""
    found = list(_HEADING.finditer(text))
    out = []
    for i, m in enumerate(found):
        end = found[i + 1].start() if i + 1 < len(found) else len(text)
        out.append((m.group(0)[2:].strip(), text[m.end():end]))
    return out


def _table(body: str) -> tuple[list[str], list[list[str]]] | None:
    """The first table of the `## Steps` section: its header cells and its rows' cells."""
    m = re.search(r"^## Steps\s*$", body, re.M)
    if not m:
        return None
    lines = [ln.strip() for ln in body[m.end():].splitlines()]
    rows = []
    for ln in lines:
        if ln.startswith("---") or ln.startswith("## "):
            break
        if ln.startswith("|"):
            rows.append([c.strip() for c in ln.strip("|").split("|")])
    rows = [r for r in rows if not all(re.fullmatch(r":?-{2,}:?", c) for c in r)]
    return (rows[0], rows[1:]) if rows else None


def _operations(output_dir: Path) -> list[tuple[str, str]] | None:
    """(METHOD, path) of each operation in openapi.yaml, or None when there is no readable one in this run."""
    f = output_dir / "openapi.yaml"
    try:
        spec = yaml.safe_load(f.read_text(encoding="utf-8"))
        return [(m.upper(), path) for path, item in (spec.get("paths") or {}).items() for m in item
                if m.upper() in ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS")]
    except (OSError, ValueError, AttributeError, TypeError, yaml.YAMLError):
        return None


def _domains(allocation: dict) -> set[str]:
    """The domains the approved allocation names: the feature's own, the ones it calls and the ones that own a piece."""
    names = {str(allocation.get("domain", ""))}
    for item in allocation.get("functionalities", []):
        names.update(str(c) for c in item.get("calls") or [])
        if item.get("owner"):
            names.add(str(item["owner"]))
    return {n.lower() for n in names if n}


def problems(output_dir: Path, allocation: dict | None) -> list[str]:
    """What the step must fix before it may finish (empty: the pages are as the layout and the allocation say)."""
    f = output_dir / PAGES_FILE
    if not f.is_file():
        return [f"{PAGES_FILE} is missing"]
    text = f.read_text(encoding="utf-8")
    found = pages(text)
    if not found:
        return [f"{PAGES_FILE} has no page: start each with `# METHOD Operation name` (for example `# POST Authorised "
                "Signatory`)"]
    problems: list[str] = []
    headings = [h for h, _ in found]
    for h in sorted({h for h in headings if headings.count(h) > 1}):
        problems.append(f"{PAGES_FILE}: the page '{h}' appears more than once: one page per operation")
    operations = _operations(output_dir)
    if operations is not None and not (output_dir / "orchestrator-design.md").is_file() and len(found) > len(operations):
        problems.append(f"{PAGES_FILE}: {len(found)} pages for {len(operations)} operation(s) in openapi.yaml: write a "
                        "page only for each operation of this feature, never for another endpoint")
    known = _domains(allocation) if allocation else set()
    by_id = {str(i["id"]): i for i in (allocation or {}).get("functionalities", [])}
    cited: set[str] = set()
    for heading, body in found:
        at = f"{PAGES_FILE}, page '{heading}'"
        for entry in HEADER_ENTRIES:
            if not re.search(rf"^\*\*{re.escape(entry)}:\*\*\s*\S", body, re.M):
                problems.append(f"{at}: the line `**{entry}:**` is missing or empty")
        if not re.search(r"^## Technical Specs\s*$", body, re.M):
            problems.append(f"{at}: the section `## Technical Specs` is missing")
        for entry in SPEC_ENTRIES:
            if not re.search(rf"^- \*\*{re.escape(entry)}:\*\*\s*\S", body, re.M):
                problems.append(f"{at}: Technical Specs has no `- **{entry}:**` entry (write NA when it does not apply)")
        table = _table(body)
        if table is None:
            problems.append(f"{at}: the section `## Steps` with its table is missing")
            continue
        head, rows = table
        if head != COLUMNS:
            problems.append(f"{at}: the Steps table's columns must be exactly {' | '.join(COLUMNS)}")
            continue
        if not rows:
            problems.append(f"{at}: the Steps table has no row: one row per code step")
        for n, row in enumerate(rows, 1):
            where = f"{at}, step {n}"
            if len(row) != len(COLUMNS):
                problems.append(f"{where}: the row has {len(row)} cells, not {len(COLUMNS)} (a `|` inside a cell?)")
                continue
            number, _phase, step, component, cross, rationale = row
            if number != str(n):
                problems.append(f"{where}: numbered '{number}': steps are numbered 1, 2, 3 ... in code order")
            if not step:
                problems.append(f"{where}: the Step is empty")
            if component not in COMPONENTS:
                problems.append(f"{where}: Target Component '{component}' is not one of {', '.join(COMPONENTS)}")
            if known and cross and not _NA.match(cross) and not any(d in cross.lower() for d in known):
                problems.append(f"{where}: Cross-Domain '{cross}' is not a domain of this feature's allocation "
                                f"({', '.join(sorted(known))}): the pages never go beyond the feature")
            m = _ID.search(rationale)
            if not m:
                problems.append(f"{where}: the Rationale must end with the functionality id in square brackets, "
                                "for example [F3]")
                continue
            fid = m.group(1)
            cited.add(fid)
            item = by_id.get(fid)
            if allocation is not None and item is None:
                problems.append(f"{where}: [{fid}] is not a functionality of functional-allocation.yaml")
                continue
            if item is not None:
                expected = PLACEMENT_COMPONENT.get(item["placement"])
                if expected and component in COMPONENTS and component != expected:
                    problems.append(f"{where}: Target Component is {component}, but [{fid}] is placed "
                                    f"`{item['placement']}` in the approved allocation ({expected})")
                if item["placement"] in ("domain-call", "other-domain") and (not cross or _NA.match(cross)):
                    problems.append(f"{where}: [{fid}] is `{item['placement']}`: Cross-Domain must name the other "
                                    "domain")
    if allocation is not None:
        missing = [i for i in by_id if i not in cited]
        if missing:
            problems.append(f"{PAGES_FILE}: no step cites {', '.join(missing)} of functional-allocation.yaml: every "
                            "functionality appears in at least one step")
    if _LEGACY_NAME.search(_CODE.sub("", text)):
        problems.append(f"{PAGES_FILE}: call the legacy application \"the Monolith\", never \"I-prompt\" (names in "
                        "backticks, as in the code, stay)")
    return problems
