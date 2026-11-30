"""Code facts for discovery, from the project's code graph: before any domain exists, what the code itself says.

- Bounded contexts: the monolith's code clustered by how it hangs together (classes that call one another, tables
  their SQL writes), each cluster with its central classes, packages, entry points, tables and calls to others; the
  code shared by all; tables several clusters write. The agent groups clusters into contexts and names them.
- A domain's features: its entry points (URLs, scheduled jobs, message listeners), each with the tables it writes
  and reads and the code outside the domain it reaches.

And the check before the contexts go to the gate: every table the code writes and every Java package is owned by a
context, or named in bounded-contexts.md as shared or left out on purpose. Without a graph none of this applies."""

import logging
import re
import time
from pathlib import Path

from app import discovery_store, projects
from app.agents.base_agent import AgentContext
from app.agents.common import RunStopped
from app.codebrain import get_codebrain
from app.codebrain.models import CodeMap, EntryPoints
from app.db.models import Domain
from app.db.session import session_scope

log = logging.getLogger(__name__)

LIMIT = 40_000  # characters of facts in the prompt
WAIT_MINUTES = 30  # longest a discovery step waits for the graph to finish indexing the monolith
POLL_SECONDS = 10
BUSY = ("cloning", "syncing")
SHOW_CLASSES = 6
WEAK_SHARE, WEAK_MODULARITY = 0.25, 0.3  # past these the code map says the code clusters weakly
SHOW_PROBLEMS = 40

CONTEXTS_INTRO = (
    "The code graph has indexed the whole monolith and grouped its classes by how they hang together: classes that "
    "call, inject or create one another, and the tables their SQL writes and reads. Each cluster below is evidence, "
    "not an answer: a bounded context is usually one cluster or several related ones (join clusters that serve one "
    "business capability, split one whose parts change for different business reasons), named in business terms. "
    "Use them to know where to look, not as a substitute for looking: the clusters come from how the code is wired, "
    "and the hints from class names, which can mislead. *Shared code* is used from all over (results, utilities): "
    "it belongs to no context; say so in bounded-contexts.md. A table written by several clusters needs one owner: "
    "the context whose business rules decide its state. Before you finish, every table the code writes and every "
    "Java package must be owned by a context, or named in bounded-contexts.md as shared (or out of scope, and why): "
    "the check lists any you missed. In bounded-contexts.yaml, give each context the ids of the clusters it is made "
    "of under `clusters` (a cluster you split between contexts goes under each, and say why): the domain's features "
    "are then listed from them, however the code is packaged.")

# Verifying against the code: the graph tells the agent where to look, the code is what it reads before it decides
CONTEXTS_VERIFY = (
    "### Check each context in the code before you name it\n"
    "For every context you propose, read its central classes and at least one of its entry points end to end (the "
    "controller or job, the service it calls, the SQL it runs), and the monolith's documentation where there is "
    "some, so that its name and description say what the code does for the business, not what its class names "
    "suggest. Where you join or split clusters, read the classes on either side of the line and say why in "
    "bounded-contexts.md. Where the code contradicts the clusters (a class that belongs elsewhere, a call the graph "
    "missed), the code wins: say so. In bounded-contexts.md, cite for each context the files you read.")

FEATURES_INTRO = (
    "The code graph lists the domain's entry points below: the URLs, scheduled jobs and message listeners whose "
    "handlers are in the domain's packages or entry-point files, each with the tables its code writes and reads and "
    "the packages outside the domain it reaches. Group the entry points that serve one business operation (a form "
    "and its submit, a list and its detail) into one feature, and give every entry point below a feature unless it "
    "is not a business operation (a health check, a technical callback): say which in features.md. Outside packages "
    "hint at the other domains a feature calls.")

FEATURES_VERIFY = (
    "### Check each feature in the code\n"
    "Read each feature's entry point and follow it to the SQL before you describe it: the list says where the code "
    "starts and what it touches, not what it does for the business. Search the domain's code for entry points the "
    "list can't have (see below what the graph can't see), and for each feature's service and DAO methods used "
    "outside the domain (`used_by`).")


def _cite(c: dict) -> str:
    cites = c.get("citations") or []
    return f" [{cites[0]['path']}]" if cites else ""


GRAPH_LIMITS = (
    "The graph links code by reading it, not by running it: calls made by reflection, beans wired in ways it doesn't "
    "read and SQL assembled in strings may be missing or marked low confidence.")


def blind_spots(project: str, repo_id: str) -> list[str]:
    """What the code graph can't see in the monolith (its coverage report's kinds of code it doesn't read yet), for
    the agent to search the code for itself. Empty when the graph doesn't report coverage."""
    try:
        coverage = get_codebrain(project).coverage(project, repo_id)
    except Exception:  # noqa: BLE001 - the brief stands without it
        log.exception("Asking the code graph for %s's coverage failed", repo_id)
        return []
    if not coverage.available:
        return []
    lines = ["### What the code graph can't see (search the code for these yourself)", GRAPH_LIMITS]
    lines += [f"- {n['what']}: {n['files']} file(s). Links made this way are missing from what the graph "
              "lists here." for n in coverage.not_read_yet if n.get("files")]
    weak = {m.key: m for m in coverage.metrics}
    for key in ("calls", "endpoints", "sql_tables"):
        m = weak.get(key)
        if m and "%" in m.value and float(m.value.split("%", 1)[0]) < 90:
            lines.append(f"- Only {m.value} {m.label.lower()}: read the code around what the graph leaves out.")
    return lines


def render_code_map(m: CodeMap) -> list[str]:
    lines = [f"{m.classes} classes in {m.repo_id or 'the monolith'}, in {len(m.clusters)} clusters"
             f"{f'; {m.shared_total} shared classes set apart' if m.shared_total else ''}"
             f"{f'; {m.leftovers} classes linked to nothing' if m.leftovers else ''}."]
    share, score = m.stats.get("largest_share"), m.stats.get("modularity")
    if (share is not None and share > WEAK_SHARE) or (score is not None and score < WEAK_MODULARITY):
        lines.append(f"**This code clusters weakly** (the largest cluster holds {round((share or 0) * 100)}% of the "
                     f"classes, modularity {score}): the clusters are a rough first cut, so lean on reading the code "
                     "and the documentation, and expect to split the large clusters by business capability.")
    for c in m.clusters:
        hint = ", ".join(c.get("hint") or []) or "?"
        cohesion = f", cohesion {c['cohesion']}" if c.get("cohesion") is not None else ""
        lines.append(f"### {c['id']}: {hint} ({c['classes']} classes, {c['entry_points']} entry points{cohesion})")
        central = ", ".join(f"`{x['name']}`{_cite(x)}" for x in (c.get("central") or [])[:SHOW_CLASSES])
        if central:
            lines.append(f"- Central classes: {central}")
        packages = ", ".join(f"`{p['package']}` ({p['classes']} of {p['of']}{', all' if p.get('whole') else ''})"
                             for p in c.get("packages") or [] if p.get("package"))
        if packages:
            lines.append(f"- Packages: {packages}")
        if c.get("entry_samples"):
            more = c["entry_points"] - len(c["entry_samples"])
            lines.append("- Entry points: " + ", ".join(f"`{e}`" for e in c["entry_samples"])
                         + (f" and {more} more" if more > 0 else ""))
        for key, label in (("writes", "Writes"), ("reads", "Only reads")):
            names = c.get(key) or []
            if names:
                more = (c.get(f"{key}_total") or len(names)) - len(names)
                lines.append(f"- {label}: " + ", ".join(f"`{t}`" for t in names) + (f" and {more} more" if more > 0
                                                                                      else ""))
        if c.get("depends_on"):
            lines.append("- Calls into: " + ", ".join(f"{d['cluster']} ({d['calls']} calls)" for d in c["depends_on"]))
    if m.shared:
        lines.append("### Shared code (used from all over: no context's own)")
        lines.append(", ".join(f"`{x['name']}` (used by {x['used_by']} classes)" for x in m.shared))
    if m.hubs:
        lines.append("### Hubs (code that calls into many areas: orchestration, facades; set apart from the clusters)")
        lines.append(", ".join(f"`{x['name']}` (calls {x['uses']} classes)" for x in m.hubs))
    if m.god_classes:
        lines.append("### Classes whose methods serve several clusters (clustered method by method)")
        lines += [f"- `{x['name']}` ({x['methods']} methods): "
                  + ", ".join(f"{c['methods']} in {c['cluster']}" for c in x["clusters"])
                  + ": one class, several business areas; say which context owns it, or that it is split"
                  for x in m.god_classes]
    if m.core_tables:
        lines.append("### Core tables (read all over: whoever writes them owns them)")
        lines.append(", ".join(f"`{t}`" for t in m.core_tables[:30]))
    if m.contested_tables:
        lines.append("### Tables written by more than one cluster (give each one owner)")
        lines += [f"- `{t['table']}`: {', '.join(t['clusters'])}" for t in m.contested_tables]
    return lines


def render_entry_points(e: EntryPoints) -> list[str]:
    lines = [f"{e.total} entry point(s){f' ({e.message})' if e.message else ''}."]
    current = None
    for x in e.entries:
        if x.get("handler_class") != current:
            current = x.get("handler_class")
            lines.append(f"### `{(current or '?').rsplit('.', 1)[-1]}`")
        facts = []
        if x.get("writes"):
            facts.append("writes " + ", ".join(x["writes"]))
        if x.get("reads"):
            facts.append("reads " + ", ".join(x["reads"][:8]) + (" …" if len(x["reads"]) > 8 else ""))
        if x.get("outside"):
            facts.append("reaches " + ", ".join(f"`{p}`" for p in x["outside"]))
        kind = "" if x.get("kind") == "url" else f" ({x.get('kind')})"
        lines.append(f"- `{x['name']}`{kind} → `{x.get('handler')}`" + (f": {'; '.join(facts)}" if facts else "")
                     + _cite(x))
    return lines


def _domain(key: str) -> Domain | None:
    with session_scope() as s:
        d = s.get(Domain, (projects.current(), key))
        if d is not None:
            s.expunge(d)
        return d


def _text(title: str, sha: str | None, intro: str, body: list[str]) -> str:
    at = f" (commit {sha[:10]})" if sha else ""
    text = "\n".join([f"## {title}{at}", intro, *body])
    if len(text) > LIMIT:
        cut = text.rfind("\n", 0, LIMIT)
        text = text[:cut if cut > 0 else LIMIT] + "\n\n(More was left out for length: search the code for the rest.)"
    return text


def _indexing(project: str) -> str | None:
    """Why the graph's index of the monolith isn't ready yet, or None: ready, failed, or nothing to wait for (no
    monolith repository, the graph unreachable, the monolith never registered)."""
    from app import repos, settings_store

    if not settings_store.get_project(project).get("monolith_repo"):
        return None
    status = get_codebrain(project).status(project)
    monolith = next((r for r in status.repos if r.role == "monolith"), None)
    if monolith is None:
        # registered once the Studio's own clone of it is done (app/code_graph.py monolith_repo)
        return "the Studio is still cloning the monolith" if repos.busy(project) else None
    if monolith.status in BUSY or (monolith.synced_sha is None and monolith.status not in ("failed", "unknown")):
        return f"the code graph is still {monolith.status if monolith.status in BUSY else 'indexing'} the monolith"
    return None


def _wait_for_index(ctx: AgentContext, project: str) -> None:
    """Before the agent starts: wait while the monolith is being indexed, so discovery starts from the code map
    rather than surveying the code by hand. Not forever: after WAIT_MINUTES, or when it fails, it goes on without."""
    from app.agents import common

    deadline = time.monotonic() + WAIT_MINUTES * 60
    why = _indexing(project)
    if why is None:
        return
    ctx.log(f"Waiting for the code graph before starting: {why} (Code graph → Sync status shows how it goes)")
    while why is not None:
        if time.monotonic() > deadline:
            ctx.log(f"Going on after waiting {WAIT_MINUTES} minutes for the code graph: {why}")
            return
        common.raise_if_stopped(ctx)
        time.sleep(POLL_SECONDS)
        why = _indexing(project)
    ctx.log("The code graph has indexed the monolith: starting from it")


def brief(ctx: AgentContext) -> str:
    """The code facts of a discovery run, or "" (not a discovery run, no graph, nothing found)."""
    if (ctx.settings.get("codebrain_provider") or "none") == "none":
        return ""
    project = projects.current()
    brain = get_codebrain(project)
    try:
        _wait_for_index(ctx, project)
        if ctx.domain == discovery_store.MONOLITH and ctx.operation == discovery_store.CONTEXTS_OP:
            m = brain.code_map(project)
            if not m.available:  # e.g. not indexed yet: said, so the run's log shows why discovery searched by hand
                ctx.log(f"Code graph: {m.message}")
                return f"## Code facts\nThe code graph has nothing on the monolith ({m.message}): survey the code yourself."
            ctx.log(f"Code graph: {len(m.clusters)} clusters of the monolith's code given (commit {(m.graph_sha or '')[:10]})")
            discovery_store.remember_code_map(project, ctx.run_id, m.graph_sha)  # what its cluster ids refer to
            return _text("The monolith's code, clustered by the code graph", m.graph_sha, CONTEXTS_INTRO,
                         [CONTEXTS_VERIFY, *blind_spots(project, m.repo_id), "### The clusters",
                          *render_code_map(m)])
        if ctx.operation == discovery_store.FEATURES_OP:
            d = _domain(ctx.domain)
            packages = list(d.owned_packages or []) if d else []
            files = list(((d.agent_inputs or {}).get(discovery_store.FEATURES_AGENT) or {}).get("paths") or []) \
                if d else []
            clusters, at = discovery_store.domain_clusters(project, ctx.domain)
            if not packages and not files and not clusters:
                return ""
            e = brain.entry_points(project, packages, files, sha=at if clusters else None, clusters=clusters or None)
            if clusters and not e.available and (packages or files):  # e.g. that commit's index is gone
                e = brain.entry_points(project, packages, files)
            if not e.available or not e.entries:
                if not e.available:
                    ctx.log(f"Code graph: {e.message}")
                return ""
            ctx.log(f"Code graph: {e.total} entry points of {ctx.domain} given")
            monolith = next((r.repo_id for r in brain.status(project).repos if r.role == "monolith"), None)
            spots = blind_spots(project, monolith) if monolith else []
            return _text(f"The entry points of `{ctx.domain}`, from the code graph", e.graph_sha, FEATURES_INTRO,
                         [FEATURES_VERIFY, *spots, "### The entry points", *render_entry_points(e)])
    except RunStopped:
        raise  # stopped while waiting for the graph: the run stops, as it would mid-step
    except Exception as e:  # noqa: BLE001 - discovery goes on without the graph
        log.exception("Asking the code graph for discovery run %s failed", ctx.run_id)
        ctx.log(f"The code graph couldn't be asked ({e}): searching the code instead")
    return ""


# --- the check before the gate ---------------------------------------------------------------------------------------

def _mentioned(name: str, text: str) -> bool:
    return re.search(rf"(?<![\w.]){re.escape(name)}(?![\w])", text, re.IGNORECASE) is not None


def coverage_problems(ctx: AgentContext, output_dir: Path) -> list[str]:
    """What the bounded contexts leave unowned: tables the code writes and Java packages that no context owns and
    bounded-contexts.md doesn't name (as shared, or out of scope). [] without a graph or before the files exist."""
    if (ctx.settings.get("codebrain_provider") or "none") == "none":
        return []
    yaml_file, md_file = output_dir / discovery_store.CONTEXTS_FILE, output_dir / "bounded-contexts.md"
    if not yaml_file.is_file():
        return []
    try:
        contexts = discovery_store.parse_bounded_contexts(yaml_file.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - its own validation says what's wrong
        return []
    try:
        m = get_codebrain(projects.current()).code_map(projects.current())
    except Exception:  # noqa: BLE001 - no check without the graph
        log.exception("Asking the code graph for the code map failed")
        return []
    if not m.available:
        return []
    notes = md_file.read_text(encoding="utf-8") if md_file.is_file() else ""
    owned_tables = {t.upper() for c in contexts for t in c["tables"]}
    prefixes = [p.strip().rstrip(".") for c in contexts for p in c["packages"] if p.strip()]
    tables = [t["table"] for t in m.tables if t.get("written") and t["table"].upper() not in owned_tables
              and not _mentioned(t["table"], notes)]
    packages = [p["package"] for p in m.packages
                if not any(p["package"] == x or p["package"].startswith(x + ".") for x in prefixes)
                and not _mentioned(p["package"], notes)]
    problems = []
    for what, names in (("Tables the code writes", tables), ("Java packages", packages)):
        if names:
            shown = ", ".join(names[:SHOW_PROBLEMS]) + (f" and {len(names) - SHOW_PROBLEMS} more"
                                                         if len(names) > SHOW_PROBLEMS else "")
            problems.append(f"{what} that no context owns and bounded-contexts.md doesn't name (the code graph has "
                            f"them): {shown}. Give each an owner in {discovery_store.CONTEXTS_FILE}, or name it in "
                            "bounded-contexts.md as shared or out of scope, and why.")
    return problems
