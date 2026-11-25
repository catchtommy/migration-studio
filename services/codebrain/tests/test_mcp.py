"""The MCP tools answer what the HTTP contract answers (codebrain/mcp_server.py)."""

import asyncio
import json

from codebrain import mcp_server
from test_lifecycle import _repos


def _call(name: str, **arguments) -> dict:
    result = asyncio.run(mcp_server.server.call_tool(name, arguments))
    blocks = result[0] if isinstance(result, tuple) else getattr(result, "content", result)
    return json.loads(blocks[0].text)


def test_the_tools_are_read_only_and_answer_from_the_graph(tmp_path):
    _repos(tmp_path)
    tools = {t.name: t for t in asyncio.run(mcp_server.server.list_tools())}
    assert set(tools) == {"feature_context", "impact", "reuse_check", "parity", "status"}
    assert all(t.annotations.read_only_hint for t in tools.values())

    facts = _call("feature_context", project="p", domain="loan", feature="create")["facts"]
    assert {"name": "LoanApi.create", "lifecycle": "module"}.items() <= next(
        f for f in facts if f["name"] == "LoanApi.create").items()
    assert {p["route"] for p in _call("parity", project="p", domain="loan")["pairs"]} == {"POST /api/loans",
                                                                                         "GET /api/loans/{}"}
    files = _call("impact", project="p", domain="loan", feature="create")["files"]
    assert any(f["path"].endswith("LoanApi.java") for f in files)
    assert {r["repo_id"] for r in _call("status", project="p")["repos"]} == {"monolith", "loan-svc"}
