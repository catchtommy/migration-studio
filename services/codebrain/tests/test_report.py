"""The coverage report: numbers only by default, so it can be run inside the bank and sent out."""

import json
import re

from codebrain import indexer, report
from conftest import commit, git
from iprompt_sample import FILES


def test_the_report_on_the_banks_shape(tmp_path):
    repo = tmp_path / "iprompt"
    repo.mkdir()
    git(repo, "init", "-q")
    commit(repo, {**FILES, "src/main/webapp/WEB-INF/tiles-defs.xml": '<tiles-definitions><definition name="x"/>'
                                                                      "</tiles-definitions>\n"}, "baseline")
    indexer.add_repo("bank", "iprompt", str(repo), "monolith")
    r = report.build("bank", "iprompt", "HEAD")
    assert r["repository"]["indexed"] == len(FILES) and r["repository"]["parse_errors"] == 0
    assert r["calls"]["resolved"] == "100.0%"
    assert r["ibatis_calls"] == {"by_statement_id": 2, "resolved": "100.0%"}
    assert r["endpoints"]["by_source"] == {"Spring XML": 2, "Struts": 1}
    assert r["endpoints"]["routed_to_a_handler"] == "100.0%"
    assert r["pages"] == {"total": 5, "linking_to_an_endpoint": 3, "rendered_by_a_controller": 4, "only_included": 1,
                          "neither_rendered_nor_included": 0}
    assert r["sql"]["statements"] == 5 and r["sql"]["in_java_strings"] == 3 and r["sql"]["with_tables"] == "100.0%"
    assert r["spring_xml"]["between_application_classes"] == 3
    assert r["not_read_yet"] == {"Tiles definitions": 1}

    # numbers only: no class, method, table, page, URL or path from the code
    out = json.dumps(r) + report.text(r)
    for secret in ("Customer", "Account", "ACCOUNT", "iprompt", "search.jsp", "/customer", "com.bank"):
        assert secret not in out, secret
    assert not re.search(r"\w+\.java|\w+\.xml\b", out)
    named = report.build("bank", "iprompt", "HEAD", names=True)
    assert "names" in named and "names" not in r
