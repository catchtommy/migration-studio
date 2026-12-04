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

The settings can also go in a `.env` file instead of the environment (see `.env.example`). It is read from the folder
the Code Brain is started from, then from `services/codebrain/`, or from the file `CODEBRAIN_ENV_FILE` names. A
variable set in the environment wins over the file.

Then point the Studio at it: project settings `codebrain_provider=http`, `codebrain_url=http://<host>:8080`, and
`STUDIO_CODEBRAIN_TOKEN` in the backend's environment when a token is set. CI calls `POST /v1/sync` with the merge
commit after each merge; only the files that changed are parsed again.

Each of the project's repositories (the monolith, and each domain's services) is its own graph. Calls between them
are found from the code: a method's HTTP call (RestTemplate, RestClient, WebClient, a Feign client) is matched by verb
and path to the endpoint that answers it in another repository (`GET /v1/links`; a call whose base URL comes from
configuration matches the end of the endpoint's path, with low confidence). The neighbours, a path, a feature's flow
and the domain map follow these calls. The API contracts the Studio registers with its anchors name the calls they
cover; what doesn't fit them shows with drift (`unserved_operations`: a provided contract's operation nothing answers;
`undeclared_calls`: a call between domains no contract covers, or an internal API call nothing answers). These are
there to review: nothing stops a run because of them.

A modernised service's JPA is read like iBatis SQL: an `@Entity`'s table (`@Table`, else Spring Boot's naming,
`LoanApplication` → `LOAN_APPLICATION`, plus its secondary, join and collection tables), a Spring Data repository's
declared queries (`@Query`, native or JPQL, `@Modifying`, derived `findBy…`/`deleteBy…`) and the CRUD methods it
inherits (`save`, `findById`, `delete`…), and `EntityManager` calls (`persist`, `merge`, `remove`, `find`,
`createQuery`).

The answers that read the whole graph (the code map, drift and the domain map) are worked out once per commit and
set of registered domains, and kept in memory. After a sync, and after the Studio registers its domains, the Code
Brain works them out in the background, so the Code Graph pages answer straight away instead of waiting (or timing
out) on first use. `CODEBRAIN_WARM=0` turns that off; they are then worked out when first asked. A restart empties
the memory, so the first request after one takes the full time.

Its tables are created and upgraded by its own migrations (`codebrain/migrations`, version table
`cg_alembic_version`) when it starts; a database from before migrations is taken as the baseline and upgraded.

**Services and their domains.** The Studio registers each domain's service repositories itself (`PUT /v1/repos`), from
the repositories in the domains' Agent inputs, whenever it registers the domains: id = the repository's name (e.g.
`loan-service`) and the domain it serves. The Code Brain keeps its own mirror of each, in `CODEBRAIN_DATA_DIR/repos`,
and never writes to anyone else's: cloned in the background from the Studio's mirror when it can read it (a shared
disk: no credentials needed), else from the URL (this machine's git credentials), with the URL as a second remote so a
merge the Studio hasn't fetched yet can still be fetched. It is then indexed at its default branch; Sync status shows
"cloning", then "synced" or why it failed. One registered by hand keeps its id and its copy: by hand,
`repo-add --project default --repo loan-service --role service --domain loan --path ...`.

## Where code stands in a domain's migration

Every fact carries a `lifecycle`:

| lifecycle | what |
|---|---|
| `legacy` | the monolith's own code |
| `module` | a domain module carved out in the monolith (the canary): code in the module folders the Studio sends with the domain's anchors (`module_paths`, from the project's module folder patterns, e.g. `loan-domain/`); for a domain without folders, code in its `module_packages` (`<prefix>.<domain>`). Folders decide when given, as the legacy code may be in a package of the module's name |
| `service` | a migrated service |
| `deprecated` | a module whose traffic has all moved to its service: `PUT /v1/domains/{domain}/module-state {"state": "deprecated"}` (the Studio's domain page, Module & service). It is no longer offered for reuse, and impact lists its files as code to delete |

`GET /v1/domains/{domain}/parity` pairs the module's endpoints with the service's by verb and path (path variables
named alike, `{id}` = `{loanId}`), and lists what only one side has: what the parity tests compare and the canary
switch routes between. The Studio gives the pairs to the steps that put module and service side by side (Integrate
monolith, the acceptance tests).

## The Code Graph view

The Studio's Code graph page (Explorer, Feature flow, Trace, Domain map, Changes) asks the v1.1 endpoints:
`/v1/search`, `/v1/neighbors` (in, out or both, 1 to 6 hops, by edge kind), `/v1/features/{domain}/{key}/subgraph`,
`/v1/path` (shortest path, as the code runs or either way), `/v1/diff` (files and types added, changed, removed between
two indexed commits), `/v1/domain-map`, `/v1/source` (the lines a node cites) and `/v1/resolve` (the code each name a
document gives points to: how the Studio turns its approved documents into trace links). A node is named by a ref,
`<repo_id>:<node id>`; answers stop at 300 nodes.

## Discovery

Before any domain exists, `GET /v1/discovery/code-map` clusters the monolith by how its code hangs together: calls,
injections and creations, what a class extends or implements (one unit with its interface), and the tables its SQL
writes and reads, by Louvain community detection (networkx, fixed seed, the graph built in name order: the same commit
gives the same clusters). It is built for monoliths that aren't packaged or layered by domain:

- **God classes** (`CODEBRAIN_GOD_METHODS`, default 25 real methods or more) are clustered method by method, so one
  class serving several business areas doesn't glue them together; it is placed where most of its methods go and
  listed with the clusters its methods went to.
- **Shared code** (called by `CODEBRAIN_SHARED_SHARE` of all classes, default 5%, at least 8) and **hubs** (calling
  that many: facades, base actions) are set apart.
- **Core tables** (read all over) count for less when read; writing a table always binds.
- `CODEBRAIN_CLUSTER_RESOLUTION` (default 0.6; below 1 gives fewer, larger clusters) tunes the grain. On mall, 0.6
  gives 22 clusters that follow its business capabilities (largest 9% of the classes, modularity 0.83).

`POST /v1/discovery/entry-points {project, clusters, sha, packages, files}` lists a domain's URLs, scheduled jobs and
message listeners, with the tables each writes and reads and the code outside the domain it reaches. By `clusters`
(the ids a context was made of, at the commit of that code map) it works however the code is packaged; `packages` and
`files` add to them, or stand alone. `GET /v1/discovery/drift` measures the code against the registered domains and
features after each sync. All are worked out once per indexed commit.

**Whose code is whose.** Every fact, impact file, the drift and the domain map name the domain that owns the code,
the most specific first: a domain module or service; then an owned method (`Class#method`, of a class split between
domains), an owned class, the longest owned package; a table's owner. The Studio turns the clusters each approved
bounded context was made of into owned classes and methods (`POST /v1/discovery/cluster-members`, by name, so they
outlast the commit), and checks a functional allocation's code references against their owners (`POST /v1/owners`).

To judge how a monolith clusters without its code leaving the bank:

```bash
.venv/bin/python -m codebrain code-map --project bank          # numbers only: sizes, largest share, modularity, ...
```

It names no class, package, table or URL. A largest cluster well above 25% of the classes, or modularity at 0.3 or
below, means the code is tangled: lower `CODEBRAIN_GOD_METHODS` or `CODEBRAIN_SHARED_SHARE`, or raise the resolution,
and run it again. The agents are told when the code clusters weakly, and to lean on reading the code there.

## MCP

The same questions as MCP tools (`feature_context`, `impact`, `reuse_check`, `parity`, `status`; all read-only),
for an IDE assistant or a CLI agent:

```bash
.venv/bin/python -m codebrain mcp                  # stdio: configure the agent to start this command
.venv/bin/python -m codebrain mcp --http 8766      # streamable HTTP on 127.0.0.1:8766/mcp (no authentication)
```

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
| `*.java` (tree-sitter) | classes, methods (parameters, return types), Spring `@*Mapping` endpoints, scheduled jobs and message listeners (`@Scheduled`, `@JmsListener`, `@KafkaListener`, `@RabbitListener`, `@EventListener`, a Quartz job's `execute`), calls with their receiver's type, `@Autowired` fields, view names a controller returns (`"cart/Cart"`, `new ModelAndView(VIEW)`, `redirect:`), SQL written in strings (`jdbcTemplate.update("INSERT ..." + ...)`), iBatis calls naming a statement, `getMethod("x")` reflection; string constants of the file stand in wherever a literal would |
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
CODEBRAIN_TEST_DATABASE_URL='oracle+oracledb://codebrain_test:pw@host:1521/?service_name=...' .venv/bin/python -m pytest -q
```

Run on SQLite and PostgreSQL. **Not yet run on Oracle** (no Oracle database is reachable from the development
machine); written for it: identity primary keys, IN lists cut to 900 values, JSON kept as text, no partial indexes.
Run the suite above against an empty Oracle schema before using one.
