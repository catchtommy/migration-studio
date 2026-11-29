# CI templates

| File | Platform | What it does |
|---|---|---|
| `gitlab/codebrain-sync.yml` | GitLab CI (the monolith) | After a merge to the default branch, tells the code graph to index that commit |
| `azure/codebrain-sync.yml` | Azure Pipelines (the services) | The same, as a steps template for the service's pipeline |

Both call `POST $CODEBRAIN_URL/v1/sync {project, repo_id, sha}` (`contracts/codebrain/v1`). `repo_id` is the repository's id in the code graph:
the monolith's as registered (e.g. `monolith`), a service's its repository name (e.g. `loan-service`, as the Studio
registers it; Code graph → Sync status lists them). Pointing them at
another Code Brain (Cogito) is a change of `CODEBRAIN_URL` and its token. Merge/pull request pipelines never call it:
the graph holds merged code only.

The checks that gate a migration (build, ArchUnit module boundaries, acceptance and parity tests, coverage of the
canary switch) are the repositories' own pipelines. The Studio opens a draft merge/pull request after each push and
shows whatever those pipelines report at the gates that review built code (Approve domain service, Approve
orchestrator, Release); people decide there.
