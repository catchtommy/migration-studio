"""A sample in the shape of the bank's monolith (Java 8, Spring 3 wired in XML, iBatis 2 on Oracle, Struts and
XML-mapped Spring controllers, JSP views). Not the real code, which can't leave the bank: the same patterns, so the
graph is tested on them."""

B = "src/main/java/com/bank/iprompt"
W = "src/main/webapp/WEB-INF"

FILES = {
    f"{W}/applicationContext.xml": """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE beans PUBLIC "-//SPRING//DTD BEAN//EN" "http://www.springframework.org/dtd/spring-beans.dtd">
<beans>
  <bean id="sqlMapClient" class="org.springframework.orm.ibatis.SqlMapClientFactoryBean"/>
  <bean id="customerDao" class="com.bank.iprompt.customer.dao.ibatis.SqlMapCustomerDao">
    <property name="sqlMapClient" ref="sqlMapClient"/>
  </bean>
  <bean id="customerService" class="com.bank.iprompt.customer.service.CustomerServiceImpl">
    <property name="customerDao" ref="customerDao"/>
  </bean>
  <bean id="legacyCustomerService" class="com.bank.iprompt.customer.service.LegacyCustomerServiceImpl"/>
  <bean id="accountService" class="com.bank.iprompt.account.service.AccountServiceImpl">
    <property name="jdbcTemplate"><ref bean="jdbcTemplate"/></property>
  </bean>
  <bean id="jdbcTemplate" class="org.springframework.jdbc.core.JdbcTemplate"/>
</beans>
""",
    f"{W}/iprompt-servlet.xml": """<?xml version="1.0" encoding="UTF-8"?>
<beans xmlns="http://www.springframework.org/schema/beans">
  <bean name="/customer/search.do" class="com.bank.iprompt.customer.web.CustomerSearchController">
    <property name="customerService" ref="customerService"/>
  </bean>
  <bean id="customerViewController" class="com.bank.iprompt.customer.web.CustomerViewController">
    <property name="customerService" ref="customerService"/>
  </bean>
  <bean class="org.springframework.web.servlet.handler.SimpleUrlHandlerMapping">
    <property name="mappings">
      <props>
        <prop key="/customer/view.do">customerViewController</prop>
      </props>
    </property>
  </bean>
</beans>
""",
    f"{W}/struts-config.xml": """<?xml version="1.0"?>
<!DOCTYPE struts-config PUBLIC "-//Apache//DTD Struts Config 1.2//EN" "http://struts.apache.org/dtds/struts-config_1_2.dtd">
<struts-config>
  <action-mappings>
    <action path="/account/open" type="com.bank.iprompt.account.web.AccountOpenAction"
            input="/WEB-INF/jsp/account/open.jsp">
      <forward name="success" path="/WEB-INF/jsp/account/opened.jsp"/>
    </action>
  </action-mappings>
</struts-config>
""",
    f"{B}/customer/web/CustomerSearchController.java": """package com.bank.iprompt.customer.web;

import com.bank.iprompt.customer.service.CustomerService;
import org.springframework.web.servlet.ModelAndView;
import org.springframework.web.servlet.mvc.AbstractController;

public class CustomerSearchController extends AbstractController {
    private CustomerService customerService;

    public void setCustomerService(CustomerService customerService) {
        this.customerService = customerService;
    }

    protected ModelAndView handleRequestInternal(HttpServletRequest request, HttpServletResponse response) {
        String name = request.getParameter("name");
        ModelAndView mav = new ModelAndView("customer/search");
        mav.addObject("customers", customerService.search(name));
        return mav;
    }
}
""",
    f"{B}/customer/web/CustomerViewController.java": """package com.bank.iprompt.customer.web;

import com.bank.iprompt.customer.service.CustomerService;

public class CustomerViewController extends AbstractController {
    private static final String VIEW = "customer/view";
    private CustomerService customerService;

    protected ModelAndView handleRequestInternal(HttpServletRequest request, HttpServletResponse response) {
        return new ModelAndView(VIEW, "customer", customerService.find(request.getParameter("id")));
    }
}
""",
    f"{B}/customer/service/CustomerService.java": """package com.bank.iprompt.customer.service;

import java.util.List;

public interface CustomerService {
    List search(String name);
    Object find(String id);
}
""",
    f"{B}/customer/service/CustomerServiceImpl.java": """package com.bank.iprompt.customer.service;

import com.bank.iprompt.customer.dao.CustomerDao;
import java.util.List;

public class CustomerServiceImpl implements CustomerService {
    private CustomerDao customerDao;

    public void setCustomerDao(CustomerDao customerDao) {
        this.customerDao = customerDao;
    }

    public List search(String name) {
        return customerDao.findByName(name.toUpperCase());
    }

    public Object find(String id) {
        return customerDao.findById(id);
    }
}
""",
    f"{B}/customer/service/LegacyCustomerServiceImpl.java": """package com.bank.iprompt.customer.service;

import java.util.List;

public class LegacyCustomerServiceImpl implements CustomerService {
    public List search(String name) {
        return null;
    }

    public Object find(String id) {
        return null;
    }
}
""",
    f"{B}/customer/dao/CustomerDao.java": """package com.bank.iprompt.customer.dao;

import java.util.List;

public interface CustomerDao {
    List findByName(String name);
    Object findById(String id);
}
""",
    f"{B}/customer/dao/ibatis/SqlMapCustomerDao.java": """package com.bank.iprompt.customer.dao.ibatis;

import com.bank.iprompt.customer.dao.CustomerDao;
import java.util.List;
import org.springframework.orm.ibatis.support.SqlMapClientDaoSupport;

public class SqlMapCustomerDao extends SqlMapClientDaoSupport implements CustomerDao {
    private static final String FIND_BY_NAME = "Customer.findByName";

    public List findByName(String name) {
        return getSqlMapClientTemplate().queryForList(FIND_BY_NAME, name);
    }

    public Object findById(String id) {
        return getSqlMapClientTemplate().queryForObject("Customer.findById", id);
    }
}
""",
    "src/main/resources/sqlmap/Customer.xml": """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE sqlMap PUBLIC "-//ibatis.apache.org//DTD SQL Map 2.0//EN" "http://ibatis.apache.org/dtd/sql-map-2.dtd">
<sqlMap namespace="Customer">
  <sql id="customerColumns">c.ID, c.NAME, a.CITY</sql>
  <sql id="customerFrom">FROM CUSTOMER c LEFT JOIN ADDRESS a ON a.CUSTOMER_ID = c.ID</sql>
  <select id="findByName" parameterClass="string" resultClass="java.util.HashMap">
    SELECT <include refid="customerColumns"/> <include refid="Customer.customerFrom"/>
    <dynamic prepend="WHERE"><isNotEmpty prepend="AND" property="name">c.NAME LIKE #name#</isNotEmpty></dynamic>
  </select>
  <select id="findById" parameterClass="string" resultClass="java.util.HashMap">
    SELECT <include refid="customerColumns"/> <include refid="customerFrom"/> WHERE c.ID = #value#
  </select>
</sqlMap>
""",
    f"{B}/account/web/AccountOpenAction.java": """package com.bank.iprompt.account.web;

import com.bank.iprompt.account.service.AccountService;
import org.apache.struts.action.Action;

public class AccountOpenAction extends Action {
    private AccountService accountService;

    public ActionForward execute(ActionMapping mapping, ActionForm form, HttpServletRequest request,
                                 HttpServletResponse response) throws Exception {
        accountService.open(request.getParameter("customerId"));
        return mapping.findForward("success");
    }
}
""",
    f"{B}/account/service/AccountService.java": """package com.bank.iprompt.account.service;

public interface AccountService {
    void open(String customerId);
}
""",
    f"{B}/account/service/AccountServiceImpl.java": """package com.bank.iprompt.account.service;

import org.springframework.jdbc.core.JdbcTemplate;

public class AccountServiceImpl implements AccountService {
    private static final String TABLE = "ACCOUNT_AUDIT";
    private static final String AUDIT_SQL = "INSERT INTO " + TABLE + " (CUSTOMER_ID) VALUES (?)";
    private JdbcTemplate jdbcTemplate;

    public void open(String customerId) {
        jdbcTemplate.update("INSERT INTO ACCOUNT (ID, CUSTOMER_ID, STATUS) "
                + "VALUES (ACCOUNT_SEQ.NEXTVAL, ?, 'OPEN')", customerId);
        Long balance = jdbcTemplate.queryForLong("SELECT BALANCE FROM ACCOUNT_BALANCE WHERE CUSTOMER_ID = " + customerId);
        jdbcTemplate.update(AUDIT_SQL, customerId);
    }
}
""",
    f"{W}/jsp/customer/search.jsp": """<%@ page contentType="text/html; charset=UTF-8" %>
<%@ taglib prefix="c" uri="http://java.sun.com/jsp/jstl/core" %>
<%@ include file="/WEB-INF/jsp/common/header.jspf" %>
<form method="post" action="${pageContext.request.contextPath}/customer/search.do">
  <input name="name"/>
</form>
<c:forEach items="${customers}" var="c">
  <a href="${pageContext.request.contextPath}/customer/view.do?id=${c.ID}">${c.NAME}</a>
</c:forEach>
<img src="${pageContext.request.contextPath}/images/logo.gif"/>
""",
    f"{W}/jsp/customer/view.jsp": """<%@ include file="/WEB-INF/jsp/common/header.jspf" %>
<a href="#" onclick="openAccount('/account/open.do')">Open an account</a>
""",
    f"{W}/jsp/common/header.jspf": """<a href="${pageContext.request.contextPath}/home.do">Home</a>
""",
    f"{W}/jsp/account/open.jsp": """<%@ taglib uri="/WEB-INF/struts-html.tld" prefix="html" %>
<html:form action="/account/open"><html:submit/></html:form>
""",
    f"{W}/jsp/account/opened.jsp": "<p>Account opened</p>\n",
}
