"""Workflow definitions: an ordered list of agent stages and human approval gates. Order is the order of the graph.

Workflows are edited on the Workflows page (see app/workflow_store.py); each run keeps a snapshot of the workflow it
started with. STANDARD is the built-in migration workflow, seeded on first start and used by runs created before
workflows were editable. BOUNDED_CONTEXTS and DOMAIN_FEATURES are the built-in discovery workflows that come before
any migration: find the monolith's bounded contexts, then list each domain's features.
"""

from collections.abc import Iterable
from dataclasses import asdict, dataclass, field


@dataclass(frozen=True)
class StageDef:
    key: str
    title: str
    kind: str  # agent | gate
    description: str
    reviews: tuple[str, ...] = field(default_factory=tuple)  # gates only: agent stages this gate reviews
    # Agents only: earlier agent stages whose documents this stage receives. None = all earlier agent stages.
    uses: tuple[str, ...] | None = None
    include_content: bool = False  # agents only: put those documents' contents in the prompt, not just their paths
    # Agents only: the step changes code, in {"repository": "" (the project's monolith) | git URL ({domain} filled
    # in), "base_branch": ""}. None: it writes documents only (it still reads the monolith).
    code: dict | None = field(default=None, hash=False, compare=False)
    # Agents only, runs started before it was removed: once approved, the step's documents were published to the
    # monolith. Kept so their workflow snapshots still load; nothing publishes any more (graph.make_publish_node).
    publish_docs: bool = False
    # Gates only: items the approver ticks before approving (app/gate_checklist.py).
    checklist: tuple[str, ...] = field(default_factory=tuple, hash=False, compare=False)

    def to_dict(self) -> dict:
        return {**asdict(self), "reviews": list(self.reviews),
                "uses": None if self.uses is None else list(self.uses), "checklist": list(self.checklist)}

    @classmethod
    def from_dict(cls, d: dict) -> "StageDef":
        uses = d.get("uses")
        return cls(key=d["key"], title=d["title"], kind=d["kind"], description=d.get("description", ""),
                   reviews=tuple(d.get("reviews") or ()), uses=None if uses is None else tuple(uses),
                   include_content=bool(d.get("include_content")), code=d.get("code") or None,
                   publish_docs=bool(d.get("publish_docs")), checklist=tuple(d.get("checklist") or ()))


# The approver's sign-off on functional-allocation.yaml, at the gate that reviews the dependency step.
ALLOCATION_CHECK = "Architect: functional allocation reviewed (domain, orchestrator or event handler per functionality)"


class Workflow:
    def __init__(self, stages: Iterable[StageDef]):
        self.stages = tuple(stages)
        self.by_key = {s.key: s for s in self.stages}
        self.keys = [s.key for s in self.stages]

    @classmethod
    def from_dicts(cls, stages: list[dict]) -> "Workflow":
        return cls(StageDef.from_dict(d) for d in stages)

    def to_dicts(self) -> list[dict]:
        return [s.to_dict() for s in self.stages]

    @property
    def agent_keys(self) -> list[str]:
        return [s.key for s in self.stages if s.kind == "agent"]

    def next_stage(self, key: str) -> str | None:
        i = self.keys.index(key)
        return self.keys[i + 1] if i + 1 < len(self.keys) else None

    def agents_before(self, key: str) -> list[str]:
        return [s.key for s in self.stages[:self.keys.index(key)] if s.kind == "agent"]

    def inputs_of(self, key: str) -> list[str]:
        """Earlier agent stages whose documents this stage receives, in workflow order."""
        earlier = self.agents_before(key)
        uses = self.by_key[key].uses
        return earlier if uses is None else [k for k in earlier if k in uses]


STANDARD = Workflow((
    StageDef("as_is_doc", "AS-IS documentation", "agent",
             "Trace JSP → Controller → Service → DAO → iBatis SQL and document the current behaviour."),
    StageDef("deep_dive", "Deep dive", "agent",
             "Business rules, edge cases, exception paths, cross-domain calls and a test scenario catalogue."),
    # Find what this feature depends on and where each of its functionalities goes, approved (and amended) with the
    # analysis, before the Modulith design defines the contracts and designs the domain and the orchestrator on it.
    StageDef("domain_dependencies", "Cross-domain dependency finder", "agent",
             "For this feature, find exactly which other domains it calls, reads, writes or is called by, down to "
             "the service, DAO and table, and where each of its functionalities goes (domain, orchestrator or "
             "event handler).", uses=("as_is_doc", "deep_dive")),
    StageDef("gate_analysis", "Approve analysis", "gate",
             "Review the AS-IS documentation, the deep dive and the dependencies, with the scope decision and the "
             "functional allocation (change a placement in its table before approving: the design follows it).",
             ("as_is_doc", "deep_dive", "domain_dependencies")),
    StageDef("linked_domain_contracts", "Modulith design: Linked-domain contracts", "agent",
             "Define the contracts this feature needs from each linked domain (API, event or command), with the "
             "temporary monolith binding that provides each until the domain is migrated.",
             uses=("deep_dive", "domain_dependencies")),
    StageDef("domain_design", "Modulith design: Domain", "agent",
             "Design the feature's domain inside the monolith on the same stack, without changing the database or "
             "the UI.", uses=("as_is_doc", "deep_dive", "domain_dependencies", "linked_domain_contracts")),
    StageDef("orchestrator_design", "Modulith design: Orchestrator", "agent",
             "Design how the feature keeps working as is while other domains are not ready, and how it moves from "
             "their existing services to the contracts.",
             uses=("domain_dependencies", "linked_domain_contracts", "domain_design")),
    StageDef("integration_design", "Cross-domain integration design", "agent",
             "Decide how each cross-domain interaction is handled: API, event, saga, read model or deferred."),
    StageDef("gate_design", "Approve design", "gate",
             "Review the linked-domain contracts, the domain and orchestrator designs (each with its own OpenAPI) "
             "and the cross-domain integration decisions.",
             ("linked_domain_contracts", "domain_design", "orchestrator_design", "integration_design")),
    StageDef("modular_monolith", "Module in monolith", "agent",
             "Extract a Java 8 / Spring 3 / iBatis module shaped like the future microservice."),
    StageDef("monolith_orchestrator", "Orchestrator in monolith", "agent",
             "Cross-domain features only: build the feature's orchestrator as its own Java module in the monolith "
             "(controller → orchestrator → domain module). It sequences the domain API and the calls to other "
             "domains, and holds no database access."),
    StageDef("microservice_scaffold", "Spring Boot microservice", "agent",
             "Lift the module into its own service (same Spring 3.2 / iBatis stack, executable jar) exposing the approved REST "
             "contract; code and SQL copied unchanged."),
    StageDef("orchestrator_service", "Orchestrator microservice", "agent",
             "Only when the feature has an orchestrator: lift the orchestrator module into its own Spring Boot "
             "service. It calls the domain microservice and the other domains over their APIs, and holds no "
             "database."),
    StageDef("independent_tests", "Independent tests", "agent",
             "A black-box acceptance suite of the domain service, for the scenarios the domain owns (every scenario "
             "when the design allocates none), in its own module of the domain service's repository: it calls the "
             "running service over HTTP, so it runs unchanged before and after modernisation."),
    StageDef("gate_tests", "Approve tests", "gate",
             "Review the module, microservice and scenario coverage.",
             ("modular_monolith", "monolith_orchestrator", "microservice_scaffold", "orchestrator_service",
              "independent_tests")),
    StageDef("modernise", "Modernisation", "agent",
             "Java 25, Spring Boot 4, iBatis → Spring Data JPA on the existing tables, code improvements."),
    StageDef("service_tests", "Service tests", "agent",
             "JUnit 5 unit and integration tests on the modernised service (Spring Boot test slices, the existing "
             "schema). Adds tests only."),
    StageDef("monolith_integration", "Monolith integration", "agent",
             "REST client and feature flag in the monolith to switch between module and microservice."),
    StageDef("gate_release", "Approve release", "gate",
             "Final review of the modernised service, its service tests and the monolith integration.",
             ("modernise", "service_tests", "monolith_integration")),
))

BOUNDED_CONTEXTS = Workflow((
    StageDef("bounded_contexts", "Bounded contexts", "agent",
             "Find the monolith's bounded contexts: what each one does, the packages and tables it owns, and where "
             "its code starts."),
    StageDef("gate_bounded_contexts", "Approve bounded contexts", "gate",
             "Review the bounded contexts. Approving adds new ones as domains and fills in their ownership.",
             ("bounded_contexts",)),
))

DOMAIN_FEATURES = Workflow((
    StageDef("domain_features", "Domain features", "agent",
             "List every feature of the domain, with its entry points, tables and calls to other domains."),
    StageDef("gate_features", "Approve feature list", "gate",
             "Review the feature list. Approving makes these features available to migrate.", ("domain_features",)),
))

# The lean migration workflow: the same migration with fewer agents. Analysis, design and modernisation each run as one
# agent instead of several that re-read the same code; the steps that change code, their guardrails and the documents
# they read and write are the standard workflow's. A domain switches to it by making it its default workflow.
# Documents steps built from another step's documents: when a reviewer amends that step ("only the requested change"),
# they follow it, if the change touched what they read (orchestrator/graph.py). Other steps stay as they are.
FOLLOWS_DOCUMENTS = {"dependency_analysis": ("analysis",), "domain_dependencies": ("as_is_doc", "deep_dive")}
# The Lean workflow's analysis gate: one sign-off per audience of the analysis's documents.
LEAN_ANALYSIS_CHECKLIST_V1 = ("Architect: as-is.md and the domain dependencies reviewed",
                              "Test lead: test-scenarios.md reviewed",
                              "Business owner or BA: functional-spec.md reviewed")
LEAN_ANALYSIS_CHECKLIST = (*LEAN_ANALYSIS_CHECKLIST_V1[:1], ALLOCATION_CHECK, *LEAN_ANALYSIS_CHECKLIST_V1[1:])

LEAN = Workflow((
    StageDef("analysis", "Analysis", "agent",
             "One pass from the entry points down to the SQL, written for three audiences: the AS-IS documentation "
             "(architects and developers), the functional specification (business users and analysts) and the test "
             "scenarios (the test team)."),
    StageDef("dependency_analysis", "Domain dependencies", "agent",
             "Exactly which other domains the feature depends on, and the scope decision (domain-only or "
             "cross-domain), from the analysis's trace and specification plus targeted searches of the code.",
             uses=("analysis",)),
    StageDef("gate_analysis", "Approve analysis", "gate",
             "Review the AS-IS documentation, the functional specification, the test scenarios and the domain "
             "dependencies, including the scope decision (domain-only or cross-domain) and the functional allocation "
             "(change a placement in its table before approving: the design follows it).",
             ("analysis", "dependency_analysis"), checklist=LEAN_ANALYSIS_CHECKLIST),
    StageDef("modulith_design", "Modulith design", "agent",
             "Design the feature's domain inside the monolith, the contracts with the domains it depends on, the "
             "orchestrator and each cross-domain interaction, in one design, without changing the database or the UI.",
             uses=("analysis", "dependency_analysis")),
    StageDef("gate_design", "Approve design", "gate",
             "Review the domain design with its API (openapi.yaml), the linked-domain contracts, the orchestrator "
             "design with its own API (orchestrator-openapi.yaml, when it has one) and the cross-domain integration "
             "decisions, all following the approved functional allocation.", ("modulith_design",)),
    StageDef("operation_pages", "Operation pages", "agent",
             "Documentation only, after the design is approved: one page per REST operation of the feature in the "
             "architecture team's Confluence layout (status, technical specs, and a steps table that says, for every "
             "step of the Monolith's code, where it goes once migrated and why). Written as Markdown to paste.",
             uses=("analysis", "dependency_analysis", "modulith_design")),
    *(STANDARD.by_key[k] for k in ("modular_monolith", "monolith_orchestrator", "microservice_scaffold",
                                   "independent_tests")),
    # The domain service is approved with its acceptance suite before the orchestrator service is built on it.
    StageDef("gate_tests", "Approve domain service", "gate",
             "Review the domain module (and the orchestrator module, when the feature has one), the lifted domain "
             "service and its acceptance suite, with the domain's functional coverage.",
             ("modular_monolith", "monolith_orchestrator", "microservice_scaffold", "independent_tests")),
    STANDARD.by_key["orchestrator_service"],
    StageDef("orchestrator_tests", "Orchestrator acceptance tests", "agent",
             "Cross-domain features with an orchestrator only: a black-box acceptance suite in the orchestrator "
             "service's repository, run against the orchestrator service and the real domain service, other domains "
             "stubbed."),
    StageDef("gate_orchestrator", "Approve orchestrator service", "gate",
             "Review the orchestrator service and its acceptance suite, with the orchestrator's functional coverage. "
             "Passes by itself when the feature has no orchestrator.", ("orchestrator_service", "orchestrator_tests")),
    StageDef("modernise_and_test", "Modernisation and service tests", "agent",
             "Java 25, Spring Boot 4, iBatis → Spring Data JPA on the existing tables, with the unit and integration "
             "tests of the modernised service. The acceptance suite stays unchanged."),
    STANDARD.by_key["monolith_integration"],
    StageDef("gate_release", "Approve release", "gate",
             "Final review of the modernised service with its tests and the monolith integration.",
             ("modernise_and_test", "monolith_integration")),
))

# Built-in agents that no built-in workflow uses any more. They stay in the agent library for custom workflows.
SUPERSEDED = (
    StageDef("boundary_design", "Modular monolith design", "agent",
             "Bounded context, table ownership, cross-domain dependencies and the proposed REST contract. "
             "Replaced in the Standard migration workflow by the dependency finder and the Modulith design "
             "agents."),
    StageDef("wrapper_design", "Modulith design: Wrapper", "agent",
             "REST wrappers over the existing services of the other domains this feature depends on. Replaced in "
             "the Standard migration workflow by Modulith design: Linked-domain contracts, which defines the "
             "contract first and treats the wrapper as its temporary binding."),
)

# Agent stages of every built-in workflow: the built-in agents.
BUILTIN_STAGES = {s.key: s for s in (*(s for w in (BOUNDED_CONTEXTS, DOMAIN_FEATURES, STANDARD, LEAN) for s in w.stages),
                                     *SUPERSEDED) if s.kind == "agent"}
