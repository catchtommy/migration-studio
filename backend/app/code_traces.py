"""A feature's trace links: each requirement, rule and message of its functional specification followed from the legacy
code that enforces it, through the domain module and the service that carry it, to the tests that prove it.

Built from what the feature's latest run already approved, not stored anywhere else: the specification gives the ids
and their wording; as-is.md's "Rule enforcement" and "Messages" tables name where the legacy code does each; every later
step's "Functional coverage" table names the code or test that covers each id. Those names (`LoanService.create`,
`/loan/create.do`, `LoanApiTest.rejectsLargeAmounts`) are resolved by the code graph (app/codebrain `resolve`) into
the code they point to, with its file, lines and where it stands (legacy, module, service). A name the graph doesn't
find, or a stage that ran without covering an id, is a gap the reviewer sees. Without a graph the trace still shows the
names, unresolved."""

import re

from app import functional_spec, workspace
from app.codebrain import get_codebrain
from app.functional_spec import (AS_IS_FILE, COVERAGE_STEPS, SCENARIOS_FILE, SPEC_FILE, _enforcement, _messages_section,
                                 _row_ids, _section, _spec_section, coverage_rows, scenarios, spec_ids)

NAME = re.compile(r"`([^`\n]{2,200})`")
# Where each step's covering code stands: what the column of the trace it fills is called
COLUMN = {"modular_monolith": "module", "monolith_orchestrator": "module", "microservice_scaffold": "service",
          "orchestrator_service": "service", "modernise_and_test": "service", "independent_tests": "tests",
          "orchestrator_tests": "tests", "monolith_integration": "integration"}
COLUMNS = ("legacy", "module", "service", "tests")
# Which side of the migration each column's code is in: the monolith (its module, the integration) or the services
SIDE = {"module": "monolith", "integration": "monolith", "service": "service", "tests": "service"}
SECTION_OF = {"FR": 5, "BR": 6, "MSG": 9}
# as-is.md's columns that name code (its format: agents/defaults.py): Rule enforcement
# | BR id | Enforced in | Code location | Condition as implemented | What the code does |, and Messages
# | MSG id | Kind | Trigger | Produced by (code location) | View or message key |
CODE_LOCATION, PRODUCED_BY = 2, 3


def _names(cells: list[str]) -> list[str]:
    """The code names a row gives: its `backticked` spans, but ids and plain words (`ui`, `server`)."""
    out = []
    for cell in cells[1:]:
        for name in NAME.findall(cell):
            name = re.sub(r":\d+(-\d+)?$", "", name.strip())  # File.java:120 → the file
            if functional_spec.ID.fullmatch(name) or " " in name or len(name) < 3:
                continue
            if "." in name or "/" in name or "#" in name or name[:1].isupper():
                out.append(name.strip())
    return out


def _text(spec: str, id_: str) -> str:
    number = SECTION_OF.get(functional_spec.kind(id_))
    for found, cells in _row_ids(_spec_section(spec, number)) if number else []:
        if found == id_:
            return next((c for c in cells[1:] if c), "")
    return ""


def latest_run(project: str, domain: str, key: str) -> str | None:
    from app.run_cleanup import feature_runs
    from app.db.models import Run
    from app.db.session import session_scope

    ids = feature_runs(project, domain, key)
    if not ids:
        return None
    with session_scope() as s:
        runs = [s.get(Run, i) for i in ids]
        return max(runs, key=lambda r: r.created_at).id


def merged_sides(run_id: str) -> dict[str, bool]:
    """Whether the run's code is merged, per side: the monolith (its monolith merge request) and the services (any of
    their pull requests). The graph holds merged code only: until then the run's module, service and tests aren't in
    it, which isn't a gap. Repositories on no platform the Studio reads can't say: taken as not merged."""
    from app import delivery
    from app.db.models import Run
    from app.db.session import session_scope

    with session_scope() as s:
        run = s.get(Run, run_id)
        if run is None:
            return {"monolith": False, "service": False}
        monolith = (delivery.run_repository(run) or (run.legacy or {}).get("url") or "").rstrip("/").removesuffix(".git")
        records = list(((run.delivery or {}).get("repos") or {}).values())

    def side(record: dict) -> str:
        url = (record.get("repository") or "").rstrip("/").removesuffix(".git")
        return "monolith" if monolith and url == monolith else "service"

    merged = {"monolith": False, "service": False}
    for record in records:
        if (record.get("pull_request") or {}).get("state") == "merged":
            merged[side(record)] = True
    return merged


def build(project: str, domain: str, key: str) -> dict:
    run_id = latest_run(project, domain, key)
    if run_id is None:
        return {"available": False, "message": f"{domain}/{key} has no migration run yet", "items": []}
    folder = f".migration/{domain}/{key}"
    docs = {path.rsplit("/", 1)[-1]: text for path, text in workspace.effective_documents(run_id).items()
            if path.startswith(folder + "/")}
    spec = docs.get(SPEC_FILE)
    if not spec:
        return {"available": False, "run_id": run_id, "items": [],
                "message": "The feature's functional specification isn't written yet (Analysis)"}
    ids = [i for k in ("FR", "BR", "MSG") for i in spec_ids(spec).get(k, [])]
    legacy: dict[str, list[str]] = {}
    as_is = docs.get(AS_IS_FILE) or ""
    # Only the columns that say where the code is: a rule's "Code location", a message's "Produced by". The others
    # hold conditions and message keys (`MAX_AMOUNT`, `error.loan.amount`), which aren't code to look for.
    for table, column in ((_section(as_is, "rule enforcement"), CODE_LOCATION), (_messages_section(as_is), PRODUCED_BY)):
        for id_, cells in _row_ids(table or []):
            where = cells[column] if len(cells) > column else ""
            legacy.setdefault(id_, []).extend(_names(["", where]))
    where = _enforcement(as_is)
    covered: dict[str, dict[str, list[str]]] = {}
    ran: set[str] = set()
    for step, (document, _owners, _kinds) in COVERAGE_STEPS.items():
        rows = coverage_rows(docs.get(document))
        if docs.get(document) is not None:
            ran.add(COLUMN[step])
        for row in rows:
            if row["covered"]:
                covered.setdefault(row["id"], {}).setdefault(COLUMN[step], []).extend(_names(["", row["by"]]))
    tested = {}
    for ts, sc in scenarios(docs.get(SCENARIOS_FILE) or "").items():
        for id_ in sc["covers"]:
            tested.setdefault(id_, []).append(ts)

    names = sorted({n for v in legacy.values() for n in v} |
                   {n for c in covered.values() for v in c.values() for n in v})
    resolved, graph_sha, message = {}, None, ""
    if names:
        result = get_codebrain(project).resolve(project, names)
        if result.available:
            resolved, graph_sha = {k: [n.model_dump() for n in v] for k, v in result.found.items()}, result.graph_sha
        else:
            message = result.message

    merged = merged_sides(run_id)

    def column(id_: str, kind_: str) -> list[dict]:
        found = legacy.get(id_, []) if kind_ == "legacy" else covered.get(id_, {}).get(kind_, [])
        out = []
        for n in dict.fromkeys(found):
            ok = n in resolved and bool(resolved[n])
            # this run's own code, not merged yet: the graph can't have it (no gap)
            pending = bool(resolved) and not ok and kind_ in SIDE and not merged[SIDE[kind_]]
            out.append({"name": n, "nodes": resolved.get(n), "resolved": ok, "pending": pending})
        return out

    items = []
    for id_ in ids:
        row = {"id": id_, "kind": functional_spec.kind(id_), "text": _text(spec, id_),
               "enforced_in": (where.get(id_) or {}).get("where") or None,
               "scenarios": tested.get(id_, []), **{c: column(id_, c) for c in COLUMNS},
               "integration": column(id_, "integration"), "gaps": []}
        if row["enforced_in"] == "ui" and not row["legacy"]:
            pass  # enforced in the pages: nothing on the server to name
        elif not row["legacy"] and row["kind"] != "FR":
            row["gaps"].append("as-is.md names no legacy code for it")
        for c, gap in (("module", "nothing in the module covers it yet"),
                       ("service", "nothing in the service covers it yet"), ("tests", "no test covers it yet")):
            if c in ran and not row[c]:
                row["gaps"].append(gap)
        if resolved:
            row["gaps"] += [f"`{e['name']}` isn't in the code graph" for c in (*COLUMNS, "integration")
                            for e in row[c] if not e["resolved"] and not e["pending"]]
        items.append(row)
    pending = sum(1 for i in items for c in (*COLUMNS, "integration") for e in i[c] if e["pending"])
    return {"available": True, "run_id": run_id, "graph_sha": graph_sha, "columns": [*COLUMNS, "integration"],
            "ran": sorted(ran), "message": message, "items": items, "merged": merged, "pending": pending}
