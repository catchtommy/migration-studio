"""Named workflows: ordered agent steps (referencing the agent library) and human approval gates.

Like agents, workflows are shared by every project (project SHARED), and a project can have its own copy of one, or
workflows of its own.
"""

import copy
import logging
import re
from urllib.parse import urlsplit
from typing import Any

from sqlalchemy import func, select

from app import agent_store, cache, projects, settings_store
from app.db.models import GLOBAL, SHARED, Domain, Run, Setting, WorkflowDef
from app.db.session import session_scope
from app.orchestrator.stages import (BOUNDED_CONTEXTS, DOMAIN_FEATURES, LEAN, LEAN_ANALYSIS_CHECKLIST,
                                     LEAN_ANALYSIS_CHECKLIST_V1, STANDARD,
                                     StageDef, Workflow)

STANDARD_KEY = "standard"
PROJECT_DEFAULT = "default_workflow"  # project setting: its default migration workflow (default_for)
LEAN_KEY = "lean"
LEAN_NAME = "Lean migration"
LEAN_DESCRIPTION = ("The standard migration with fewer agents: analysis (AS-IS, functional specification, test "
                    "scenarios) → domain dependencies → Modulith design (domain, linked-domain contracts, "
                    "orchestrator, integration) → operation pages (documentation) → module → orchestrator "
                    "(cross-domain features) → microservice → "
                    "domain acceptance tests → approve the domain service → orchestrator service and its acceptance "
                    "tests (when there is an orchestrator) → approve the orchestrator service → modernisation with "
                    "service tests → integration. Make it a domain's or the project's default workflow to use it.")
# The description before the Operation pages step.
_LEAN_DESCRIPTION_V3 = ("The standard migration with fewer agents: analysis (AS-IS, functional specification, test "
                        "scenarios) → domain dependencies → Modulith design (domain, linked-domain contracts, "
                        "orchestrator, integration) → module → orchestrator (cross-domain features) → microservice → "
                        "domain acceptance tests → approve the domain service → orchestrator service and its "
                        "acceptance tests (when there is an orchestrator) → approve the orchestrator service → "
                        "modernisation with service tests → integration. Make it a domain's or the project's default "
                        "workflow to use it.")
# The description before the orchestrator's own acceptance suite and gate.
_LEAN_DESCRIPTION_V2 = ("The standard migration with fewer agents: analysis (AS-IS, functional specification, test "
                        "scenarios) → domain dependencies → Modulith design (domain, linked-domain contracts, "
                        "orchestrator, integration) → module → orchestrator (cross-domain features) → microservice → "
                        "orchestrator service (when there is an orchestrator) → acceptance tests → modernisation with "
                        "service tests → integration, with four approval gates. Make it a domain's default workflow to "
                        "use it.")
# The description before Domain dependencies: a stored lean workflow still showing it gets the new one with the step.
_LEAN_DESCRIPTION_V1 = ("The standard migration with fewer agents: analysis → Modulith design (domain, linked-domain "
                        "contracts, orchestrator, integration) → module → orchestrator (cross-domain features) → "
                        "microservice → orchestrator service (when there is an orchestrator) → acceptance tests → "
                        "modernisation with service tests → integration, with four approval gates. Make it a "
                        "domain's default workflow to use it.")
# The lean analysis gate's description before it reviewed the functional allocation: a gate still showing it gets the
# current one, which tells the reviewer to change a placement before approving.
_LEAN_GATE_ANALYSIS_V1 = ("Review the AS-IS documentation, the functional specification, the test scenarios and the "
                          "domain dependencies, including the scope decision (domain-only or cross-domain).")
# A lean step that does a standard step's work in the same repository gets that step's code settings when seeded.
_LEAN_CODE_FROM = {"modernise_and_test": "modernise", "orchestrator_tests": "orchestrator_service"}
# Built-in discovery workflows: (key, name, description, workflow), by scope.
DISCOVERY = {
    "monolith": ("discover_bounded_contexts", "Discover bounded contexts",
                 "Find the monolith's bounded contexts, with their packages, tables and entry points.",
                 BOUNDED_CONTEXTS),
    "domain": ("list_features", "List domain features",
               "List every feature of a domain, with its entry points, tables and calls to other domains.",
               DOMAIN_FEATURES),
}
_GATE_KEY = re.compile(r"^[a-z][a-z0-9_]*$")


log = logging.getLogger(__name__)


class WorkflowInvalid(ValueError):
    pass


def steps_of(workflow: Workflow) -> list[dict]:
    return [{"kind": "agent", "key": s.key, "uses": None if s.uses is None else list(s.uses),
             "include_content": s.include_content} if s.kind == "agent" else
            {"kind": "gate", "key": s.key, "title": s.title, "description": s.description,
             "reviews": list(s.reviews), "checklist": list(s.checklist)} for s in workflow.stages]


STANDARD_DESCRIPTION = ("AS-IS → deep dive → dependency finder → approval → Modulith design (linked-domain contracts, domain, "
                        "orchestrator) → cross-domain integration → module → orchestrator (cross-domain features) → "
                        "microservice → orchestrator service (when there is an orchestrator) → acceptance tests → "
                        "modernisation → service tests → integration, with four approval gates; the dependencies and the functional allocation are approved with the analysis.")


def _shape(steps: list[dict]) -> list[tuple]:
    return [(st["kind"], st["key"], tuple(st.get("reviews") or ())) for st in steps]


# Earlier releases of the standard workflow, as (kind, key, reviews). A stored workflow equal to one of these has not
# been customised, so seed() brings it up to the current STANDARD. These are literal on purpose: STANDARD changes.
_TAIL = [("agent", "modular_monolith", ()), ("agent", "microservice_scaffold", ()),
         ("agent", "independent_tests", ()),
         ("gate", "gate_tests", ("modular_monolith", "microservice_scaffold", "independent_tests")),
         ("agent", "modernise", ()), ("agent", "monolith_integration", ()),
         ("gate", "gate_release", ("modernise", "monolith_integration"))]
_HEAD = [("agent", "as_is_doc", ()), ("agent", "deep_dive", ()), ("gate", "gate_analysis", ("as_is_doc", "deep_dive"))]
# First release: no cross-domain integration design step.
_STANDARD_V1 = [*_HEAD, ("agent", "boundary_design", ()), ("gate", "gate_design", ("boundary_design",)), *_TAIL]
# Second release: boundary design and cross-domain integration design.
_STANDARD_V2 = [*_HEAD, ("agent", "boundary_design", ()), ("agent", "integration_design", ()),
                ("gate", "gate_design", ("boundary_design", "integration_design")), *_TAIL]
# Third release: dependency finder, then domain, wrapper and orchestrator design.
_STANDARD_V3 = [*_HEAD, ("agent", "domain_dependencies", ()), ("agent", "domain_design", ()),
                ("agent", "wrapper_design", ()), ("agent", "orchestrator_design", ()),
                ("agent", "integration_design", ()),
                ("gate", "gate_design", ("domain_dependencies", "domain_design", "wrapper_design",
                                         "orchestrator_design", "integration_design")), *_TAIL]


# Fourth release: linked-domain contracts instead of the wrapper; no Orchestrator in monolith step yet.
_STANDARD_V4 = [*_HEAD, ("agent", "domain_dependencies", ()), ("agent", "linked_domain_contracts", ()),
                ("agent", "domain_design", ()), ("agent", "orchestrator_design", ()), ("agent", "integration_design", ()),
                ("gate", "gate_design", ("domain_dependencies", "linked_domain_contracts", "domain_design",
                                         "orchestrator_design", "integration_design")), *_TAIL]


# Fifth release: Orchestrator in monolith after the module; no orchestrator microservice yet.
_STANDARD_V5 = [*_STANDARD_V4[:_STANDARD_V4.index(("agent", "modular_monolith", ())) + 1],
                ("agent", "monolith_orchestrator", ()), ("agent", "microservice_scaffold", ()),
                ("agent", "independent_tests", ()),
                ("gate", "gate_tests", ("modular_monolith", "monolith_orchestrator", "microservice_scaffold",
                                        "independent_tests")), *_TAIL[4:]]
# Sixth release: the orchestrator microservice; tests on the lifted service, no Service tests step yet.
_STANDARD_V6 = [*_STANDARD_V5[:_STANDARD_V5.index(("agent", "microservice_scaffold", ())) + 1],
                ("agent", "orchestrator_service", ()), ("agent", "independent_tests", ()),
                ("gate", "gate_tests", ("modular_monolith", "monolith_orchestrator", "microservice_scaffold",
                                        "orchestrator_service", "independent_tests")), *_TAIL[4:]]
# Seventh release: Service tests after Modernisation; the design gate reviewed the dependency finder too.
_STANDARD_V7 = [*_STANDARD_V6[:_STANDARD_V6.index(("agent", "modernise", ())) + 1], ("agent", "service_tests", ()),
                ("agent", "monolith_integration", ()),
                ("gate", "gate_release", ("modernise", "service_tests", "monolith_integration"))]
# The releases a stored standard workflow (shared, or a project's copy) is brought up from, by marker.
_RELEASES = (("_standard_workflow_v2", _STANDARD_V1), ("_standard_workflow_v3", _STANDARD_V2),
             ("_standard_workflow_v4", _STANDARD_V3), ("_standard_workflow_v5", _STANDARD_V4),
             ("_standard_workflow_v6", _STANDARD_V5), ("_standard_workflow_v7", _STANDARD_V6),
             ("_standard_workflow_v8", _STANDARD_V7))
# Projects' copies are upgraded from these releases on (copies older than that were never upgraded, so stay as they are).
_PROJECT_RELEASES = (("_standard_project_copies_v5", _STANDARD_V4), ("_standard_project_copies_v6", _STANDARD_V5),
                     ("_standard_project_copies_v7", _STANDARD_V6), ("_standard_project_copies_v8", _STANDARD_V7))


def _upgraded(steps: list[dict]) -> list[dict]:
    """The current STANDARD, keeping the settings of the stored steps (code, uses, publishing). A step new in this
    release that changes the same code as an earlier one (the orchestrator, after the module) gets its settings."""
    stored = {st["key"]: st for st in steps if st.get("kind") == "agent"}
    gates = {st["key"]: st for st in steps if st.get("kind") == "gate"}
    # A step that changes the same repository as another gets its code settings: new steps, and Independent tests,
    # which now writes its acceptance suite in the domain service's repository (it could only write documents before).
    inherit = {"monolith_orchestrator": "modular_monolith", "service_tests": "modernise",
               "independent_tests": "microservice_scaffold"}
    out = []
    for st in steps_of(STANDARD):
        if st["kind"] == "agent":
            own = stored.get(st["key"])
            source = own if own and own.get("code") else stored.get(inherit.get(st["key"], "")) or own
            if source and source.get("code"):
                st = {**st, "code": source["code"]}
            if st["key"] in stored:
                st = {**st, **{k: stored[st["key"]][k] for k in ("uses", "include_content")
                               if k in stored[st["key"]]}}
        elif gates.get(st["key"], {}).get("checklist"):
            st = {**st, "checklist": gates[st["key"]]["checklist"]}
        out.append(st)
    return out


def seed() -> None:
    with session_scope() as s:
        if s.scalar(select(WorkflowDef).limit(1)) is None:
            s.add(WorkflowDef(project=SHARED, key=STANDARD_KEY, name="Standard migration", steps=steps_of(STANDARD),
                              description=STANDARD_DESCRIPTION))
            for marker, _previous in (*_RELEASES, *_PROJECT_RELEASES):  # it is the current release already
                s.add(Setting(key=marker, value=True))
            s.add(Setting(key="_standard_publishes_as_is_docs", value=True))
        else:
            # Upgrade the standard workflow only if nobody has changed it; customised ones are left alone.
            for marker, previous in _RELEASES:
                if s.get(Setting, (GLOBAL, marker)) is None:
                    standard = s.get(WorkflowDef, (SHARED, STANDARD_KEY))
                    if standard is not None and _shape(standard.steps) == previous:
                        standard.steps, standard.description = _upgraded(standard.steps), STANDARD_DESCRIPTION
                    s.add(Setting(key=marker, value=True))
        for marker, previous in _PROJECT_RELEASES:
            if s.get(Setting, (GLOBAL, marker)) is None:
                # Projects' copies of the standard workflow whose steps are still a previous release's (only their
                # settings differ, such as the documents a step reads) get the new steps too.
                for copy in s.scalars(select(WorkflowDef).where(WorkflowDef.key == STANDARD_KEY,
                                                                WorkflowDef.project != SHARED)):
                    if _shape(copy.steps) == previous:
                        copy.steps = _upgraded(copy.steps)
                s.add(Setting(key=marker, value=True))
        if s.get(Setting, (GLOBAL, "_added_discovery_workflows")) is None:
            for scope, (key, name, description, workflow) in DISCOVERY.items():
                if s.get(WorkflowDef, (SHARED, key)) is None:
                    s.add(WorkflowDef(project=SHARED, key=key, name=name, description=description,
                                      steps=steps_of(workflow), scope=scope))
            s.add(Setting(key="_added_discovery_workflows", value=True))
        if s.get(Setting, (GLOBAL, "_step_code_flags")) is None:
            # Steps named a repository (a URL, a {domain} template or a kind) and a base branch; now they only say
            # they change code, and each domain sets the repository and branch per agent (Agent inputs). The URLs
            # aren't copied onto domains: a fixed one may not be every domain's.
            for row in s.scalars(select(WorkflowDef)):
                flags = _flags(row.steps or [])
                if flags != row.steps:
                    row.steps = flags
            s.add(Setting(key="_step_code_flags", value=True))
        if s.get(Setting, (GLOBAL, "_removed_publish_docs")) is None:
            # Publishing approved AS-IS documents to the monolith's base branch was removed (they are redundant once
            # the migration is done): no step publishes any more. Runs already started keep their snapshot.
            for row in s.scalars(select(WorkflowDef)):
                steps = [{k: v for k, v in st.items() if k != "publish_docs"} for st in row.steps or []]
                if steps != row.steps:
                    row.steps = steps
            s.add(Setting(key="_removed_publish_docs", value=True))
        if s.get(Setting, (GLOBAL, "_lean_code_flags_synced")) is None:
            # The lean workflow took the standard one's "Changes code" flags once, when it was added: a flag set on the
            # standard workflow since (the project's copy, or the shared one) is taken over now, for each step that
            # does a standard step's work. Steps the lean workflow already marks are left alone.
            rows = list(s.scalars(select(WorkflowDef)))
            standards = {r.project: r for r in rows if r.key == STANDARD_KEY}
            for lean in (r for r in rows if r.key == LEAN_KEY):
                standard = standards.get(lean.project) or standards.get(SHARED)
                code = {st["key"]: st["code"] for st in (standard.steps if standard else [])
                        if st.get("kind") == "agent" and st.get("code")}
                steps = [{**st, "code": code.get(st["key"]) or code.get(_LEAN_CODE_FROM.get(st["key"], ""))}
                         if st.get("kind") == "agent" and not st.get("code")
                         and (code.get(st["key"]) or code.get(_LEAN_CODE_FROM.get(st["key"], ""))) else st
                         for st in lean.steps or []]
                if steps != lean.steps:
                    lean.steps = steps
            s.add(Setting(key="_lean_code_flags_synced", value=True))
        if s.get(Setting, (GLOBAL, "_added_lean_workflow")) is None:
            if s.get(WorkflowDef, (SHARED, LEAN_KEY)) is None:
                standard = s.get(WorkflowDef, (SHARED, STANDARD_KEY))
                s.add(WorkflowDef(project=SHARED, key=LEAN_KEY, name=LEAN_NAME, description=LEAN_DESCRIPTION,
                                  steps=_lean_steps(standard.steps if standard is not None else [])))
            s.add(Setting(key="_added_lean_workflow", value=True))
        if s.get(Setting, (GLOBAL, "_lean_dependency_step")) is None:
            # Analysis's dependency work moved to its own step, Domain dependencies, right after it: every stored lean
            # workflow (shared, and projects' copies) gets the step, its gate reviews it, and Modulith design reads it.
            for lean in s.scalars(select(WorkflowDef).where(WorkflowDef.key == LEAN_KEY)):
                steps = _with_dependency_step(lean.steps or [])
                if steps != lean.steps:
                    lean.steps = steps
                    if lean.description == _LEAN_DESCRIPTION_V1:
                        lean.description = LEAN_DESCRIPTION
            s.add(Setting(key="_lean_dependency_step", value=True))
        if s.get(Setting, (GLOBAL, "_lean_orchestrator_tests")) is None:
            # The domain service is approved with its acceptance suite before the orchestrator service is built, and
            # the orchestrator gets an acceptance suite and a gate of its own. Stored lean workflows still in the
            # built-in order take the new one, keeping their steps' settings; one someone reordered is left alone.
            for lean in s.scalars(select(WorkflowDef).where(WorkflowDef.key == LEAN_KEY)):
                keys = [st.get("key") for st in lean.steps or []]
                if keys == _LEAN_V2_KEYS:
                    lean.steps = _with_orchestrator_tests(lean.steps)
                    if lean.description in (_LEAN_DESCRIPTION_V1, _LEAN_DESCRIPTION_V2):
                        lean.description = LEAN_DESCRIPTION
            s.add(Setting(key="_lean_orchestrator_tests", value=True))
        if s.get(Setting, (GLOBAL, "_lean_orchestrator_tests_custom")) is None:
            # A lean workflow someone changed (not the built-in order) still gets the orchestrator's acceptance suite,
            # without anything moved: right after Orchestrator microservice, reviewed by the gate that reviews it.
            for lean in s.scalars(select(WorkflowDef).where(WorkflowDef.key == LEAN_KEY)):
                steps = _with_orchestrator_tests_step(lean.steps or [])
                if steps != lean.steps:
                    lean.steps = steps
                    log.info("Added Orchestrator acceptance tests to the %s lean workflow, after Orchestrator "
                             "microservice (its own order kept)",
                             "shared" if lean.project == SHARED else f"project {lean.project}'s")
            s.add(Setting(key="_lean_orchestrator_tests_custom", value=True))
        if s.get(Setting, (GLOBAL, "_lean_operation_pages")) is None:
            # Operation pages, a documentation-only step, right after Approve design. A stored lean workflow gets it
            # there, whatever else was changed in it; nothing else moves.
            for lean in s.scalars(select(WorkflowDef).where(WorkflowDef.key == LEAN_KEY)):
                steps = _with_operation_pages_step(lean.steps or [])
                if steps != lean.steps:
                    lean.steps = steps
                    if lean.description in (_LEAN_DESCRIPTION_V1, _LEAN_DESCRIPTION_V2, _LEAN_DESCRIPTION_V3):
                        lean.description = LEAN_DESCRIPTION
                    log.info("Added Operation pages to the %s lean workflow, after Approve design",
                             "shared" if lean.project == SHARED else f"project {lean.project}'s")
            s.add(Setting(key="_lean_operation_pages", value=True))
        if s.get(Setting, (GLOBAL, "_lean_allocation_checklist")) is None:
            # The dependency step now writes the functional allocation, which the analysis gate approves: a gate still
            # holding the built-in checklist gets its sign-off item. An edited checklist is left alone.
            for lean in s.scalars(select(WorkflowDef).where(WorkflowDef.key == LEAN_KEY)):
                steps = [{**st, "checklist": list(LEAN_ANALYSIS_CHECKLIST)}
                         if st.get("kind") == "gate" and list(st.get("checklist") or []) == list(
                             LEAN_ANALYSIS_CHECKLIST_V1) else st for st in lean.steps or []]
                if steps != lean.steps:
                    lean.steps = steps
            s.add(Setting(key="_lean_allocation_checklist", value=True))
        if s.get(Setting, (GLOBAL, "_lean_allocation_gate_description")) is None:
            # The analysis gate's description now asks the reviewer to settle the functional allocation before
            # approving: a gate still holding the built-in description gets it. An edited description is left alone.
            current = LEAN.by_key["gate_analysis"].description
            for lean in s.scalars(select(WorkflowDef).where(WorkflowDef.key == LEAN_KEY)):
                steps = [{**st, "description": current}
                         if st.get("kind") == "gate" and st.get("description") == _LEAN_GATE_ANALYSIS_V1 else st
                         for st in lean.steps or []]
                if steps != lean.steps:
                    lean.steps = steps
            s.add(Setting(key="_lean_allocation_gate_description", value=True))


# The lean workflow's steps before the orchestrator got its own acceptance suite and gate.
_LEAN_V2_KEYS = ["analysis", "dependency_analysis", "gate_analysis", "modulith_design", "gate_design",
                 "modular_monolith", "monolith_orchestrator", "microservice_scaffold", "orchestrator_service",
                 "independent_tests", "gate_tests", "modernise_and_test", "monolith_integration", "gate_release"]


def _with_orchestrator_tests(steps: list[dict]) -> list[dict]:
    """A stored lean workflow in the built-in order, in the new one: the stored steps keep their settings (code, uses;
    a gate its title, description, reviews and checklist, where someone changed them); the tests gate no longer reviews
    the orchestrator service, which has its own gate now; Orchestrator acceptance tests changes code where Orchestrator
    microservice does."""
    stored = {st["key"]: st for st in steps}
    old_tests = STANDARD.by_key["gate_tests"]  # the lean workflow's tests gate was the standard one's
    out = []
    for st in steps_of(LEAN):
        own = stored.get(st["key"])
        if st["kind"] == "gate" and own is not None:
            if st["key"] == "gate_tests":
                kept = {k: own[k] for k in ("title", "description") if own.get(k) and own[k] != getattr(old_tests, k)}
                reviews = [k for k in own.get("reviews") or [] if k != "orchestrator_service"]
                st = {**st, **kept, "reviews": reviews or st["reviews"]}
            else:
                st = {**st, **{k: own[k] for k in ("title", "description", "reviews") if own.get(k)}}
            st = {**st, "checklist": own.get("checklist") or st["checklist"]}
        elif own is not None:
            st = own
        elif st["key"] == "orchestrator_tests" and (stored.get("orchestrator_service") or {}).get("code"):
            st = {**st, "code": stored["orchestrator_service"]["code"]}
        out.append(st)
    return out


def _with_operation_pages_step(steps: list[dict]) -> list[dict]:
    """A lean workflow with Operation pages right after Approve design (unchanged when it has the step already, or has
    no Approve design). It reads what the design steps wrote, so it is given those documents' paths."""
    keys = [st.get("key") for st in steps]
    if "operation_pages" in keys or "gate_design" not in keys:
        return steps
    uses = [k for k in ("analysis", "dependency_analysis", "modulith_design") if k in keys]
    out = []
    for st in steps:
        out.append(st)
        if st.get("kind") == "gate" and st.get("key") == "gate_design":
            out.append({"kind": "agent", "key": "operation_pages", "uses": uses, "include_content": False})
    return out


def _with_orchestrator_tests_step(steps: list[dict]) -> list[dict]:
    """A lean workflow with Orchestrator acceptance tests right after Orchestrator microservice (unchanged when it has
    it already, or has no Orchestrator microservice): changing code where that step does, and reviewed by every gate
    that reviews it. Nothing else moves."""
    keys = [st.get("key") for st in steps]
    if "orchestrator_tests" in keys or "orchestrator_service" not in keys:
        return steps
    out = []
    for st in steps:
        if st.get("kind") == "gate" and "orchestrator_service" in (st.get("reviews") or []):
            reviews = list(st["reviews"])
            reviews.insert(reviews.index("orchestrator_service") + 1, "orchestrator_tests")
            st = {**st, "reviews": reviews}
        out.append(st)
        if st.get("kind") == "agent" and st.get("key") == "orchestrator_service":
            new = {"kind": "agent", "key": "orchestrator_tests", "uses": None, "include_content": False}
            out.append({**new, "code": st["code"]} if st.get("code") else new)
    return out


def _with_dependency_step(steps: list[dict]) -> list[dict]:
    """A stored lean workflow with the Domain dependencies step after Analysis (unchanged when it has it already, or
    has no Analysis step). The analysis gate reviews it, and gets the per-audience checklist when it has none; Modulith
    design, when it reads Analysis's documents only, reads the new step's too."""
    keys = [st.get("key") for st in steps]
    if "dependency_analysis" in keys or "analysis" not in keys:
        return steps
    out = []
    for st in steps:
        if st.get("kind") == "gate" and "analysis" in (st.get("reviews") or []):
            reviews = list(st["reviews"])
            reviews.insert(reviews.index("analysis") + 1, "dependency_analysis")
            st = {**st, "reviews": reviews, "checklist": st.get("checklist") or list(LEAN_ANALYSIS_CHECKLIST)}
        elif st.get("kind") == "agent" and st.get("key") != "analysis" and "analysis" in (st.get("uses") or []):
            st = {**st, "uses": [*st["uses"], "dependency_analysis"]}
        out.append(st)
        if st.get("kind") == "agent" and st.get("key") == "analysis":
            out.append({"kind": "agent", "key": "dependency_analysis", "uses": ["analysis"], "include_content": False})
    return out


def _lean_steps(standard: list[dict]) -> list[dict]:
    """The lean workflow's steps, with the code settings (repositories) of the stored standard workflow's steps, so a
    step that changes code works in the same repository either way."""
    code = {st["key"]: st["code"] for st in standard if st.get("kind") == "agent" and st.get("code")}
    out = []
    for st in steps_of(LEAN):
        if st["kind"] == "agent":
            source = code.get(st["key"]) or code.get(_LEAN_CODE_FROM.get(st["key"], ""))
            if source:
                st = {**st, "code": source}
        out.append(st)
    return out


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")


def validate(steps: list[dict]) -> list[dict]:
    """Check a workflow's steps and return them normalised. Gates without a key get one from their title."""
    agents = agent_store.titles()
    out: list[dict] = []
    keys: set[str] = set()
    agents_so_far: list[str] = []
    for i, step in enumerate(steps, 1):
        kind = step.get("kind")
        if kind == "agent":
            key = step.get("key")
            if key not in agents:
                raise WorkflowInvalid(f"Step {i}: unknown agent {key!r}")
            if key in agents_so_far:
                raise WorkflowInvalid(f"Step {i}: agent {agents[key][0]!r} is already in this workflow")
            uses = step.get("uses")
            if uses is not None:
                uses = list(dict.fromkeys(uses))
                late = [u for u in uses if u not in agents_so_far]
                if late:
                    raise WorkflowInvalid(f"Step {i}: {agents[key][0]!r} can only use the output of agent steps "
                                          f"before it (not {', '.join(late)})")
            agents_so_far.append(key)
            keys.add(key)
            out.append({"kind": "agent", "key": key, "uses": uses,
                        "include_content": bool(step.get("include_content")),
                        "code": _code(step.get("code"), i, agents[key][0])})
        elif kind == "gate":
            title = (step.get("title") or "").strip()
            if not title:
                raise WorkflowInvalid(f"Step {i}: an approval gate needs a title")
            key = step.get("key") or ""
            if not key:
                base = key = "gate_" + (_slug(title) or "approval")
                n = 2
                while key in keys or key in agents or any(s.get("key") == key for s in steps):
                    key, n = f"{base}_{n}", n + 1
            if not _GATE_KEY.match(key) or key in agents or key in keys:
                raise WorkflowInvalid(f"Step {i}: gate key {key!r} is invalid or already used")
            reviews = list(dict.fromkeys(step.get("reviews") or []))
            if not reviews:
                raise WorkflowInvalid(f"Step {i}: approval gate {title!r} must review at least one earlier agent step")
            late = [r for r in reviews if r not in agents_so_far]
            if late:
                raise WorkflowInvalid(f"Step {i}: approval gate {title!r} can only review agent steps before it "
                                      f"(not {', '.join(late)})")
            from app.gate_checklist import ChecklistError, clean
            try:
                checklist = clean(step.get("checklist"), f"Step {i}: approval gate {title!r}")
            except ChecklistError as e:
                raise WorkflowInvalid(str(e)) from e
            keys.add(key)
            out.append({"kind": "gate", "key": key, "title": title,
                        "description": (step.get("description") or "").strip(), "reviews": reviews,
                        "checklist": checklist})
        else:
            raise WorkflowInvalid(f"Step {i}: kind must be 'agent' or 'gate'")
    if not agents_so_far:
        raise WorkflowInvalid("A workflow needs at least one agent step")
    return out


# A step only says whether it changes code: which repository, and its base branch, differ per domain and are set in
# each domain's Agent inputs, for the step's agent (app/delivery.py step_repository).
CHANGES_CODE = {"changes_code": True}


def repository_error(repository: str) -> str | None:
    """Why a git URL or path can't be a repository, or None."""
    if not repository or repository.startswith("-") or ("://" in repository and any(c.isspace() for c in repository)):
        return "Give a git URL or path for the repository"  # a local path may have spaces (Windows user folders)
    if "://" in repository:
        parts = urlsplit(repository)
        if not parts.netloc or parts.path.strip("/") == "":
            return (f"{repository!r} isn't a complete repository URL; give the host and the repository, e.g. "
                    "https://github.com/acme/broker-service.git")
    return None


def _code(code: dict | None, i: int, title: str) -> dict | None:
    """A step's code setting, cleaned: None (documents only) or CHANGES_CODE."""
    if not code:
        return None
    if str(code.get("repository") or "").strip() or str(code.get("base_branch") or "").strip():
        raise WorkflowInvalid(f"Step {i}: {title!r}: a step only says it changes code; the repository and its base "
                              "branch are set in each domain's Agent inputs")
    return dict(CHANGES_CODE)


def _flags(steps: list[dict]) -> list[dict]:
    """Steps saved when they named a repository (a URL, a {domain} template or a kind) and a base branch: the flag."""
    return [{**st, "code": dict(CHANGES_CODE)} if st.get("kind") == "agent" and st.get("code") else st for st in steps]


def code_agents(project: str | None = None, workflows: list[str] | None = None) -> dict[str, list[str]]:
    """The agents whose step changes code in one of the project's migration workflows (only `workflows`, when given):
    agent key -> workflow names. Each domain sets their repository (Agent inputs)."""
    out: dict[str, list[str]] = {}
    with session_scope() as s:
        for row, _custom in _effective_rows(s, project or projects.current_or_none()):
            if (row.scope or "operation") != "operation" or (workflows is not None and row.key not in workflows):
                continue
            for st in row.steps or []:
                if st.get("kind") == "agent" and st.get("code"):
                    out.setdefault(st["key"], []).append(row.name)
    return out


def resolve(steps: list[dict], agents: dict[str, tuple[str, str]] | None = None) -> Workflow:
    """Stage definitions for a workflow's steps, with agent titles from the library (`agents`: agent_store.titles(),
    when the caller has them already)."""
    agents = agent_store.titles() if agents is None else agents
    stages = []
    for step in steps:
        if step["kind"] == "agent":
            title, description = agents.get(step["key"], (step["key"], ""))
            uses = step.get("uses")
            stages.append(StageDef(step["key"], title, "agent", description, uses=None if uses is None else tuple(uses),
                                   include_content=bool(step.get("include_content")), code=step.get("code") or None))
        else:
            stages.append(StageDef(step["key"], step["title"], "gate", step.get("description", ""),
                                   tuple(step["reviews"]), checklist=tuple(step.get("checklist") or ())))
    return Workflow(stages)


def _as_dict(row: WorkflowDef, customised: bool = False,
             agents: dict[str, tuple[str, str]] | None = None) -> dict[str, Any]:
    from app.delivery import git_settings
    out = {"key": row.key, "name": row.name, "description": row.description, "steps": row.steps,
           "scope": row.scope or "operation", "library": "shared" if row.project == SHARED else "project",
           "customised": customised, "stages": resolve(row.steps, agents).to_dicts(), "created_at": row.created_at,
           "updated_at": row.updated_at}
    return {**out, "git": git_settings({"scope": out["scope"], "git": row.git})}


def _effective_rows(s, project: str | None) -> list[tuple[WorkflowDef, bool]]:
    """(row, customised) for the workflows a project uses: shared ones, replaced by its copies, plus its own."""
    rows = {r.key: r for r in s.scalars(select(WorkflowDef).where(WorkflowDef.project == SHARED))}
    shared = set(rows)
    if project:
        for r in s.scalars(select(WorkflowDef).where(WorkflowDef.project == project)):
            rows[r.key] = r
    return [(r, r.project != SHARED and r.key in shared) for r in sorted(rows.values(), key=lambda r: r.created_at)]


def _effective(s, key: str, project: str | None) -> WorkflowDef | None:
    return (s.get(WorkflowDef, (project, key)) if project else None) or s.get(WorkflowDef, (SHARED, key))


def browse(of: str, visible: list[str]) -> list[dict[str, Any]]:
    """Workflows to look through, beyond the current project: those a project uses (`of` = its key: the shared ones,
    replaced by its copies, plus its own), or every workflow (`of` = "all": the shared ones and each project's own and
    copies). `visible`: the projects the user may see. Each has `owner` (the project it belongs to, None for a shared
    one) and `runs` (how many runs use it there)."""
    with session_scope() as s:
        if of == "all":
            found = list(s.scalars(select(WorkflowDef).where(WorkflowDef.project.in_([SHARED, *visible]))
                                   .order_by(WorkflowDef.project != SHARED, WorkflowDef.project,
                                             WorkflowDef.created_at)))
            shared = {r.key for r in found if r.project == SHARED}
            rows = [(r, r.project != SHARED and r.key in shared) for r in found]
        else:
            rows = _effective_rows(s, of)
        # How many runs use each workflow in each project: one query, not one per workflow
        projects_counted = visible if of == "all" else sorted({of, *(r.project for r, _ in rows if r.project != SHARED)})
        counts: dict[tuple[str, str], int] = {}
        if projects_counted:
            counts = {(p, w): n for p, w, n in s.execute(
                select(Run.project, Run.workflow, func.count()).where(Run.project.in_(projects_counted))
                .group_by(Run.project, Run.workflow))}
        out = []
        agents = agent_store.titles()  # once, not per workflow
        for row, customised in rows:
            if row.project != SHARED:
                runs = counts.get((row.project, row.key), 0)
            elif of != "all":
                runs = counts.get((of, row.key), 0)
            else:
                runs = sum(n for (p, w), n in counts.items() if w == row.key and p in visible)
            out.append({**_as_dict(row, customised, agents), "owner": None if row.project == SHARED else row.project,
                        "runs": runs})
        return out


def _effective_dicts(project: str | None) -> list[dict[str, Any]]:
    """The workflows a project uses, as list_all gives them. Shared and read on most requests (cached until a workflow
    or an agent changes: their titles are in the stages): callers copy what they hand out."""
    def load() -> list[dict[str, Any]]:
        agents = agent_store.titles(project)  # once, not per workflow
        with session_scope() as s:
            return [_as_dict(r, c, agents) for r, c in _effective_rows(s, project)]

    return cache.cached("workflows", ("workflows", "agents"), project, load, copy_result=False)


def list_all() -> list[dict[str, Any]]:
    return copy.deepcopy(_effective_dicts(projects.current_or_none()))


def get(key: str) -> dict[str, Any]:
    """The workflow the current project uses under this key: its own copy, else the shared one."""
    found = next((w for w in _effective_dicts(projects.current_or_none()) if w["key"] == key), None)
    if found is None:
        raise KeyError(key)
    return copy.deepcopy(found)


def _target(library: str) -> str:
    return SHARED if library == "shared" else projects.current()


def create(key: str, name: str, description: str, steps: list[dict], scope: str = "operation",
           library: str = "shared", git: dict | None = None) -> dict[str, Any]:
    steps = validate(steps)
    target = _target(library)
    with session_scope() as s:
        if s.get(WorkflowDef, (SHARED, key)) is not None or s.get(WorkflowDef, (target, key)) is not None:
            raise WorkflowInvalid(f"A workflow with key {key} already exists")
        s.add(WorkflowDef(project=target, key=key, name=name, description=description, steps=steps,
                          scope=None if scope == "operation" else scope, git=git))
    return get(key)


def update(key: str, values: dict[str, Any], library: str = "shared") -> dict[str, Any]:
    """Change the shared workflow, or the project's copy of it (made from the shared one when there is none yet)."""
    target = _target(library)
    with session_scope() as s:
        row = s.get(WorkflowDef, (target, key))
        if row is None:
            shared = s.get(WorkflowDef, (SHARED, key))
            if shared is None:
                raise KeyError(key)
            row = WorkflowDef(project=target, key=key, name=shared.name, description=shared.description,
                              steps=shared.steps, scope=shared.scope, git=shared.git)
            s.add(row)
        if values.get("steps") is not None:
            row.steps = validate(values["steps"])
        if values.get("git") is not None:
            from app.delivery import validate_git
            try:
                row.git = validate_git(values["git"])
            except ValueError as e:
                raise WorkflowInvalid(str(e)) from e
        for field in ("name", "description"):
            if values.get(field) is not None:
                setattr(row, field, values[field])
    return get(key)


def revert(key: str) -> dict[str, Any]:
    """Drop the current project's copy, going back to the shared workflow."""
    with session_scope() as s:
        if s.get(WorkflowDef, (SHARED, key)) is None:
            raise WorkflowInvalid("This workflow exists only in this project; delete it instead")
        row = s.get(WorkflowDef, (projects.current(), key))
        if row is not None:
            s.delete(row)
    return get(key)


def usage(key: str, library: str = "shared") -> dict[str, Any]:
    """What deleting the workflow would affect, and why it can't be deleted when it can't:
    {"name", "steps": agent steps, "runs": [{"id", "project", "domain", "operation", "status"}] still using it,
    "copies": projects with their own copy (deleted with the shared one), "defaults": domains defaulting to it,
    "blocked": the reason, or None}. A run uses the workflow it started with (Run.workflow) until the run is deleted
    (or its feature reset); a project's copy of a shared workflow can go, its runs then use the shared one."""
    target = _target(library)
    with session_scope() as s:
        row = s.get(WorkflowDef, (target, key))
        if row is None:
            raise KeyError(key)
        shared_remains = library != "shared" and s.get(WorkflowDef, (SHARED, key)) is not None
        query = select(Run).where(Run.workflow == key)
        if library != "shared":
            query = query.where(Run.project == target)
        runs = [] if shared_remains else [
            {"id": r.id, "project": r.project, "domain": r.domain, "operation": r.operation, "status": r.status}
            for r in s.scalars(query.order_by(Run.created_at))]
        copies = sorted({w.project for w in s.scalars(select(WorkflowDef).where(WorkflowDef.key == key,
                                                                               WorkflowDef.project != SHARED))}) \
            if library == "shared" else []
        domains = select(Domain).where(Domain.default_workflow == key)
        if library != "shared":
            domains = domains.where(Domain.project == target)
        defaults = [] if shared_remains else [d.name for d in s.scalars(domains)]
        scope = row.scope or "operation"
        blocked = None
        if library == "shared" and sum(1 for w in s.scalars(select(WorkflowDef).where(WorkflowDef.project == SHARED))
                                       if (w.scope or "operation") == scope) == 1:
            blocked = ("It is the last migration workflow, and new migrations need one" if scope == "operation" else
                       "It is the last discovery workflow of its kind")
        elif runs:
            listed = ", ".join(f"{r['domain']}/{r['operation']} ({r['status'].replace('_', ' ')})" for r in runs[:8])
            more = f" and {len(runs) - 8} more" if len(runs) > 8 else ""
            blocked = (f"{len(runs)} run(s) still use it: {listed}{more}. Delete those runs first: reset their features "
                       "on the domain's Features tab (or delete their domain), then delete the workflow")
        return {"name": row.name, "steps": sum(1 for st in row.steps if st.get("kind") == "agent"), "runs": runs,
                "copies": copies, "defaults": defaults, "blocked": blocked}


def delete(key: str, library: str = "shared") -> None:
    """Delete a workflow no run uses (see usage). Domains defaulting to it lose the default."""
    target = _target(library)
    found = usage(key, library)
    if found["blocked"]:
        raise WorkflowInvalid(f"The {found['name']} workflow can't be deleted: {found['blocked']}.")
    with session_scope() as s:
        row = s.get(WorkflowDef, (target, key))
        if row is None:
            raise KeyError(key)
        # Project defaults pointing at it go back to the next one down (default_for), where it is gone: everywhere
        # for a shared one; for a project's own, unless a shared one with its key remains.
        gone_for_project = library != "shared" and s.get(WorkflowDef, (SHARED, key)) is None
        for setting in s.scalars(select(Setting).where(Setting.key == PROJECT_DEFAULT)):
            if setting.value == key and (library == "shared" or (gone_for_project and setting.project == target)):
                setting.value = ""
        if library == "shared":
            s.query(Domain).filter(Domain.default_workflow == key).update({Domain.default_workflow: None})
            s.query(WorkflowDef).filter(WorkflowDef.key == key).delete(synchronize_session=False)
        else:
            if s.get(WorkflowDef, (SHARED, key)) is None:  # a project-only workflow: its domains lose the default
                s.query(Domain).filter(Domain.project == target, Domain.default_workflow == key).update(
                    {Domain.default_workflow: None})
            s.delete(row)


def using_agent(agent_key: str) -> list[str]:
    """Names of the workflows (of the current project) with a step for this agent."""
    with session_scope() as s:
        return [w.name for w, _ in _effective_rows(s, projects.current_or_none())
                if any(st["kind"] == "agent" and st["key"] == agent_key for st in w.steps)]


def scope_of(key: str) -> str | None:
    with session_scope() as s:
        row = _effective(s, key, projects.current_or_none())
        return None if row is None else row.scope or "operation"


def domain_workflows(domain: Domain) -> list[dict]:
    """The migration workflows a domain uses: its default (the domain's, else the project's), then those of its earlier
    runs, latest first. The built-in fallback (the standard) only counts when nothing else says: a domain whose runs
    all used another workflow doesn't use the standard. [{"key", "name", "agents": [agent keys, in order],
    "code_agents": [those whose step changes code]}]."""
    explicit = domain.default_workflow or _project_default(domain.project)
    with session_scope() as s:
        ran = [w for w in s.scalars(select(Run.workflow).where(Run.project == domain.project, Run.domain == domain.key,
                                                              (Run.scope.is_(None)) | (Run.scope == "operation"))
                                    .order_by(Run.created_at.desc())) if w]
    keys = ([default_for(domain)] if explicit or not ran else []) + ran
    keys = [k for k in keys if k]
    out = []
    known = {w["key"]: w for w in _effective_dicts(projects.current_or_none())}  # one read for all of them
    for key in dict.fromkeys(keys):
        wf = known.get(key)
        if wf is None:
            continue  # deleted since
        agents = [st["key"] for st in wf["steps"] if st.get("kind") == "agent"]
        from app.modulith_scope import SKIPPABLE
        code = [st["key"] for st in wf["steps"] if st.get("kind") == "agent" and st.get("code")]
        # A step skipped for domain-only features (the orchestrator, linked contracts) needs its repository only when
        # a cross-domain feature runs it: optional on the domain, asked for by the step itself.
        from app.delivery import MONOLITH_AGENTS, REPOSITORY_FROM
        from app.domain_modules import REPOSITORY_HINTS
        out.append({"key": key, "name": wf["name"], "agents": agents, "code_agents": code,
                    "when_needed": [k for k in code if k in SKIPPABLE],
                    # always the project's monolith: no repository to set
                    "monolith_agents": [k for k in code if k in MONOLITH_AGENTS],
                    # without a repository of its own, the agent works in this other agent's
                    "repository_from": {k: REPOSITORY_FROM[k] for k in code if k in REPOSITORY_FROM},
                    "hints": {k: REPOSITORY_HINTS[k] for k in code if k in REPOSITORY_HINTS}})
    return out


def _project_default(project: str) -> str | None:
    return settings_store.get_project(project).get(PROJECT_DEFAULT) or None  # cached


def default_for(domain: Domain | None, scope: str = "operation") -> str | None:
    """The workflow a new run of this scope uses: for migrations the domain's default, else the project's (Project
    settings), else the built-in one; otherwise the first one created."""
    project = projects.current_or_none()
    keys = [w["key"] for w in _effective_dicts(project) if w["scope"] == scope]  # in creation order, as before
    if scope == "operation" and domain is not None and domain.default_workflow in keys:
        return domain.default_workflow
    if scope == "operation" and project:
        stored = _project_default(project)
        if stored in keys:
            return stored
    preferred = STANDARD_KEY if scope == "operation" else DISCOVERY[scope][0]
    return preferred if preferred in keys else (keys[0] if keys else None)
