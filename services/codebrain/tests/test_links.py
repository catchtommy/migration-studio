"""Calls between repositories: the monolith's REST client calling a domain's service, matched to the endpoint that
answers it; the contract each call is under; the contracts' gaps as drift to review (never blocking); and the views
(neighbours, a path, a feature's flow, the domain map) following the calls across repositories."""

from codebrain import discovery, indexer, links, query, view
from conftest import commit, git

M = "src/main/java/com/acme/loan"
MONOLITH = {
    f"{M}/LoanService.java": """package com.acme.loan;

public class LoanService {
    private CustomerRestClient customers;

    public void approve(String id) {
        customers.kyc(id);
        customers.record(id);
    }
}
""",
    f"{M}/CustomerRestClient.java": """package com.acme.loan;

import org.springframework.web.client.RestTemplate;

public class CustomerRestClient {
    private static final String KYC = "/internal/api/v1/customer/customers/{id}/kyc";
    private RestTemplate restTemplate;
    private String baseUrl;

    public String kyc(String id) {
        return restTemplate.getForObject(baseUrl + KYC, String.class, id);
    }

    public void record(String id) {
        restTemplate.postForObject(baseUrl + "/internal/api/v1/customer/loans", id, Void.class);
    }

    public void gone(String id) {
        restTemplate.delete("/internal/api/v1/customer/nowhere/" + id);
    }

    public String elsewhere() {
        return restTemplate.getForObject("https://api.partner.example/v2/rates/today", String.class);
    }
}
""",
}
C = "src/main/java/com/acme/customer"
SERVICE = {
    f"{C}/web/CustomerController.java": """package com.acme.customer.web;

import org.springframework.web.bind.annotation.*;

@RestController
@RequestMapping("/internal/api/v1/customer")
public class CustomerController {
    private CustomerService service;

    @GetMapping("/customers/{customerId}/kyc")
    public String kyc(@PathVariable String customerId) {
        return service.kyc(customerId);
    }

    @PostMapping("/loans")
    public void record(@RequestBody String loan) {
        service.record(loan);
    }
}
""",
    f"{C}/web/CustomerService.java": """package com.acme.customer.web;

public class CustomerService {
    public String kyc(String id) { return "OK"; }
    public void record(String loan) { }
}
""",
}
CONTRACTS = [{"key": "customer.get-kyc-status", "provider": "customer", "status": "provided-by-service",
              "consumers": ["loan"],
              "operations": [{"verb": "GET", "path": "/internal/api/v1/customer/customers/{id}/kyc"},
                             {"verb": "GET", "path": "/internal/api/v1/customer/customers/{id}/limits"}]}]
DOMAINS = [{"key": "loan", "owned_packages": ["com.acme.loan"]},
           {"key": "customer", "owned_packages": ["com.acme.customer"]}]


def _setup(tmp_path, contracts=CONTRACTS):
    mono, svc = tmp_path / "mono", tmp_path / "customer-svc"
    for repo, files in ((mono, MONOLITH), (svc, SERVICE)):
        repo.mkdir()
        git(repo, "init", "-q")
        sha = commit(repo, files, "baseline")
        repo_id = "monolith" if repo is mono else "customer-svc"
        indexer.add_repo("p", repo_id, str(repo), "monolith" if repo is mono else "service",
                         domain=None if repo is mono else "customer")
        indexer.index("p", repo_id, sha)
    links._links.clear()
    view._maps.clear()
    query.register_anchors("p", DOMAINS, [{"feature": {"domain": "loan", "key": "approve"},
                                           "entry_points": ["LoanService.approve"]}], contracts)


def _name(ref: str) -> str:
    return next(n["name"] for n in view.search("p", ref.rsplit(".", 1)[-1])["nodes"] if n["name"] == ref)


def test_a_rest_client_call_links_to_the_endpoint_that_answers_it(tmp_path):
    _setup(tmp_path)
    found = links.links("p")["links"]
    kyc = next(link for link in found if link["path"].endswith("/kyc"))
    assert kyc["verb"] == "GET" and kyc["contract"] == "customer.get-kyc-status"
    assert kyc["from_domain"] == "loan" and kyc["to_domain"] == "customer"
    assert kyc["src"].startswith("monolith:") and kyc["dst"].startswith("customer-svc:")
    assert kyc["confidence"] == "low"  # the base URL is read at run time: the end of the path matched
    record = next(link for link in found if link["path"].endswith("/loans"))
    assert record["contract"] is None and record["verb"] == "POST"
    assert not any("rates" in link["path"] or "nowhere" in link["path"] for link in found)


def test_contract_gaps_are_drift_to_review(tmp_path):
    _setup(tmp_path)
    found = discovery.drift("p")
    assert [u["operation"] for u in found["unserved_operations"]] == [
        "GET /internal/api/v1/customer/customers/{id}/limits"]  # provided-by-service, but nothing answers it
    undeclared = {u["call"]: u for u in found["undeclared_calls"]}
    assert set(undeclared) == {"POST {*}/internal/api/v1/customer/loans", "DELETE /internal/api/v1/customer/nowhere/{*}"}
    assert undeclared["POST {*}/internal/api/v1/customer/loans"]["to_domain"] == "customer"
    assert undeclared["DELETE /internal/api/v1/customer/nowhere/{*}"]["endpoint"] is None
    assert not any("partner" in u["call"] for u in found["undeclared_calls"])  # outside APIs are not ours to judge

    # a contract only approved (its provider not built yet): nothing is expected to answer it
    query.register_anchors("p", DOMAINS, [], [{**CONTRACTS[0], "status": "approved"}])
    assert discovery.drift("p")["unserved_operations"] == []


def test_the_views_follow_the_calls_across_repositories(tmp_path):
    _setup(tmp_path)
    kyc_client = next(n["ref"] for n in view.search("p", "CustomerRestClient.kyc")["nodes"]
                      if n["name"] == "CustomerRestClient.kyc")
    out = view.neighbors("p", kyc_client, "out")
    across = [e for e in out["edges"] if e["kind"] == "calls_http"]
    assert across and across[0]["contract"] == "customer.get-kyc-status"
    assert any(n["repo"] == "customer-svc" and n["kind"] == "endpoint" for n in out["nodes"])

    approve = next(n["ref"] for n in view.search("p", "LoanService.approve")["nodes"]
                   if n["name"] == "LoanService.approve")
    service_kyc = next(n["ref"] for n in view.search("p", "CustomerService.kyc")["nodes"]
                       if n["name"] == "CustomerService.kyc")
    found = view.path("p", approve, service_kyc)
    assert found["available"], found["message"]
    names = [n["name"] for n in found["nodes"]]
    assert names[0] == "LoanService.approve" and names[-1] == "CustomerService.kyc"
    assert [e["kind"] for e in found["edges"]].count("calls_http") == 1

    flow = view.subgraph("p", "loan", "approve")
    assert any(e["kind"] == "calls_http" for e in flow["edges"])

    loan_to_customer = next(link for link in view.domain_map("p")["links"]
                            if link["from"] == "loan" and link["to"] == "customer")
    assert loan_to_customer["http_calls"] == 2
