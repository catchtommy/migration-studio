"""The functional allocation against whose code it is: a functionality whose code (its `code_refs`) the code graph
says another domain owns can't quietly stay in this one. Ownership is the domains' registered ownership (classes and
methods found from the code map's clusters, then packages), as every code fact gives it. Without a graph, or for
code no domain owns, nothing is asked."""

import logging
import re

from app import contracts_store, projects
from app.agents.base_agent import AgentContext
from app.codebrain import get_codebrain

log = logging.getLogger(__name__)

CALLED = ("domain-call", "orchestrator")  # placements that ask other domains: those in `calls`
OWNED = ("other-domain", "event-handler")  # placements another domain does: its `owner`


def _names(text: str, domain: str) -> bool:
    return re.search(rf"(?<![\w-]){re.escape(domain)}(?![\w-])", text or "", re.IGNORECASE) is not None


def allocation_problems(ctx: AgentContext) -> list[str]:
    if (ctx.settings.get("codebrain_provider") or "none") == "none":
        return []
    allocation = contracts_store.load_functional_allocation(ctx.output_dir)
    if not allocation:
        return []
    refs = sorted({r for f in allocation["functionalities"] for r in f.get("code_refs") or []})
    if not refs:
        return []
    try:
        answer = get_codebrain(projects.current()).owners(projects.current(), refs)
    except Exception:  # noqa: BLE001 - no check without the graph
        log.exception("Asking the code graph whose code the allocation cites failed")
        return []
    if not answer.available:
        return []
    own = allocation.get("domain") or ctx.domain
    problems = []
    for f in allocation["functionalities"]:
        others: dict[str, list[str]] = {}
        for ref in f.get("code_refs") or []:
            d = (answer.owners.get(ref) or {}).get("domain")
            if d and d != own:
                others.setdefault(d, []).append(ref)
        for d, at in sorted(others.items()):
            placement = f.get("placement")
            if placement in CALLED and d in (f.get("calls") or []):
                continue
            if placement in OWNED and f.get("owner") == d:
                continue
            if _names(f.get("reason") or "", d):
                continue  # explained
            problems.append(
                f"{contracts_store.FUNCTIONAL_ALLOCATION_FILE}: {f['id']} cites code the code graph says {d} owns "
                f"({', '.join(at[:3])}), but its placement is {placement}"
                + (f" without {d} in calls" if placement in CALLED else f" with owner {f.get('owner')}"
                   if placement in OWNED else "")
                + f". Place it where {d}'s part goes (other-domain with owner {d}, domain-call or orchestrator with "
                  f"{d} in calls, or event-handler), or say in its reason, naming {d}, why it stays in {own}.")
    return problems
