# Code Brain (local)

A standalone service that keeps a code graph of the monolith and the migrated services, versioned by commit, and
answers Migration Studio over [contracts/codebrain/v1](../../contracts/codebrain/v1/openapi.yaml). The Studio reaches
it only through that contract (its `http` provider), so it can be replaced by another Code Brain and this folder
deleted without changing the Studio.

## Run it

```bash
cd services/codebrain
python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'

# storage: its own database or schema (default: data/codebrain.db, SQLite)
export CODEBRAIN_DATABASE_URL='postgresql+psycopg://user:pw@host:5432/db?options=-csearch_path%3Dcodebrain'
export CODEBRAIN_TOKEN=...            # optional: the bearer token callers must present

.venv/bin/python -m codebrain repo-add --project default --repo monolith --role monolith --path /path/to/clone-or-mirror
.venv/bin/python -m codebrain index --project default --repo monolith --ref main
.venv/bin/python -m codebrain serve --port 8080
```

Then point the Studio at it: project settings `codebrain_provider=http`, `codebrain_url=http://<host>:8080`, and
`STUDIO_CODEBRAIN_TOKEN` in the backend's environment when a token is set. CI calls `POST /v1/sync` with the merge
commit after each merge; only the files that changed are parsed again.

## Coverage report (to run where the code can't leave)

```bash
.venv/bin/python -m codebrain repo-add --project bank --repo iprompt --role monolith --path /path/to/clone
.venv/bin/python -m codebrain report --project bank --repo iprompt --ref main          # numbers only
.venv/bin/python -m codebrain report --project bank --repo iprompt --ref main --names  # + names: keep inside
```

It indexes the commit and prints what share of calls, iBatis statement ids, endpoints, page links, returned views
and SQL the graph resolved, how the pages are reached, the Spring XML wirings, and which kinds of code it doesn't read
yet are present (Tiles, Web Flow, `web.xml` mappings, `StringBuilder` SQL, Lombok, JavaScript URLs, stored
procedures, JPA). The default output holds counts and file extensions only, no class, method, table, page, URL or
path, so it can be sent out (`tests/test_report.py` checks this). `--names` adds the most-missed names.

## What it reads

| Files | What becomes graph |
|---|---|
| `*.java` (tree-sitter) | classes, methods (parameters, return types), Spring `@*Mapping` endpoints, calls with their receiver's type, `@Autowired` fields, view names a controller returns (`"cart/Cart"`, `new ModelAndView(VIEW)`, `redirect:`), SQL written in strings (`jdbcTemplate.update("INSERT ..." + ...)`), iBatis calls naming a statement, `getMethod("x")` reflection; string constants of the file stand in wherever a literal would |
| MyBatis `<mapper>` / iBatis `<sqlMap>` XML | SQL statements, with their `<sql>`/`<include refid>` fragments put in, and the tables they read and write (sqlglot, Oracle dialect) |
| Spring XML `<beans>` | which bean each `<property ref>` / `<constructor-arg ref>` wires in (it decides the implementation a field gets); controllers mapped by bean name (`<bean name="/x.do">`) or a `SimpleUrlHandlerMapping` |
| `struts-config.xml` | `/x.do` actions to their action class, and the pages of their `input` and `<forward>`s |
| `*.jsp`, `*.jspf`, `*.tag` | a page, the URLs its forms, links, `<html:form>`/`<html:link>` tags and scripts call, the pages it includes |
| `pom.xml` | modules and the libraries they depend on |

Calls are resolved per commit: imports, same package, nested types, declared field/parameter/local types, the
return type of a chained call, superclasses, the implementation Spring XML wires into the field, an interface's only
implementation, overloads by argument types, a MyBatis mapper method to its statement, an iBatis call to the
statement it names. A guess (a name unique in the code, several implementations, reflection) is kept with
`confidence: low`. A feature can start at a URL, a controller method, an SQL statement, a class or a page.

Getters, setters and generated code (MyBatis Generator / Abator `Example` classes) stay in the graph but are left out
of the facts agents get, and code used by 10+ classes outside a feature is reported as a hotspot rather than listing
its every caller.

## Measured

The bank's monolith can't be cloned outside the bank, so the graph is measured on public code and on a sample in its
shape:

- **macrozheng/mall** (Spring MVC + MyBatis, 637 indexed files): full index ~7.5 s on SQLite, ~8 s on PostgreSQL;
  queries 0.03–0.15 s. 96.4% of calls into the application's own code resolved; 30 of 13,271 edges low confidence
  (misses: Lombok accessors, untyped lambda parameters). All 246 endpoints routed, all 904 mapper methods linked to
  their SQL. Hand-checked: cart add exact; product create complete once reflection is followed.
- **mybatis/jpetstore-6** (Spring MVC + MyBatis + JSP, 77 files): 17 of 20 pages link to the endpoints they call;
  16 of 20 are linked from the controller that renders them (the other 4 are only included); a feature started at
  `cart/Cart.jsp` reaches the cart and order endpoints down to their tables.
- **tests/iprompt_sample.py**: Spring 3 XML wiring with two implementations of a service, XML-mapped controllers,
  iBatis `SqlMapClientDaoSupport` DAOs with `<include>` fragments, Struts actions and forwards, `JdbcTemplate` SQL
  built from strings and constants, JSPs: each chain resolved end to end (tests/test_iprompt_shape.py).

## Not read yet

Tiles definitions, Spring Web Flow, `web.xml` servlet mappings, SQL assembled across statements (`StringBuilder`),
Lombok-generated accessors, `MultiActionController` method-name resolvers, URLs built in JavaScript at run time. The
monolith's carved-out domain modules aren't yet told apart from legacy code (everything in a `monolith` repository
is `legacy`), and there are no trace links yet.

## Tests

```bash
.venv/bin/python -m pytest -q                       # SQLite
CODEBRAIN_TEST_DATABASE_URL='postgresql+psycopg://...?options=-csearch_path%3Dcodebrain_test' .venv/bin/python -m pytest -q
```
