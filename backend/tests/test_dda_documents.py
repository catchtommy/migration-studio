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


CHANGES = """| File | Class | Member | Change | Current | Target | Why |
|---|---|---|---|---|---|---|
| `src/main/java/loan/LoanController.java` | LoanController | approve() | modify | calls LoanService | calls LoanRouter | Entry points |
| src/main/java/loan/router/LoanRouter.java | LoanRouter | approve() | new | | routes by toggle | Toggle |
"""
SKETCH = "```java\npublic interface LoanApi { Loan approve(String id); }\n```\n"
BODY = {dda.CODE_CHANGES: CHANGES, dda.TARGET_DESIGN: SKETCH}


def sections(name, extra="", **body):
    return "\n".join(f"## {s}\n{body.get(s, BODY.get(s, 'text'))}" for s in dda.SECTIONS[name]) + "\n" + extra


def monolith(tmp_path):
    root = tmp_path / "repo"
    (root / "src/main/java/loan").mkdir(parents=True, exist_ok=True)
    (root / "src/main/java/loan/LoanController.java").write_text("class LoanController {}")
    (root / ".mvn").mkdir(exist_ok=True)
    (root / ".mvn/jvm.config").write_text("-Xmx1g")
    (root / "src/main/resources").mkdir(parents=True, exist_ok=True)
    (root / "src/main/resources/app.yaml").write_text("loan: {}")
    return root


def wrapper(tmp_path, **body):
    write(tmp_path, **{"openapi.yaml": OPENAPI, "Wrapper-DDA.md": sections(dda.WRAPPER_DDA, "getLoan approveLoan",
                                                                            **body)})
    return dda.problems(tmp_path, [dda.WRAPPER_DDA], monolith(tmp_path))


def test_complete_documents_pass(tmp_path):
    write(tmp_path, **{"openapi.yaml": OPENAPI, "linked-domain-contracts.yaml": LINKED,
                       "Monolith-DDA.md": sections(dda.MONOLITH_DDA, f"getLoan {SEQ} approveLoan {SEQ}"),
                       "Passthrough-DDA.md": sections(dda.PASSTHROUGH_DDA, "customer.get-kyc-status"),
                       "Wrapper-DDA.md": sections(dda.WRAPPER_DDA, "getLoan approveLoan")})
    assert dda.problems(tmp_path, dda.FILES) == []
    assert dda.problems(tmp_path, dda.FILES, monolith(tmp_path)) == []


def test_code_changes_rows_are_complete_and_name_the_right_files(tmp_path):
    table = CHANGES + """| src/main/java/loan/Gone.java | Gone | all | delete | old helper | | unused |
| src/main/java/loan/LoanService.java | LoanService | approve() | rewrite | x | y | z |
| src/main/resources/app.yaml | | loan.mode | config | | toggle property | Toggle |
| ./.mvn/jvm.config | | -Xmx | config | -Xmx1g | -Xmx2g | memory |
| src/main/java/loan/LoanController.java | LoanController | x() | new | | y | z |
| src/main/java/loan | LoanApi | all | new | | y | z |
| src/a/B.java, src/a/C.java | B, C | x() | modify | a | b | c |
"""
    found = wrapper(tmp_path, **{dda.CODE_CHANGES: table})
    expect = ["row 3 (Gone): src/main/java/loan/Gone.java is not in the monolith",
              'row 4 (LoanService): Change is "rewrite"',
              "row 5 (src/main/resources/app.yaml): empty Current",  # an existing file it configures: what it holds
              "row 7 (LoanController): src/main/java/loan/LoanController.java already exists in the monolith",
              "row 8 (LoanApi): src/main/java/loan is a folder",
              "row 9 (B, C): one file per row"]
    for e in expect:
        assert any(e in p for p in found), e
    assert not any("row 1 " in p or "row 2 " in p or "row 6 " in p for p in found)  # .mvn kept, config needs no Class
    assert len(found) == len(expect) + 1  # row 9's files aren't in the monolith either
    assert len(dda.problems(tmp_path, [dda.WRAPPER_DDA])) == 2  # without the monolith: files aren't checked


def test_the_table_is_read_by_its_headers_whatever_its_form(tmp_path):
    table = """Legend: the rows below.

File path | Change | Class | Method | Today | Target | Reason
-|-|-|-|-|-|-
[LoanController.java](src/main/java/loan/LoanController.java) | **Modify** | LoanController | `Map<String\\|Long> totals()` | sums | per loan \\| per day | Entry points

| Kind | Meaning |
|---|---|
| new | a class a later step creates |
"""
    assert wrapper(tmp_path, **{dda.CODE_CHANGES: table}) == []
    assert dda.change_rows(f"## Code changes\n{table}")[0]["Member"] == "Map<String|Long> totals()"


def test_empty_sections_and_sections_without_a_table_or_code_are_reported(tmp_path):
    found = wrapper(tmp_path, **{dda.CODE_CHANGES: "", dda.TARGET_DESIGN: ""})
    assert any('"## Code changes" has no table' in p for p in found)
    assert any('"## Target design (code)" has no code sketch' in p for p in found)
    found = wrapper(tmp_path, **{dda.CODE_CHANGES: "We change the controller.",
                                 dda.TARGET_DESIGN: "```mermaid\nflowchart LR\n```\n"})
    assert len(found) == 2


def test_code_sketches_in_any_fence_and_headings_inside_them(tmp_path):
    for sketch in ("```\nclass A {}\n```\n", "~~~java\nclass A {}\n~~~\n", "- the router:\n\n  ```java\n  class A {}\n  ```\n",
                   "```yaml\n## the toggle\nloan.mode: legacy\n```\n"):
        assert wrapper(tmp_path, **{dda.TARGET_DESIGN: sketch}) == [], sketch


def test_the_section_is_the_one_with_its_exact_title(tmp_path):
    overview = "### Code changes at a glance\nThree classes.\n"
    assert wrapper(tmp_path, Overview=overview) == []
    text = sections(dda.WRAPPER_DDA, **{"Proposed implementation in the monolith": "### Code changes\n" + CHANGES,
                                       dda.CODE_CHANGES: CHANGES})
    text = text.replace("## Code changes\n" + CHANGES + "\n## Target", "## Target")  # only the nested one is left
    write(tmp_path, **{"openapi.yaml": OPENAPI, "Wrapper-DDA.md": text + "getLoan approveLoan"})
    assert any('missing the section "## Code changes"' in p for p in dda.problems(tmp_path, [dda.WRAPPER_DDA]))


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


DESIGN = """# Design
Some text.

### Entry points
| Entry point | Starts in | API operation | Reached through (router / toggle branch) | Goes to | Notes |
|---|---|---|---|---|---|
| `LoanController.approve` (POST /loans/approve) | loan | approveLoan | router (no toggle branch needed) | domain | |
| Scheduled job `NightlyBatch.run` | batch | approveLoan | toggle branch | domain | static call |
| `/WEB-INF/jsp/loan/view.jsp` (form submit) | loan | getLoan | router | domain | replaces the unused helper |
| Struts action `com.acme.loan.LoanAction` (loanApprove.do) | loan | approveLoan | toggle branch | domain | branch in `LoanHelper` |
| Loan approval screen (approve.jsp) | loan | approveLoan | router | domain | |
| `OldReport.print` | report | - | unused | - | |
## Risks
none
"""


def test_entry_points_of_the_design_are_parsed(tmp_path):
    write(tmp_path, **{"domain-design.md": DESIGN})
    got = [(e["cls"], e["find"], e["reached"]) for e in dda.entry_points(tmp_path)]
    assert got == [("LoanController", "LoanController", "router"), ("NightlyBatch", "NightlyBatch", "toggle"),
                   ("", "/WEB-INF/jsp/loan/view.jsp", "router"), ("LoanAction", "LoanAction", "toggle"),
                   ("", "approve.jsp", "router")]
    write(tmp_path, **{"domain-design.md": DESIGN.replace("### Entry points", "**Entry points**")})
    assert len(dda.entry_points(tmp_path)) == 5  # found by its header, wherever it is


def test_every_entry_point_is_updated_and_its_changes_are_rows(tmp_path):
    write(tmp_path, **{"openapi.yaml": OPENAPI, "domain-design.md": DESIGN, "Monolith-DDA.md": sections(
        dda.MONOLITH_DDA, f"getLoan {SEQ} approveLoan {SEQ}",
        **{"Entry points to update": "LoanControllerV2 via router; view.jsp"})})
    found = dda.problems(tmp_path, [dda.MONOLITH_DDA])
    assert any('"## Entry points to update" leaves out entry points of domain-design.md: '
               "LoanController.approve (POST /loans/approve), Scheduled job NightlyBatch.run, "
               "/WEB-INF/jsp/loan/view.jsp (form submit)" in p for p in found)  # not V2, nor the JSP's name alone
    assert any("toggle branch of an entry point (LoanAction, NightlyBatch)" in p for p in found)
    assert not any("no row for the router" in p for p in found)  # LoanRouter is a row

    table = CHANGES.replace("LoanRouter", "LoanService") + \
        "| src/main/java/batch/NightlyBatch.java | NightlyBatch | run() | modify | calls LoanService | toggle | EP |\n" \
        "| src/main/java/loan/LoanHelper.java | LoanHelper | approve() | modify | new LoanService() | toggle | EP |\n"
    write(tmp_path, **{"Monolith-DDA.md": sections(
        dda.MONOLITH_DDA, f"getLoan {SEQ} approveLoan {SEQ}",
        **{"Entry points to update": "`LoanController`, `NightlyBatch`, `/WEB-INF/jsp/loan/view.jsp`, LoanAction, "
                                     "approve.jsp", dda.CODE_CHANGES: table})})
    assert dda.problems(tmp_path, [dda.MONOLITH_DDA]) == [
        'Monolith-DDA.md: "## Code changes" has no row for the router that entry points of domain-design.md go '
        "through"]
