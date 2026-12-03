"""A small legacy monolith in a git repository: Spring MVC and Struts entry points, a service behind an interface,
MyBatis and iBatis SQL, callers outside the feature, and a shared utility they all use."""

import os
import subprocess
from pathlib import Path

import pytest

from codebrain import db

J = "src/main/java/com/acme"

FILES = {
    "pom.xml": """<project xmlns="http://maven.apache.org/POM/4.0.0"><groupId>com.acme</groupId>
<artifactId>iprompt</artifactId><dependencies>
<dependency><groupId>org.mybatis</groupId><artifactId>mybatis</artifactId><version>3.0.6</version></dependency>
</dependencies></project>""",
    f"{J}/loan/web/LoanController.java": """package com.acme.loan.web;

import com.acme.loan.service.LoanService;
import com.acme.loan.LoanForm;
import org.springframework.stereotype.Controller;

@Controller
@RequestMapping("/loan")
public class LoanController {
    @Autowired
    private LoanService loanService;

    @RequestMapping(value = "/create.do", method = RequestMethod.POST)
    public String create(LoanForm form) {
        String id = loanService.create(form);
        return "redirect:/loan/" + id;
    }

    @GetMapping({"/list", "/all"})
    public String list() {
        return "loans";
    }
}
""",
    f"{J}/loan/web/ViewLoanAction.java": """package com.acme.loan.web;

import com.acme.loan.service.LoanService;

public class ViewLoanAction extends Action {
    private LoanService loanService;

    public ActionForward execute(ActionMapping m, ActionForm f, HttpServletRequest rq, HttpServletResponse rs) {
        loanService.find(rq.getParameter("id"));
        return m.findForward("ok");
    }
}
""",
    f"{J}/loan/LoanForm.java": "package com.acme.loan;\n\npublic class LoanForm { }\n",
    f"{J}/loan/service/LoanService.java": """package com.acme.loan.service;

import com.acme.loan.LoanForm;

public interface LoanService {
    String create(LoanForm form);
    Object find(String id);
}
""",
    f"{J}/loan/service/LoanServiceImpl.java": """package com.acme.loan.service;

import com.acme.loan.LoanForm;
import com.acme.loan.dao.LoanMapper;
import com.acme.customer.dao.CustomerDao;
import com.acme.common.Util;

@Service
public class LoanServiceImpl implements LoanService {
    @Autowired
    private LoanMapper loanMapper;
    @Autowired
    private CustomerDao customerDao;

    public String create(LoanForm form) {
        customerDao.get("c1");
        Util.stamp(form);
        validate(form);
        loanMapper.insertLoan(form);
        return "1";
    }

    public Object find(String id) {
        return loanMapper.selectLoan(id);
    }

    private void validate(LoanForm form) {
    }
}
""",
    f"{J}/loan/dao/LoanMapper.java": """package com.acme.loan.dao;

public interface LoanMapper {
    void insertLoan(Object loan);
    Object selectLoan(String id);
}
""",
    "src/main/resources/mappers/LoanMapper.xml": """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE mapper PUBLIC "-//mybatis.org//DTD Mapper 3.0//EN" "http://mybatis.org/dtd/mybatis-3-mapper.dtd">
<mapper namespace="com.acme.loan.dao.LoanMapper">
  <insert id="insertLoan">
    INSERT INTO LOAN (ID, CUSTOMER_ID, AMOUNT) VALUES (#{id}, #{customerId}, #{amount})
  </insert>
  <select id="selectLoan" resultType="map">
    SELECT l.* FROM LOAN l JOIN BRANCH b ON b.ID = l.BRANCH_ID WHERE l.ID = #{id}
    <if test="x != null">AND l.X = #{x}</if>
  </select>
</mapper>
""",
    f"{J}/customer/dao/CustomerDao.java": """package com.acme.customer.dao;

public class CustomerDao {
    private SqlMapClient sqlMapClient;

    public Object get(String id) {
        return sqlMapClient.queryForObject("Customer.getCustomer", id);
    }
}
""",
    "src/main/resources/sqlmap/Customer.xml": """<?xml version="1.0"?>
<!DOCTYPE sqlMap PUBLIC "-//ibatis.apache.org//DTD SQL Map 2.0//EN" "http://ibatis.apache.org/dtd/sql-map-2.dtd">
<sqlMap namespace="Customer">
  <select id="getCustomer" resultClass="map">SELECT * FROM CUSTOMER WHERE ID = #id#</select>
  <select id="listCustomers" resultClass="map">SELECT * FROM CUSTOMER</select>
</sqlMap>
""",
    f"{J}/common/Util.java": """package com.acme.common;

public class Util {
    public static void stamp(Object o) {
    }
}
""",
    f"{J}/batch/BatchJob.java": """package com.acme.batch;

import com.acme.loan.service.LoanService;
import com.acme.common.Util;

public class BatchJob {
    private LoanService loanService;

    public void run() {
        Util.stamp(null);
        loanService.create(null);
    }
}
""",
    f"{J}/report/ReportService.java": """package com.acme.report;

import com.acme.common.Util;

public class ReportService {
    private SqlMapClient sqlMapClient;

    public void report() {
        Util.stamp(null);
        sqlMapClient.queryForList("Customer.listCustomers");
    }
}
""",
    f"{J}/admin/AdminController.java": """package com.acme.admin;

import com.acme.common.Util;

public class AdminController {
    public void touch() {
        Util.stamp(this);
    }
}
""",
    "src/main/webapp/WEB-INF/struts-config.xml": """<?xml version="1.0"?>
<!DOCTYPE struts-config PUBLIC "-//Apache//DTD Struts Config 1.3//EN" "http://struts.apache.org/dtds/struts-config_1_3.dtd">
<struts-config><action-mappings>
  <action path="/loan/view" type="com.acme.loan.web.ViewLoanAction"/>
</action-mappings></struts-config>
""",
    "README.md": "not indexed\n",
}


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


def commit(repo: Path, files: dict[str, str], message: str) -> str:
    for path, text in files.items():
        target = repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    git(repo, "add", "-A")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", message)
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture(autouse=True)
def database(tmp_path, monkeypatch):
    """A SQLite file per test; or, with CODEBRAIN_TEST_DATABASE_URL (a PostgreSQL or Oracle schema of its own),
    that database with its tables emptied for each test."""
    url = os.environ.get("CODEBRAIN_TEST_DATABASE_URL")
    monkeypatch.setenv("CODEBRAIN_DATABASE_URL", url or f"sqlite:///{tmp_path / 'cb.db'}")
    monkeypatch.delenv("CODEBRAIN_TOKEN", raising=False)
    monkeypatch.setenv("CODEBRAIN_WARM", "0")  # no background work between a test and the next one's database
    db.reset()
    if url:
        from sqlalchemy import text
        engine = db.engine()
        db.Base.metadata.drop_all(engine)
        from sqlalchemy import inspect
        if "cg_alembic_version" in inspect(engine).get_table_names():
            with engine.begin() as conn:
                conn.execute(text("DROP TABLE cg_alembic_version"))
        db.reset()
    yield
    db.reset()


@pytest.fixture
def monolith(tmp_path):
    repo = tmp_path / "iprompt"
    repo.mkdir()
    git(repo, "init", "-q")
    sha = commit(repo, FILES, "baseline")
    return repo, sha
