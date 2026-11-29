"""Code facts from the project's code graph (app/codebrain), for an agent's opening message: what the step would
otherwise find by searching the code hop by hop, given up front with the file and lines each fact comes from.

Which question a step asks the graph:
- analysis (the AS-IS and specification steps): the feature's code from its entry points down to the SQL and tables;
- domain dependencies: who calls the feature's code, what else it reaches, its shared hotspots;
- the design steps: APIs that already exist in the migrated code;
- every step that changes code: its task pack (legacy and merged target code it needs).

Without a graph (the project's `codebrain_provider` is "none") the message has no such section, as before."""

import logging

from app import discovery_store, projects
from app.agents.base_agent import AgentContext
from app.codebrain import get_codebrain
from app.codebrain.models import (BrainResult, CodeFact, FeaturePack, FeatureRef, ImpactResult, ParityResult,
                                  ReuseResult, TaskPack)

log = logging.getLogger(__name__)

LIMIT = 40_000  # characters of code facts in the prompt; the agent searches the code for the rest

FEATURE_CONTEXT = ("analysis", "as_is_doc", "deep_dive")
IMPACT = ("dependency_analysis", "domain_dependencies")
REUSE = ("modulith_design", "linked_domain_contracts", "domain_design", "orchestrator_design", "integration_design")
# The steps that put the module and its service side by side: the canary switch's call sites, the acceptance suite
# both must pass
PARITY = ("monolith_integration", "independent_tests", "service_tests")
# The steps that change code and get a task pack: those that carve the feature out of the monolith or reroute its
# callers, and those that lift a module into its service. The later service steps (modernisation, the acceptance tests)
# work on what the run built, which is in their workspace, not in the graph: legacy facts would cost tokens for little.
TASK_PACK = ("modular_monolith", "monolith_orchestrator", "microservice_scaffold", "orchestrator_service",
             "monolith_integration")

INTRO = ("Facts from the code graph about the code this step works on, each with the file and lines it comes from. "
         "Start from them instead of searching the code for what they already say, and read the cited lines before "
         "you rely on one: a fact marked *low confidence* was resolved by heuristics (reflection, XML wiring, SQL "
         "built in strings) and may be wrong. The graph holds the monolith's code and merged migrated code only: "
         "what this run has built so far is in the workspace, not here.")


def _query(ctx: AgentContext) -> BrainResult | None:
    project = projects.current()  # this thread works for the run's project
    feature = FeatureRef(domain=ctx.domain, key=ctx.operation)
    # The monolith's commit the step reads: its shared read-only copy, or its checkout
    sha = (ctx.legacy or {}).get("sha") or ctx.monolith_sha or (ctx.base_sha if ctx.code_dir == "." else None)
    brain = get_codebrain(project)
    if ctx.stage_def is not None and ctx.stage_def.code:
        return brain.task_pack(project, ctx.run_id, ctx.stage, feature, sha) if ctx.stage in TASK_PACK else None
    if ctx.stage in FEATURE_CONTEXT:
        return brain.feature_context(project, feature, sha)
    if ctx.stage in IMPACT:
        return brain.impact(project, feature=feature, sha=sha)
    if ctx.stage in REUSE:
        return brain.reuse_check(project, ctx.operation, ctx.domain)
    return None


def _fact(f: CodeFact) -> str:
    where = ", ".join(c.label() for c in f.citations)
    line = f"- `{f.name}` ({f.kind}{', ' + f.lifecycle if f.lifecycle else ''})"
    if f.summary:
        line += f": {f.summary}"
    if f.confidence == "low":
        line += " *low confidence*"
    return line + (f" [{where}]" if where else "")


def _render(result: BrainResult) -> list[str]:
    lines: list[str] = []
    facts: list[CodeFact] = []
    if isinstance(result, (FeaturePack, TaskPack)):
        facts = result.facts
    if isinstance(result, ImpactResult):
        if result.readiness is not None:
            lines.append(f"Extraction readiness: {result.readiness:.0%}")
        for title, refs in (("Files it touches", result.files), ("Shared hotspots", result.hotspots)):
            if refs:
                lines += [f"### {title}", *(f"- `{r.path}` ({r.repo}){': ' + r.reason if r.reason else ''}"
                                            for r in refs)]
        if result.callers:
            lines += ["### Callers", *(_fact(f) for f in result.callers)]
    by_kind: dict[str, list[CodeFact]] = {}
    for f in facts:
        by_kind.setdefault(f.kind, []).append(f)
    for kind, group in by_kind.items():
        lines += [f"### {kind.capitalize()}", *(_fact(f) for f in group)]
    if isinstance(result, ParityResult):
        if result.module_state == "deprecated":
            lines.append("The domain's module in the monolith is deprecated: all traffic is on the service")
        if result.pairs:
            lines.append("### The module's endpoints and the service's that replace them (parity: same behaviour)")
            for p in result.pairs:
                cites = ", ".join(c.label() for c in [*p.module.citations, *p.service.citations])
                lines.append(f"- `{p.route}`: module `{p.module.name}` ↔ service `{p.service.name}`"
                             f"{f' [{cites}]' if cites else ''}")
        for title, facts in (("In the module only (no service endpoint yet)", result.module_only),
                             ("In the service only (nothing to compare in the module)", result.service_only)):
            if facts:
                lines += [f"### {title}", *(_fact(f) for f in facts)]
    apis = result.apis if isinstance(result, ReuseResult) else result.target_apis if isinstance(result, TaskPack) \
        else []
    if apis:
        lines.append("### APIs that already exist in the migrated code (reuse them rather than designing new ones)")
        for a in apis:
            where = ", ".join(c.label() for c in a.citations)
            lines.append(f"- `{a.name}` ({a.kind}{', ' + a.domain if a.domain else ''}"
                         f"{', ' + a.lifecycle if a.lifecycle else ''}){f' [{where}]' if where else ''}")
    return lines


def render(result: BrainResult) -> str:
    """An answer of the graph as text (an agent tool's result), cut to the limit."""
    at = f"Code graph (commit {result.graph_sha[:10]})" if result.graph_sha else "Code graph"
    text = "\n".join([at + (f": {result.message}" if result.message else ""), *_render(result)])
    return text if len(text) <= LIMIT else text[:text.rfind("\n", 0, LIMIT)] + "\n(cut for length)"


def code_facts_brief(ctx: AgentContext) -> str:
    if ctx.domain == discovery_store.MONOLITH or ctx.operation == discovery_store.FEATURES_OP:
        return ""  # discovery lists the domains and features the graph is anchored on
    if (ctx.settings.get("codebrain_provider") or "none") == "none":
        return ""
    try:
        result = _query(ctx)
    except Exception as e:  # noqa: BLE001 - the step goes on without the graph
        log.exception("Asking the code graph for run %s, step %s failed", ctx.run_id, ctx.stage)
        result = None
        ctx.log(f"The code graph couldn't be asked ({e}): searching the code instead")
    if result is None and ctx.stage not in PARITY:
        return ""
    if result is not None and not result.available:
        ctx.log(f"Code graph: {result.message}")
        return f"## Code facts\n{result.message}."
    body = _render(result) if result is not None else []
    if ctx.stage in PARITY:
        try:
            pairs = get_codebrain(projects.current()).parity(projects.current(), ctx.domain)
            if pairs.available:
                body += _render(pairs)
        except Exception:  # noqa: BLE001 - the step goes on with the rest
            log.exception("Asking the code graph for %s's parity failed", ctx.domain)
    if not body:
        return ""
    at = f" (commit {result.graph_sha[:10]})" if result is not None and result.graph_sha else ""
    text = "\n".join([f"## Code facts from the code graph{at}", INTRO, *body])
    if len(text) > LIMIT:
        cut = text.rfind("\n", 0, LIMIT)
        text = text[:cut if cut > 0 else LIMIT] + "\n\n(More facts were left out for length: search the code for " \
                                                  "what you don't find above.)"
    ctx.log(f"Code graph: {sum(1 for line in body if line.startswith('- '))} facts given"
            f"{at}")
    return text
