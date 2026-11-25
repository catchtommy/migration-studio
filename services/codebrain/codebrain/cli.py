"""codebrain repo-add | index | serve.

  codebrain repo-add --project default --repo monolith --role monolith --path /data/repos/default/mirror.git
  codebrain index --project default --repo monolith --ref main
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
    add.add_argument("--path", required=True, help="a local clone or mirror")
    add.add_argument("--url", default="")
    idx = sub.add_parser("index", help="index a repository at a commit, branch or tag")
    idx.add_argument("--project", required=True)
    idx.add_argument("--repo", required=True)
    idx.add_argument("--ref", default="HEAD")
    serve = sub.add_parser("serve", help="answer contracts/codebrain/v1 over HTTP")
    serve.add_argument("--host", default="0.0.0.0")
    serve.add_argument("--port", type=int, default=8080)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    from codebrain import indexer
    if args.command == "repo-add":
        indexer.add_repo(args.project, args.repo, args.path, args.role, args.url)
        print(f"Registered {args.repo} ({args.role}) in {args.project}")
    elif args.command == "index":
        print(json.dumps(indexer.index(args.project, args.repo, args.ref), indent=2))
    else:
        import uvicorn
        uvicorn.run("codebrain.api:app", host=args.host, port=args.port)


if __name__ == "__main__":
    main()
