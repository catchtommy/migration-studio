from app import dda_documents as dda

OPENAPI = """openapi: 3.1.0
paths:
  /internal/api/v1/loan/loans/{id}:
    get: {operationId: getLoan}
    put: {operationId: approveLoan}
"""
ORCH_OPENAPI = """openapi: 3.1.0
paths:
  /internal/api/v1/loan/orchestrator/approvals:
    post: {operationId: approveWithChecks}
"""
LINKED = """contracts:
  - {key: customer.get-kyc-status, provider: customer, kind: api, binding: {delegates_to: [a]}}
  - {key: customer.record-loan, provider: customer, kind: command, binding: {delegates_to: [b]}}
  - {key: fraud.score, provider: fraud, kind: api, reuse: true}
"""
SEQ = "```mermaid\nsequenceDiagram\n  A->>B: call\n```\n"


def write(d, **files):
    for name, text in files.items():
        (d / name).write_text(text, encoding="utf-8")


def sections(name, extra=""):
    return "\n".join(f"## {s}\ntext" for s in dda.SECTIONS[name]) + "\n" + extra


def test_complete_documents_pass(tmp_path):
    write(tmp_path, **{"openapi.yaml": OPENAPI, "linked-domain-contracts.yaml": LINKED,
                       "Monolith-DDA.md": sections(dda.MONOLITH_DDA, f"getLoan {SEQ} approveLoan {SEQ}"),
                       "Passthrough-DDA.md": sections(dda.PASSTHROUGH_DDA, "customer.get-kyc-status"),
                       "Wrapper-DDA.md": sections(dda.WRAPPER_DDA, "getLoan approveLoan")})
    assert dda.problems(tmp_path, dda.FILES) == []


def test_missing_sections_operations_contracts_and_diagrams_are_reported(tmp_path):
    write(tmp_path, **{"openapi.yaml": OPENAPI, "orchestrator-openapi.yaml": ORCH_OPENAPI,
                       "linked-domain-contracts.yaml": LINKED,
                       "Monolith-DDA.md": "## 1. Overview\nx\n## Toggle\ngetLoan\n",
                       "Passthrough-DDA.md": "## Overview\nnone\n",
                       "Wrapper-DDA.md": sections(dda.WRAPPER_DDA, "getLoan")})
    found = dda.problems(tmp_path, dda.FILES)
    monolith = [p for p in found if p.startswith("Monolith-DDA.md")]
    assert any('missing the sections "## Impacted areas of the monolith"' in p for p in monolith)
    assert not any('"## Overview"' in p or '"## Toggle"' in p for p in monolith)  # numbered headings count
    assert any("API operations not documented: approveLoan, approveWithChecks" in p for p in monolith)
    assert any("0 sequence diagram(s) for 1 operation(s) of orchestrator-openapi.yaml" in p for p in monolith)
    assert any(p.startswith("Passthrough-DDA.md: missing the sections") for p in found)
    assert any("Passthrough-DDA.md: temporary endpoints" in p and "customer.get-kyc-status" in p
               and "record-loan" not in p and "fraud.score" not in p for p in found)  # api with a binding only
    assert any(p == "Wrapper-DDA.md: operations of orchestrator-openapi.yaml (the wrapper's contract) not "
               "documented: approveWithChecks" for p in found)  # with an orchestrator, its API is the contract


def test_without_a_domain_in_the_monolith_the_passthrough_document_is_an_overview(tmp_path):
    write(tmp_path, **{"linked-domain-contracts.yaml": "contracts: []\n", "Passthrough-DDA.md": "## Overview\nNone.\n"})
    assert dda.problems(tmp_path, [dda.PASSTHROUGH_DDA]) == []


def test_only_the_steps_own_documents_are_checked(tmp_path):
    write(tmp_path, **{"Monolith-DDA.md": "nothing"})
    assert dda.problems(tmp_path, ["domain-design.md"]) == []
    assert dda.problems(tmp_path, [dda.WRAPPER_DDA]) == []  # not written yet: the missing document says so
