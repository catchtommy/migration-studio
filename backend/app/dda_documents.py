"""The Modulith design's audit documents (DDA): what changes in the monolith, written for review and audit before any
code is built. Three documents, each with the sections regulation asks for (checked, as `## ` headings):

- Monolith-DDA.md: the feature's END state, the toggle at `service`: every API the monolith calls, end to end from the
  monolith to the microservice, with a sequence diagram per operation the monolith calls.
- Passthrough-DDA.md: the temporary REST endpoints the monolith provides to the microservice for domains not migrated
  yet (the facade endpoints over each contract's integration entry point), one per such contract.
- Wrapper-DDA.md: the monolith's REST endpoint with the microservice's own contract, over the module in monolith, so a
  canary deployment can send part of the traffic to each.

The checks make sure the sections are there and that nothing the design defines is left out of them; what they say is
for the reviewer."""

import re
from pathlib import Path

import yaml

from app.contracts_store import DOMAIN_OPENAPI_FILE, LINKED_CONTRACTS_FILE, ORCHESTRATOR_OPENAPI_FILE

MONOLITH_DDA, PASSTHROUGH_DDA, WRAPPER_DDA = "Monolith-DDA.md", "Passthrough-DDA.md", "Wrapper-DDA.md"
FILES = (MONOLITH_DDA, PASSTHROUGH_DDA, WRAPPER_DDA)

_COMMON = ("Overview", "Impacted areas of the monolith", "Proposed implementation in the monolith", "Tables involved",
           "Error handling", "Flows", "Risks", "Testing in the monolith")
SECTIONS: dict[str, tuple[str, ...]] = {
    MONOLITH_DDA: ("Overview", "Impacted areas of the monolith", "Entry points to update",
                   "Proposed implementation in the monolith", "Proposed changes in the microservice", "Tables involved",
                   "Error handling", "Toggle", "Routing", "End-state flows", "Risks", "Testing in the monolith"),
    PASSTHROUGH_DDA: _COMMON,
    WRAPPER_DDA: _COMMON,
}
HTTP_METHODS = ("get", "put", "post", "delete", "patch", "head", "options")
_HEADING = re.compile(r"^#{2,3}\s+(?:\d+(?:\.\d+)*[.)]?\s+)?(.+?)\s*#*\s*$", re.MULTILINE)
_SEQUENCE = re.compile(r"```mermaid\s*\n\s*sequenceDiagram\b")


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


def _headings(text: str) -> set[str]:
    return {m.group(1).strip().lower() for m in _HEADING.finditer(text)}


def _missing_sections(name: str, text: str, sections: tuple[str, ...]) -> list[str]:
    have = _headings(text)
    missing = [s for s in sections if not any(h.startswith(s.lower()) for h in have)]
    return [f"{name}: missing the section{'s' if len(missing) > 1 else ''} "
            + ", ".join(f'"## {s}"' for s in missing)] if missing else []


def _not_named(name: str, text: str, items: list[str], what: str) -> list[str]:
    absent = [i for i in items if i not in text]
    return [f"{name}: {what} not documented: {', '.join(absent[:10])}" + (" …" if len(absent) > 10 else "")] \
        if absent else []


def problems(output_dir: Path, outputs) -> list[str]:
    """What the audit documents still lack, for the ones the step must write (its `outputs`) and has written: a
    missing file is reported as a missing required document already."""
    out: list[str] = []
    api_file, api_ops = canary_api(output_dir)
    for name in (n for n in FILES if n in set(outputs or ())):
        f = output_dir / name
        if not f.is_file():
            continue
        text = f.read_text(encoding="utf-8")
        if name == MONOLITH_DDA:
            out += _missing_sections(name, text, SECTIONS[name])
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
                out += _not_named(name, text, keys, f"temporary endpoints (contracts of {LINKED_CONTRACTS_FILE})")
            else:
                out += _missing_sections(name, text, ("Overview",))
        else:
            out += _missing_sections(name, text, SECTIONS[name])
            out += _not_named(name, text, api_ops, f"operations of {api_file} (the wrapper's contract)")
    return out
