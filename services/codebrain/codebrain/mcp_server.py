"""The code graph as MCP tools, for agents outside the Studio (an IDE assistant, a CLI agent) to ask the same questions
the Studio asks over HTTP (contracts/codebrain/v1): read-only, every answer citing files and lines at a commit.

    codebrain mcp                      # stdio: the agent starts it
    codebrain mcp --http 8766          # streamable HTTP on 127.0.0.1 only (no authentication: keep it local)
"""

from codebrain import query
from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

READ_ONLY = ToolAnnotations(read_only_hint=True, idempotent_hint=True, open_world_hint=False)

server = MCPServer(
    name="codebrain",
    title="Migration Studio code graph",
    instructions=(
        "A code graph of a legacy Java monolith (Spring, Struts, MyBatis/iBatis, JSP) and the services migrated from "
        "it. Start from a feature (feature_context) instead of searching the code hop by hop; read the cited lines "
        "before relying on a fact marked low confidence. Each fact's lifecycle says where the code stands: legacy "
        "(the monolith's own), module (a domain module carved out in the monolith), service, or deprecated."),
)


@server.tool(annotations=READ_ONLY)
def feature_context(project: str, domain: str, feature: str, sha: str | None = None) -> dict:
    """A feature's code from its entry points (URLs, actions, mapper statements) down to the SQL and tables, each fact
    with the file and lines it comes from. `sha`: a monolith commit (default: the latest synced)."""
    return query.feature_context(project, domain, feature, sha)


@server.tool(annotations=READ_ONLY)
def impact(project: str, domain: str | None = None, feature: str | None = None, paths: list[str] | None = None,
           sha: str | None = None) -> dict:
    """Who and what a change reaches: the files of a feature (or of the given paths), the code outside it that calls
    them, the widely used code it relies on (hotspots), and the tables it shares."""
    ref = {"domain": domain, "key": feature} if domain and feature else None
    return query.impact(project, feature=ref, files=[{"repo": "", "path": p} for p in paths or []], sha=sha)


@server.tool(annotations=READ_ONLY)
def reuse_check(project: str, capability: str, domain: str | None = None) -> dict:
    """APIs that already exist in the migrated code (services, and domain modules in the monolith that aren't
    deprecated) and look like the capability, and every API of the domain's own."""
    return query.reuse_check(project, capability, domain)


@server.tool(annotations=READ_ONLY)
def parity(project: str, domain: str) -> dict:
    """The domain module's endpoints paired with its service's (same verb and path): what parity tests compare and the
    canary switch routes between, and what only one side has."""
    return query.parity(project, domain)


@server.tool(annotations=READ_ONLY)
def status(project: str) -> dict:
    """The project's repositories (monolith, services) and the commit each is indexed at."""
    return query.status(project)


def run(http_port: int | None = None) -> None:
    if http_port:
        server.run(transport="streamable-http", host="127.0.0.1", port=http_port)
    else:
        server.run(transport="stdio")
