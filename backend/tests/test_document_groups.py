from types import SimpleNamespace

from app import document_groups as g

DOCS = ".migration/loan/approve"


def doc(id, path, stage="modulith_design", attempt=1, content=""):
    return SimpleNamespace(id=id, name=path.rsplit("/", 1)[-1], path=f"{DOCS}/{path}", stage=stage, attempt=attempt,
                           content=content)


def test_each_document_of_a_design_is_grouped():
    linked = doc(90, "linked-domain-contracts.yaml", content="""
contracts:
  - {key: customer.get-kyc-status, provider: customer, kind: api, spec: contracts/customer.get-kyc-status.yaml}
  - {key: customer.record-loan, provider: customer, kind: command, spec: contracts/customer.record-loan.yaml}
""")
    decisions = doc(91, "integration-decisions.yaml", content="""
decisions: []
contracts:
  - {key: loan.loan-approved, provider: loan, kind: event, spec: contracts/loan.loan-approved.yaml}
  - {key: loan.get-loan, provider: loan, kind: api, spec: contracts/loan.get-loan.yaml}
  - {key: loan.close-loan, provider: loan, kind: command, spec: contracts/loan.close-loan.yaml}
""")
    docs = [doc(1, "domain-design.md"), doc(2, "domain-design.yaml"), doc(3, "openapi.yaml"),
            doc(4, "orchestrator-openapi.yaml"), doc(5, "contracts/customer.get-kyc-status.yaml"),
            doc(6, "contracts/customer.record-loan.yaml"), doc(7, "contracts/loan.loan-approved.yaml"),
            doc(8, "contracts/loan.get-loan.yaml"), doc(9, "contracts/loan.close-loan.yaml"), linked, decisions]
    assert g.groups(docs, "loan", [linked, decisions]) == {
        1: g.DOCUMENTS, 2: g.DOCUMENTS, 3: g.DOMAIN_API, 4: g.ORCHESTRATED_API, 5: g.OTHER_DOMAINS,
        6: g.OTHER_DOMAINS, 7: g.EVENTS, 8: g.DOMAIN_API, 9: g.COMMANDS, 90: g.DOCUMENTS, 91: g.DOCUMENTS}


def test_a_spec_no_listing_names_is_grouped_by_its_folder_or_name():
    docs = [doc(1, "contracts/events/fraud.flagged.yaml"), doc(2, "contracts/other-domains/customer.get.yaml"),
            doc(3, "contracts/domain-api/loan.get.yaml"), doc(4, "contracts/commands/loan.close.yaml"),
            doc(5, "contracts/customer.get-kyc-status.yaml"), doc(6, "contracts/loan.something.yaml")]
    assert g.groups(docs, "loan", []) == {1: g.EVENTS, 2: g.OTHER_DOMAINS, 3: g.DOMAIN_API, 4: g.COMMANDS,
                                         5: g.OTHER_DOMAINS, 6: g.CONTRACTS}


def test_a_listing_counts_only_for_its_own_attempt_and_a_broken_one_is_ignored():
    old = doc(90, "integration-decisions.yaml", attempt=1,
              content="contracts: [{key: x.e, provider: x, kind: event, spec: contracts/x.e.yaml}]")
    broken = doc(91, "linked-domain-contracts.yaml", attempt=2, content="contracts: [unclosed")
    spec = doc(1, "contracts/x.e.yaml", attempt=2)
    assert g.groups([spec], "loan", [old, broken]) == {1: g.OTHER_DOMAINS}


def test_the_audit_documents_have_their_own_group():
    docs = [doc(1, "Monolith-DDA.md"), doc(2, "Passthrough-DDA.md"), doc(3, "Wrapper-DDA.md"), doc(4, "domain-design.md")]
    assert g.groups(docs, "loan", []) == {1: g.AUDIT, 2: g.AUDIT, 3: g.AUDIT, 4: g.DOCUMENTS}
