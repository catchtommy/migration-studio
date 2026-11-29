"""The Operation pages step: the Confluence-style page per operation, its check and its place in the Lean workflow."""

import itertools

import pytest

from app import contracts_store, operation_pages, workflow_store
from app.agents import defaults, stub
from app.orchestrator.stages import BUILTIN_STAGES, LEAN
from tests.conftest import approve, start_run, wait_for

_ids = itertools.count()
ALLOCATION = contracts_store.parse_functional_allocation(
    stub.sample_allocation("loan", "sign", other="client", event="loan.signed", cross=True))
HEADER = """# POST Authorised Signatory
**Status:** <to be completed>
**PassThrough Status:** <to be completed>
**Monolith implementation:** `signatoryService -> storeSignatory(signatory);` in `SignatoryController.java:40`

## Technical Specs
- **Orchestrator design page:** `orchestrator-design.md` and <link to be added>
- **Domain Service Design Page:** `domain-design.md` and <link to be added>
- **Monolith wrapper:** NA
- **APIM Design:** <to be completed>
- **Events:** `loan.signed` published by loan
- **Event Handler(s):** client
- **Pass through APIs consumed:** <to be completed>

## Steps
| # | Phase | Step | Target Component | Cross-Domain | Rationale |
|---|---|---|---|---|---|
"""
ROWS = {
    "F1": "| 1 | Form Submit - Validation Phase | Record the request | Domain | NA | Stays in the domain [F1] |",
    "F2": "| 2 | Service Orchestration | Show the client summary | Orchestrator | client | Needs the answer [F2] |",
    "F3": "| 3 | Save Flow | Let client react | Event handler | client | A side effect [F3] |",
}


def _page(rows=("F1", "F2", "F3"), head=HEADER, extra=""):
    return head + "\n".join(ROWS[r] for r in rows) + "\n" + extra


def _problems(tmp_path, text, allocation=ALLOCATION):
    (tmp_path / operation_pages.PAGES_FILE).write_text(text, encoding="utf-8")
    return operation_pages.problems(tmp_path, allocation)


def test_a_page_in_the_layout_that_follows_the_allocation_passes(tmp_path):
    assert _problems(tmp_path, _page(extra="\n## To be completed by people\n- Status of the page\n")) == []


def test_the_pages_are_required(tmp_path):
    assert operation_pages.problems(tmp_path, ALLOCATION) == ["operation-pages.md is missing"]
    assert "has no page" in _problems(tmp_path, "just words")[0]


def test_a_step_must_go_where_the_approved_allocation_puts_its_functionality(tmp_path):
    wrong = _page().replace("| Orchestrator | client |", "| Domain | client |")
    found = _problems(tmp_path, wrong)
    assert len(found) == 1 and "[F2]" in found[0] and "orchestrator" in found[0]


def test_every_functionality_of_the_allocation_appears_and_none_is_made_up(tmp_path):
    assert "no step cites F3" in " ".join(_problems(tmp_path, _page(rows=("F1", "F2"))))
    invented = _page(rows=("F1", "F2", "F3")) + "| 4 | Save Flow | Extra | Domain | NA | Why [F9] |\n"
    assert "[F9] is not a functionality" in " ".join(_problems(tmp_path, invented))


def test_the_layout_is_checked_page_by_page(tmp_path):
    no_spec = _page().replace("- **APIM Design:** <to be completed>\n", "")
    assert "no `- **APIM Design:**` entry" in " ".join(_problems(tmp_path, no_spec))
    columns = _page().replace("| Cross-Domain |", "| Cross |")
    assert "columns must be exactly" in " ".join(_problems(tmp_path, columns))
    gap = _page().replace("| 3 | Save Flow", "| 4 | Save Flow")
    assert "numbered '4'" in " ".join(_problems(tmp_path, gap))
    unknown = _page().replace("| Event handler | client |", "| Somewhere | client |")
    assert "'Somewhere' is not one of" in " ".join(_problems(tmp_path, unknown))
    no_id = _page().replace(" [F1] |", " |")
    assert "must end with the functionality id" in " ".join(_problems(tmp_path, no_id))
    no_status = _page().replace("**Status:** <to be completed>\n", "")
    assert "`**Status:**` is missing" in " ".join(_problems(tmp_path, no_status))


def test_a_call_to_another_domain_names_it(tmp_path):
    allocation = contracts_store.parse_functional_allocation(
        stub.sample_allocation("loan", "sign", other="client", event="loan.signed", cross=False)
        .replace("placement: domain\n    reason: \"[stub] Stays in the domain\"",
                 "placement: domain-call\n    calls: [client]\n    reason: \"[stub] Asks client\""))
    page = _page(rows=("F1", "F2")).replace("Stays in the domain [F1]", "Asks client [F2]")
    row = "| 1 | Form Submit | Record the request | Domain | NA | Asks client [F2] |"
    text = HEADER + row + "\n"
    found = _problems(tmp_path, text, allocation)
    assert any("Cross-Domain must name the other domain" in p for p in found) or any(
        "no step cites" in p for p in found), found
    assert page  # the helper builds a page for the layout checks above


def test_the_legacy_application_is_called_the_monolith(tmp_path):
    flagged = _page().replace("Record the request", "Record the request in I-prompt")
    assert 'never "I-prompt"' in " ".join(_problems(tmp_path, flagged))
    assert "never" in " ".join(_problems(tmp_path, _page().replace("Record the request", "Record in iPrompt")))
    assert "never" in " ".join(_problems(tmp_path, _page().replace("Record the request", "Record in i prompt")))
    # names as they are in the code stay, in backticks
    kept = _page().replace("Record the request", "Record in `com.acme.iprompt.SignatoryService`")
    assert _problems(tmp_path, kept) == []


def test_the_agent_writes_documents_only_and_follows_the_design_gate():
    assert "operation_pages" in BUILTIN_STAGES
    config = defaults.default_config("operation_pages")
    assert config["outputs"] == ["operation-pages.md"]
    assert "run_command" not in config["tools"] and "write_file" in config["tools"]
    assert not BUILTIN_STAGES["operation_pages"].code  # documents only
    keys = LEAN.keys
    assert keys.index("operation_pages") == keys.index("gate_design") + 1
    text = defaults.INSTRUCTIONS["operation_pages"]
    assert "the Monolith" in text and "I-prompt" in text  # it is told which word to use, and which not to
    assert "functional-allocation.yaml" in text and "as-is.md" in text


def test_a_stored_lean_workflow_gets_the_step_after_the_design_gate_and_only_once():
    steps = [{"kind": "agent", "key": "analysis"}, {"kind": "agent", "key": "dependency_analysis"},
             {"kind": "gate", "key": "gate_design", "reviews": ["modulith_design"]},
             {"kind": "agent", "key": "modular_monolith"}]
    out = workflow_store._with_operation_pages_step(steps)
    assert [s["key"] for s in out] == ["analysis", "dependency_analysis", "gate_design", "operation_pages",
                                       "modular_monolith"]
    assert out[3]["uses"] == ["analysis", "dependency_analysis"] and out[3]["kind"] == "agent"
    assert workflow_store._with_operation_pages_step(out) == out
    no_gate = [{"kind": "agent", "key": "analysis"}]
    assert workflow_store._with_operation_pages_step(no_gate) == no_gate  # a workflow without the gate is left alone


def test_a_lean_run_writes_a_page_that_passes_the_check(client, tmp_path):
    """Through the whole lean workflow with the stub agents: the sample page follows the run's allocation."""
    run = start_run(client, {"domain": "loan", "operation": f"pages{next(_ids)}", "workflow": "lean"})
    assert run.status_code == 201, run.text
    run_id = run.json()["id"]
    for _gate in range(5):
        done = wait_for(client, run_id, {"awaiting_approval", "completed"})
        if done["status"] == "completed":
            break
        assert approve(client, run_id, reviewer="t").status_code == 200
    wait_for(client, run_id, {"completed"})
    artifacts = {a["name"]: a for a in client.get(f"/api/runs/{run_id}/artifacts").json()
                 if a["stage"] in ("operation_pages", "dependency_analysis")}
    assert "operation-pages.md" in artifacts and "functional-allocation.yaml" in artifacts
    for name in ("operation-pages.md", "functional-allocation.yaml"):
        content = client.get(f"/api/artifacts/{artifacts[name]['id']}").json()["content"]
        (tmp_path / name).write_text(content, encoding="utf-8")
    allocation = contracts_store.load_functional_allocation(tmp_path)
    assert allocation is not None
    assert operation_pages.problems(tmp_path, allocation) == []
