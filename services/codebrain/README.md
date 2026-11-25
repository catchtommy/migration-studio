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

## What it reads

| Files | What becomes graph |
|---|---|
| `*.java` (tree-sitter) | classes, methods (parameters, return types), Spring `@*Mapping` endpoints, calls with their receiver's type, `@Autowired` fields, `getMethod("x")` reflection |
| MyBatis `<mapper>` / iBatis `<sqlMap>` XML | SQL statements and the tables they read and write (sqlglot, Oracle dialect) |
| `struts-config.xml` | `/x.do` actions to their action class |
| `pom.xml` | modules and the libraries they depend on |

Calls are resolved per commit: imports, same package, nested types, declared field/parameter/local types, the
return type of a chained call, superclasses, an interface's only implementation, overloads by argument types, a
MyBatis mapper method to its statement, an iBatis call to the statement it names. A guess (a name unique in the code,
several implementations, reflection) is kept with `confidence: low`.

Getters, setters and generated code (MyBatis Generator / Abator `Example` classes) stay in the graph but are left out
of the facts agents get, and code used by 10+ classes outside a feature is reported as a hotspot rather than listing
its every caller.

## Measured on a stand-in

The real monolith wasn't available, so it was measured on `macrozheng/mall` (Spring MVC + MyBatis, 637 indexed
files, 524 Java): 

- Full index: ~7 s on SQLite, ~8 s on PostgreSQL; queries 0.03–0.15 s.
- 96.4% of calls into the application's own code resolved; 30 of 13,271 edges low confidence. Most misses are Lombok
  getters/setters (not in the source) and lambda parameters (type not declared).
- All 246 endpoints routed; all 904 mapper methods linked to their SQL; every statement got its tables.
- Hand-checked chains: cart add complete and exact; product create complete once reflection
  (`relateAndInsertList(dao, ...)` → `insertList`) was followed (7 tables, low confidence).

## Not read yet

JSPs, Spring XML bean wiring, SQL built in Java strings, MyBatis `<include>` fragments, mapping paths built from
constants, Lombok-generated accessors. The monolith's carved-out domain modules aren't yet told apart from legacy
code (everything in a `monolith` repository is `legacy`), and there are no trace links yet.

## Tests

```bash
.venv/bin/python -m pytest -q                       # SQLite
CODEBRAIN_TEST_DATABASE_URL='postgresql+psycopg://...?options=-csearch_path%3Dcodebrain_test' .venv/bin/python -m pytest -q
```
