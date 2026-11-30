"""A monolith that isn't layered or packaged by domain: one god service with the methods of two business areas, a
facade calling into everything, both in one package. The code map still tells the two areas apart: the god class is
clustered method by method (and said to be split), the facade set apart as a hub, and a domain's entry points are
chosen by its clusters rather than its packages. The numbers-only report names nothing."""

import json

from codebrain import discovery, indexer
from conftest import commit, git

P = "src/main/java/com/acme/all"
N = 14


def _files() -> dict[str, str]:
    loan = "\n".join(f"    public void loan{i}(String x) {{ loanDao.insertLoan(x); }}" for i in range(N))
    cust = "\n".join(f"    public void cust{i}(String x) {{ custDao.insertCust(x); }}" for i in range(N))
    calls = "\n".join(f"        service.loan{i}(x); service.cust{i}(x);" for i in range(N))
    mapper = """<?xml version="1.0" encoding="UTF-8"?>
<mapper namespace="com.acme.all.{name}">
  <insert id="{sid}">INSERT INTO {table} (ID) VALUES (#{{id}})</insert>
</mapper>"""
    return {
        f"{P}/CommonService.java": f"""package com.acme.all;

public class CommonService {{
    @Autowired
    private LoanDao loanDao;
    @Autowired
    private CustDao custDao;
{loan}
{cust}
}}
""",
        f"{P}/LoanDao.java": "package com.acme.all;\n\npublic interface LoanDao {\n    void insertLoan(String x);\n}\n",
        f"{P}/CustDao.java": "package com.acme.all;\n\npublic interface CustDao {\n    void insertCust(String x);\n}\n",
        "src/main/resources/LoanDao.xml": mapper.format(name="LoanDao", sid="insertLoan", table="LOAN"),
        "src/main/resources/CustDao.xml": mapper.format(name="CustDao", sid="insertCust", table="CUSTOMER"),
        f"{P}/LoanController.java": f"""package com.acme.all;

@RestController
public class LoanController {{
    @Autowired
    private CommonService service;
{chr(10).join(f'    @PostMapping("/loan/{i}")' + chr(10) + f'    public void l{i}(String x) {{ service.loan{i}(x); }}' for i in range(N))}
}}
""",
        f"{P}/CustController.java": f"""package com.acme.all;

@RestController
public class CustController {{
    @Autowired
    private CommonService service;
{chr(10).join(f'    @PostMapping("/cust/{i}")' + chr(10) + f'    public void c{i}(String x) {{ service.cust{i}(x); }}' for i in range(N))}
}}
""",
        f"{P}/Facade.java": f"""package com.acme.all;

public class Facade {{
    @Autowired
    private CommonService service;
    public void everything(String x) {{
{calls}
    }}
}}
""",
    }


def _indexed(tmp_path):
    repo = tmp_path / "tangled"
    repo.mkdir()
    git(repo, "init", "-q")
    sha = commit(repo, _files(), "one package, one god service")
    indexer.add_repo("t", "monolith", str(repo), "monolith")
    indexer.index("t", "monolith", sha)
    return sha


def test_a_god_class_and_a_hub_dont_glue_two_areas_together(tmp_path):
    _indexed(tmp_path)
    m = discovery.code_map("t")
    by_table = {t: c["id"] for c in m["clusters"] for t in c["writes"]}
    assert by_table["LOAN"] != by_table["CUSTOMER"]  # two areas, though one package and one service
    loan = next(c for c in m["clusters"] if c["id"] == by_table["LOAN"])
    assert loan["entry_points"] == N and all(e.startswith("POST /loan/") for e in loan["entry_samples"])
    god = next(g for g in m["god_classes"] if g["name"] == "CommonService")
    assert god["methods"] == 2 * N and {c["cluster"] for c in god["clusters"]} == {by_table["LOAN"], by_table["CUSTOMER"]}
    assert any(h["name"].startswith("Facade") for h in m["hubs"])
    assert m["stats"]["split_classes"] >= 1 and m["stats"]["hubs"] >= 1


def test_a_domains_entry_points_by_its_clusters_however_it_is_packaged(tmp_path):
    sha = _indexed(tmp_path)
    m = discovery.code_map("t")
    loan = next(c["id"] for c in m["clusters"] if "LOAN" in c["writes"])
    e = discovery.entry_points("t", clusters=[loan], sha=sha)
    assert e["total"] == N and all(x["name"].startswith("POST /loan/") for x in e["entries"])
    assert all("LOAN" in x["writes"] for x in e["entries"])
    by_package = discovery.entry_points("t", packages=["com.acme.all"])  # the package holds both areas
    assert by_package["total"] == 2 * N
    assert not discovery.entry_points("t", clusters=["c99"], sha=sha)["available"]


def test_the_report_has_numbers_only(tmp_path):
    _indexed(tmp_path)
    r = discovery.code_map_report("t")
    assert r["available"] and r["clusters"] >= 2 and r["god_classes"] >= 1 and 0 < r["largest_share"] <= 1
    text = json.dumps(r) + discovery.report_text(r)
    for name in ("CommonService", "Facade", "LOAN", "CUSTOMER", "com.acme", "/loan/"):
        assert name not in text
