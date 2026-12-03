"""Which group a step's document belongs to, so the Studio can list a design's documents under headings: the audit
documents (DDA), the domain's API, the orchestrator's API, events, the APIs of other domains (served from the monolith until they are migrated),
commands this domain receives, and the design documents themselves.

A contract spec's group comes from the contract that names it (`spec:` in linked-domain-contracts.yaml or
integration-decisions.yaml of the same attempt: its kind and provider), else from its folder under contracts/ (events/,
other-domains/, domain-api/, commands/), else, for a spec directly in contracts/ (designs from before the folders),
from its file name: `<provider>.<capability>.yaml`, another domain's when the provider isn't the run's domain."""

from pathlib import PurePosixPath

import yaml

from app.contracts_store import DECISIONS_FILE, DOMAIN_OPENAPI_FILE, LINKED_CONTRACTS_FILE, ORCHESTRATOR_OPENAPI_FILE
from app.dda_documents import FILES as DDA_FILES

DOCUMENTS, AUDIT, DOMAIN_API, ORCHESTRATED_API, EVENTS, OTHER_DOMAINS, COMMANDS, CONTRACTS = (
    "documents", "audit", "domain-api", "orchestrated-api", "events", "other-domains", "commands", "contracts")
_FOLDERS = {"events": EVENTS, "other-domains": OTHER_DOMAINS, "domain-api": DOMAIN_API, "commands": COMMANDS}


def _specs(listing) -> dict[str, tuple[str, str]]:
    """spec path (as stored: relative to the workspace) -> (kind, provider), from one contracts YAML."""
    try:
        data = yaml.safe_load(listing.content or "") or {}
    except yaml.YAMLError:
        return {}
    items = data.get("contracts") if isinstance(data, dict) else None
    base = PurePosixPath(listing.path).parent
    out = {}
    for c in items if isinstance(items, list) else []:
        if isinstance(c, dict) and c.get("spec"):
            out[str(base / str(c["spec"]))] = (str(c.get("kind") or ""), str(c.get("provider") or ""))
    return out


def _contract_group(kind: str, provider: str, domain: str) -> str:
    if kind == "event":
        return EVENTS
    if provider and provider != domain:
        return OTHER_DOMAINS
    return COMMANDS if kind == "command" else DOMAIN_API


def group_of(artifact, domain: str, specs: dict[str, tuple[str, str]]) -> str:
    if artifact.name in DDA_FILES:
        return AUDIT
    if artifact.name == DOMAIN_OPENAPI_FILE:
        return DOMAIN_API
    if artifact.name == ORCHESTRATOR_OPENAPI_FILE:
        return ORCHESTRATED_API
    if artifact.path in specs:
        return _contract_group(*specs[artifact.path], domain)
    parts = PurePosixPath(artifact.path).parts
    if "contracts" not in parts[:-1]:
        return DOCUMENTS
    below = parts[len(parts) - 1 - parts[::-1].index("contracts") + 1:]  # what follows the last contracts/ folder
    if len(below) > 1 and below[0] in _FOLDERS:
        return _FOLDERS[below[0]]
    provider = artifact.name.split(".", 1)[0] if artifact.name.count(".") >= 2 else ""
    return OTHER_DOMAINS if provider and provider != domain else CONTRACTS


def groups(artifacts, domain: str, listings) -> dict[int, str]:
    """artifact id -> group. `listings`: the run's linked-domain-contracts.yaml and integration-decisions.yaml
    artifacts, with their content; a spec is matched with those of its own stage and attempt."""
    by_attempt: dict[tuple[str, int], dict[str, tuple[str, str]]] = {}
    for listing in listings:
        if listing.name in (LINKED_CONTRACTS_FILE, DECISIONS_FILE):
            by_attempt.setdefault((listing.stage, listing.attempt), {}).update(_specs(listing))
    return {a.id: group_of(a, domain, by_attempt.get((a.stage, a.attempt), {})) for a in artifacts}
