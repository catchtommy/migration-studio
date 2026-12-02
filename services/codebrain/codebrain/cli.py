"""codebrain repo-add | index | report | serve.

  codebrain repo-add --project default --repo monolith --role monolith --path /data/repos/default/mirror.git
  codebrain index --project default --repo monolith --ref main
  codebrain report --project default --repo monolith --ref main     # numbers only: safe to send out
  codebrain code-map --project default                                # how the code clusters, numbers only
  codebrain serve --port 8080
"""

import argparse
import json
import logging


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="codebrain")
    sub = parser.add_subparsers(dest="command", required=True)
    add = sub.add_parser("repo-add", help="register a repository of a project")
    add.add_argument("--project", required=True)
    add.add_argument("--repo", required=True, help="its id, as CI and the Studio name it")
    add.add_argument("--role", required=True, choices=("monolith", "service"))
    add.add_argument("--domain", default=None, help="the domain a service repository serves")
    add.add_argument("--path", required=True, help="a local clone or mirror")
    add.add_argument("--url", default="")
    idx = sub.add_parser("index", help="index a repository at a commit, branch or tag")
    idx.add_argument("--project", required=True)
    idx.add_argument("--repo", required=True)
    idx.add_argument("--ref", default="HEAD")
    rep = sub.add_parser("report", help="index, then print how well the graph covers the repository (numbers only)")
    rep.add_argument("--project", required=True)
    rep.add_argument("--repo", required=True)
    rep.add_argument("--ref", default="HEAD")
    rep.add_argument("--json", action="store_true", help="print JSON instead of text")
    rep.add_argument("--names", action="store_true",
                     help="also list the most-missed names (classes, methods, URLs): keep this output inside")
    cmap = sub.add_parser("code-map", help="how the monolith clusters into candidate contexts (numbers only)")
    cmap.add_argument("--project", required=True)
    cmap.add_argument("--sha", default=None, help="an indexed commit (default: the latest synced)")
    cmap.add_argument("--json", action="store_true", help="print JSON instead of text")
    serve = sub.add_parser("serve", help="answer contracts/codebrain/v1 over HTTP")
    serve.add_argument("--host", default="0.0.0.0")
    serve.add_argument("--port", type=int, default=8080)
    mcp = sub.add_parser("mcp", help="answer the same questions as MCP tools (stdio, or HTTP on 127.0.0.1)")
    mcp.add_argument("--http", type=int, default=None, metavar="PORT", help="streamable HTTP on this local port")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    from codebrain import config
    for path in config.load_env():  # before anything reads its settings (the environment still wins)
        logging.getLogger("codebrain").info("Settings read from %s", path)

    from codebrain import indexer
    if args.command == "repo-add":
        indexer.add_repo(args.project, args.repo, args.path, args.role, args.url, args.domain)
        print(f"Registered {args.repo} ({args.role}) in {args.project}")
    elif args.command == "index":
        print(json.dumps(indexer.index(args.project, args.repo, args.ref), indent=2))
    elif args.command == "report":
        from codebrain import report
        result = report.build(args.project, args.repo, args.ref, names=args.names)
        print(json.dumps(result, indent=2) if args.json else report.text(result))
    elif args.command == "code-map":
        from codebrain import discovery
        result = discovery.code_map_report(args.project, args.sha)
        print(json.dumps(result, indent=2) if args.json else discovery.report_text(result))
    elif args.command == "mcp":
        from codebrain import mcp_server
        mcp_server.run(args.http)
    else:
        import uvicorn
        uvicorn.run("codebrain.api:app", host=args.host, port=args.port)


if __name__ == "__main__":
    main()
