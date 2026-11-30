"""Where code stands in a domain's migration: legacy code in the monolith, the domain module carved out in it (the
canary), the service that replaces it, a module deprecated once all traffic is on the service; and the module's
endpoints paired with the service's for parity tests."""

from codebrain import indexer, query
from conftest import FILES, commit, git

M = "src/main/java/com/acme/loanmod"
S = "src/main/java/com/acme/loanservice"

MODULE = {
    f"{M}/web/LoanApi.java": """package com.acme.loanmod.web;

import com.acme.loanmod.LoanModuleService;

@RestController
@RequestMapping("/api/loans")
public class LoanApi {
    @Autowired
    private LoanModuleService service;

    @PostMapping("")
    public String create(String body) { return service.create(body); }

    @GetMapping("/{id}")
    public Object get(String id) { return service.get(id); }

    @GetMapping("/{id}/history")
    public Object history(String id) { return null; }
}
""",
    f"{M}/LoanModuleService.java": """package com.acme.loanmod;

public class LoanModuleService {
    public String create(String body) { return body; }
    public Object get(String id) { return id; }
}
""",
}

SERVICE = {
    f"{S}/LoanController.java": """package com.acme.loanservice;

@RestController
@RequestMapping("/api/loans")
public class LoanController {
    @PostMapping
    public String create(String body) { return body; }

    @GetMapping("/{loanId}")
    public Object get(String loanId) { return loanId; }

    @DeleteMapping("/{loanId}")
    public void remove(String loanId) { }
}
""",
}

DOMAINS = [{"key": "loan", "module_packages": ["com.acme.loanmod"], "owned_packages": ["com.acme.loan"]}]


def _repos(tmp_path):
    mono = tmp_path / "iprompt"
    mono.mkdir()
    git(mono, "init", "-q")
    mono_sha = commit(mono, {**FILES, **MODULE}, "baseline with the loan module carved out")
    svc = tmp_path / "loan-service"
    svc.mkdir()
    git(svc, "init", "-q")
    svc_sha = commit(svc, SERVICE, "the loan service")
    indexer.add_repo("p", "monolith", str(mono), "monolith")
    indexer.add_repo("p", "loan-svc", str(svc), "service", domain="loan")
    indexer.index("p", "monolith", mono_sha)
    indexer.index("p", "loan-svc", svc_sha)
    query.register_anchors("p", DOMAINS, [{"feature": {"domain": "loan", "key": "create"},
                                           "entry_points": ["POST /api/loans", "/loan/create.do"]}])


def test_code_is_legacy_module_or_service(tmp_path):
    _repos(tmp_path)
    facts = {f["name"]: f["lifecycle"] for f in query.feature_context("p", "loan", "create")["facts"]}
    assert facts["LoanApi.create"] == "module" and facts["LoanModuleService.create"] == "module"
    assert facts["LoanController.create"] == "legacy"  # the monolith's own controller
    assert {r["repo_id"]: r["domain"] for r in query.status("p")["repos"]} == {"monolith": None, "loan-svc": "loan"}


def test_reuse_offers_the_module_and_the_service_but_not_a_deprecated_module(tmp_path):
    _repos(tmp_path)
    apis = {(a["name"], a["lifecycle"]) for a in query.reuse_check("p", "loan", "loan")["apis"]}
    assert ("POST /api/loans", "module") in apis and ("GET /api/loans/{loanId}", "service") in apis
    assert all(a["domain"] == "loan" for a in query.reuse_check("p", "loan", "loan")["apis"])

    assert query.set_module_state("p", "loan", "deprecated")["module_state"] == "deprecated"
    apis = query.reuse_check("p", "loan", "loan")["apis"]
    assert {a["lifecycle"] for a in apis} == {"service"}
    facts = {f["name"]: f["lifecycle"] for f in query.feature_context("p", "loan", "create")["facts"]}
    assert facts["LoanApi.create"] == "deprecated"
    files = {f["path"]: f["reason"] for f in query.impact("p", feature={"domain": "loan", "key": "create"})["files"]}
    assert files[f"{M}/web/LoanApi.java"] == "in a deprecated module: to delete, not to change"
    assert not query.set_module_state("p", "loan", "gone")["available"]


def test_parity_pairs_the_modules_endpoints_with_the_services(tmp_path):
    _repos(tmp_path)
    result = query.parity("p", "loan")
    assert {p["route"] for p in result["pairs"]} == {"POST /api/loans", "GET /api/loans/{}"}
    pair = next(p for p in result["pairs"] if p["route"] == "GET /api/loans/{}")
    assert pair["module"]["lifecycle"] == "module" and pair["service"]["lifecycle"] == "service"
    assert pair["module"]["citations"][0]["path"] == f"{M}/web/LoanApi.java"
    assert [f["name"] for f in result["module_only"]] == ["GET /api/loans/{id}/history"]
    assert [f["name"] for f in result["service_only"]] == ["DELETE /api/loans/{loanId}"]
    assert result["module_state"] == "active"
    assert query.parity("p", "customer")["available"] is False


def test_a_modules_folder_decides_when_its_package_is_also_the_legacy_codes(tmp_path):
    """The Studio names a domain's module package <prefix>.<domain>, which may be the legacy code's package too: the
    module's folder tells them apart."""
    mono = tmp_path / "iprompt"
    mono.mkdir()
    git(mono, "init", "-q")
    sha = commit(mono, {**FILES, "loan-domain/src/main/java/com/acme/loan/approve/ApproveApi.java":
                        "package com.acme.loan.approve;\n\npublic class ApproveApi { public void go() { } }\n"},
                 "a module folder whose package is the legacy code's")
    indexer.add_repo("p", "monolith", str(mono), "monolith")
    indexer.index("p", "monolith", sha)
    query.register_anchors("p", [{"key": "loan", "owned_packages": ["com.acme.loan"], "module_packages": ["com.acme.loan"],
                                  "module_paths": ["loan-domain"]}],
                           [{"feature": {"domain": "loan", "key": "create"}, "entry_points": ["/loan/create.do"]}])
    facts = {f["name"]: f["lifecycle"] for f in query.feature_context("p", "loan", "create")["facts"]}
    assert facts["LoanServiceImpl.create"] == "legacy"  # com.acme.loan, but not in the module's folder
    from codebrain import view
    api = next(n for n in view.search("p", "ApproveApi")["nodes"] if n["name"] == "ApproveApi")
    assert api["lifecycle"] == "module" and api["domain"] == "loan"
    loan = next(d for d in view.domain_map("p")["domains"] if d["key"] == "loan")
    assert loan["classes"] == {"module": 1, "legacy": loan["classes"]["legacy"]} and loan["classes"]["legacy"] >= 5


CUSTOMER = {
    "src/main/java/com/acme/customer/CustomerCloser.java": """package com.acme.customer;

import com.acme.loanmod.LoanModuleService;

public class CustomerCloser {
    @Autowired
    private LoanModuleService loans;

    public Object close(String id) { return loans.get(id); }
}
""",
}


def test_another_domains_feature_sees_whose_deprecated_module_it_reaches(tmp_path):
    """A customer feature that still calls the loan module: once that module is deprecated, its facts and impact files
    say so and whose it is (the Studio then points the run at the loan service and doesn't reserve them)."""
    mono = tmp_path / "iprompt"
    mono.mkdir()
    git(mono, "init", "-q")
    sha = commit(mono, {**FILES, **MODULE, **CUSTOMER}, "a customer class calls the loan module")
    indexer.add_repo("p", "monolith", str(mono), "monolith")
    indexer.index("p", "monolith", sha)
    query.register_anchors("p", [*DOMAINS, {"key": "customer", "owned_packages": ["com.acme.customer"]}],
                           [{"feature": {"domain": "customer", "key": "close"}, "entry_points": ["CustomerCloser.close"]}])
    assert query.status("p")["deprecated_modules"] == []
    query.set_module_state("p", "loan", "deprecated")
    assert query.status("p")["deprecated_modules"] == ["loan"]

    facts = {f["name"]: f for f in query.feature_context("p", "customer", "close")["facts"]}
    assert facts["LoanModuleService.get"]["lifecycle"] == "deprecated"
    assert facts["LoanModuleService.get"]["domain"] == "loan"
    # legacy code is labelled with the domain that owns it (here by its package)
    assert facts["CustomerCloser.close"]["lifecycle"] == "legacy" and facts["CustomerCloser.close"]["domain"] == "customer"
    files = {f["path"]: f for f in query.impact("p", feature={"domain": "customer", "key": "close"})["files"]}
    loan = files[f"{M}/LoanModuleService.java"]
    assert (loan["lifecycle"], loan["domain"]) == ("deprecated", "loan")
    own = files["src/main/java/com/acme/customer/CustomerCloser.java"]
    assert (own["lifecycle"], own["domain"], own["reason"]) == ("legacy", "customer", "in the feature's code")
