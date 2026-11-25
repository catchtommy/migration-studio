"""LangGraph workflow: agent stages run in order; gates pause with `interrupt()` until a human decides.
One graph is built per workflow definition (each run uses the snapshot of the workflow it started with).

A gate resumes with {"decision": "approve"} or {"decision": "reject", "target_stage": ..., "comments": ...}.
Rejection rolls the workspace back to where the target stage started and re-runs from there with the comments.
"""

import subprocess
from pathlib import Path

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt
from sqlalchemy import func, select

from app import agent_store, contracts_store, discovery_store, domain_modules, modulith_scope
from app import legacy, projects, workspace
from app.agents import get_agent
from app.agents.base_agent import AgentContext, AgentInputs, ArtifactOut, PriorDocument, docs_dir
from app.agents.common import kind
from app.db.models import Approval, Artifact, Domain, Feature, Run, StageExecution, utcnow
from app.db.session import emit, session_scope
from app.domain_store import normalize_inputs
from app.orchestrator import questions
from app.orchestrator.stages import FOLLOWS_DOCUMENTS, StageDef, Workflow
from app.orchestrator.state import MigrationState
from app.settings_store import get_all as get_settings
from app.tools import git_ops

MAX_DOCUMENT_BYTES = 5_000_000


def _project_of(run_id: str) -> str:
    with session_scope() as s:
        return s.get(Run, run_id).project


def _workspace_of(run_id: str) -> Path:
    """Where the run's workspace is. Not part of the graph's state: checkpoints of older runs saved the path it had when
    they started, and the data folder may have moved since."""
    with session_scope() as s:
        return Path(s.get(Run, run_id).workspace)


def _set_run(run_id: str, **fields) -> None:
    with session_scope() as s:
        run = s.get(Run, run_id)
        for k, v in fields.items():
            setattr(run, k, v)


def _domain_guidance(agent_inputs: dict, stage: str) -> dict:
    """The domain's guidance for a stage's agent (where to look, notes): its own, and for an agent that does the work
    of several (the lean workflow's), the guidance given to those agents too."""
    from app.agents.defaults import MERGED_FROM

    paths: list[str] = []
    notes: list[str] = []
    for key in (stage, *MERGED_FROM.get(stage, ())):
        given = normalize_inputs(agent_inputs.get(key))
        paths += [p for p in given["paths"] if p not in paths]
        if given["notes"] and given["notes"] not in notes:
            notes.append(given["notes"])
    return {"paths": paths, "notes": "\n\n".join(notes)}


def _inputs(run_id: str, stage: str) -> AgentInputs:
    with session_scope() as s:
        run = s.get(Run, run_id)
        domain = s.get(Domain, (run.project, run.domain))
        run_inputs = normalize_inputs(run.inputs)
        label = "this operation" if (run.scope or "operation") == "operation" else "this discovery run"
        if domain is None:
            name = "Whole monolith" if run.domain == discovery_store.MONOLITH else run.domain
            return AgentInputs(domain_name=name, run_paths=run_inputs["paths"], run_notes=run_inputs["notes"],
                               run_label=label)
        stage_inputs = _domain_guidance(domain.agent_inputs or {}, stage)
        feature, others = None, []
        if (run.scope or "operation") == "operation":  # a migration covers one feature of the domain: say which
            rows = s.scalars(select(Feature).where(Feature.project == run.project, Feature.domain == run.domain)
                             .order_by(Feature.key)).all()
            info = lambda f: {"key": f.key, "name": f.name, "description": f.description,  # noqa: E731
                              "entry_points": f.entry_points or [], "tables": f.tables or [], "calls": f.calls or [],
                              "used_by": f.used_by or []}
            feature = next((info(f) for f in rows if f.key == run.operation), None)
            others = [info(f) for f in rows if f.key != run.operation]
        return AgentInputs(
            domain_name=domain.name, domain_description=domain.description, domain_context=domain.context,
            stage_paths=stage_inputs["paths"], stage_notes=stage_inputs["notes"],
            run_paths=run_inputs["paths"], run_notes=run_inputs["notes"], run_label=label,
            feature=feature, other_features=others,
        )


def _ownership() -> dict[str, dict]:
    with session_scope() as s:
        return {d.key: {"tables": d.owned_tables or [], "packages": d.owned_packages or []}
                for d in s.scalars(select(Domain).where(Domain.project == projects.current()))}


def _previous_artifacts(workflow: Workflow, run_id: str, stage: StageDef) -> list[PriorDocument]:
    """The documents in effect from each earlier stage this stage uses: the same versions the step finds in its
    workspace (not a failed or rolled-back attempt's). Contents come from the database, which holds reviewers' manual
    edits."""
    sources = workflow.inputs_of(stage.key)
    docs = {(src, path): content for path, (src, content)
            in workspace.effective_documents_by_stage(run_id, stage.key).items() if src in sources}
    return [PriorDocument(stage=source, stage_title=workflow.by_key[source].title, path=path,
                          content=content if stage.include_content else None)
            for (source, path), content in sorted(docs.items(), key=lambda d: (sources.index(d[0][0]), d[0][1]))]


def _record_inputs(run_id: str, exec_id: int, workflow: Workflow, stage: StageDef, ctx: AgentContext) -> None:
    """What the attempt is given, kept on it (shown to users with runs.inspect): the earlier documents it uses with
    the attempt that produced each, and the full prompt its agent gets (the same functions the agents call). Never
    fails the step."""
    import json
    import logging

    from app.agents import common

    try:
        sources = set(workflow.inputs_of(stage.key))
        versions = workspace.document_versions(run_id, stage.key)
        with session_scope() as s:
            latest = {st: n for st, n in s.execute(
                select(StageExecution.stage, func.max(StageExecution.attempt)).where(
                    StageExecution.run_id == run_id, StageExecution.status == "completed",
                    StageExecution.stage.in_(sources or {""})).group_by(StageExecution.stage))}
        changed = set(ctx.changed_inputs or [])
        inputs = [{"path": d.path, "stage": d.stage, "stage_title": d.stage_title,
                   "attempt": (versions.get(d.path) or {}).get("attempt"),
                   "artifact_id": (versions.get(d.path) or {}).get("artifact_id"),
                   "newer_attempt": (latest.get(d.stage) if latest.get(d.stage, 0) > ((versions.get(d.path) or {})
                                                                                     .get("attempt") or 0) else None),
                   "changed": d.path in changed} for d in ctx.previous_artifacts]
        prompt = None
        if ctx.config:
            prompt = json.dumps({"system": common.system_prompt(ctx), "brief": common.brief(ctx),
                                 "tools": common.tools_of(ctx), "mode": ctx.config.get("mode"),
                                 "provider": (ctx.settings or {}).get("ai_provider")})
        with session_scope() as s:
            ex = s.get(StageExecution, exec_id)
            ex.inputs, ex.prompt = inputs, prompt
    except Exception:  # noqa: BLE001 - a record for people; the step runs without it
        logging.getLogger(__name__).exception("Could not record what %s was given", stage.key)


def _locked_documents(workflow: Workflow, run_id: str, stage: StageDef) -> set[str]:
    """The documents of the steps a gate before this one approved (their latest attempt): this step may not change
    them, so what was approved stays what was approved."""
    position = workflow.keys.index(stage.key)
    approved = {r for g in workflow.stages[:position] if g.kind == "gate" for r in g.reviews} - {stage.key}
    if not approved:
        return set()
    with session_scope() as s:
        rows = s.execute(select(Artifact.stage, Artifact.attempt, Artifact.path).where(
            Artifact.run_id == run_id, Artifact.stage.in_(approved))).all()  # paths only, not the documents' text
        latest = {}
        for a in rows:
            latest[a.stage] = max(latest.get(a.stage, 0), a.attempt)
        return {a.path for a in rows if a.attempt == latest[a.stage]}


def _back_to(path: Path, branch: str, sha: str) -> None:
    """Put a repository back on the run's branch at `sha`, whatever branch an agent left it on."""
    current = subprocess.run(["git", "symbolic-ref", "--quiet", "--short", "HEAD"], cwd=path, capture_output=True,
                             text=True).stdout.strip()
    if current != branch:
        git_ops.git(path, "checkout", "--quiet", "--force", "-B", branch, sha)
    git_ops.reset_hard(path, sha)


def _repo_left(ws: Path, path: Path, branch: str, start: str) -> str | None:
    """Why a step's repository is not where a step may leave it, or None: still on the run's feature branch, with the
    commit the step started from in its history (an agent commits on top, or reverts; it never moves or rewrites)."""
    name = subprocess.run(["git", "symbolic-ref", "--quiet", "--short", "HEAD"], cwd=path, capture_output=True,
                          text=True).stdout.strip()
    root = ws.resolve()
    where = path.resolve().relative_to(root).as_posix() if path.resolve() != root else "the workspace root"
    if not git_ops.has_commits(path):
        return f"{where} has no commit any more: its git history was removed or re-initialised (`git init`)"
    if name != branch:
        return f"{where} is on {name or 'a detached HEAD'}, not the run's branch {branch}"
    if subprocess.run(["git", "merge-base", "--is-ancestor", start, "HEAD"], cwd=path).returncode != 0:
        return f"{where} no longer has the commit the step started from ({start[:10]}): its history was rewritten"
    return None


def _previous_outputs(run_id: str, stage: str) -> list[str]:
    """The documents of the stage's latest completed attempt, for a re-run that updates them."""
    with session_scope() as s:
        latest = s.scalar(select(func.max(StageExecution.attempt)).where(
            StageExecution.run_id == run_id, StageExecution.stage == stage, StageExecution.status == "completed"))
        if latest is None:
            return []
        return list(s.scalars(select(Artifact.path).where(Artifact.run_id == run_id, Artifact.stage == stage,
                                                          Artifact.attempt == latest).order_by(Artifact.id)))


def _stopped_attempt(run_id: str, stage: str) -> dict | None:
    """The stage's latest attempt when it stopped (failed) with its work kept (end_sha set by _keep_stopped_work), for
    a retry to continue from: its documents and where its repositories were."""
    with session_scope() as s:
        ex = s.scalar(select(StageExecution).where(StageExecution.run_id == run_id, StageExecution.stage == stage)
                      .order_by(StageExecution.attempt.desc(), StageExecution.id.desc()).limit(1))
        if ex is None or ex.status != "failed" or not ex.end_sha:
            return None
        documents = {a.path: a.content for a in s.scalars(select(Artifact).where(
            Artifact.run_id == run_id, Artifact.stage == stage, Artifact.attempt == ex.attempt).order_by(Artifact.id))}
        return {"attempt": ex.attempt, "error": ex.error or "", "start": ex.start_sha, "end": ex.end_sha,
                "repos": dict(ex.repos or {}), "documents": documents}


def _code_kept(stopped: dict, ws: Path, head: str, nested: list[dict], nested_heads: dict[str, str]) -> bool:
    """Whether the repositories still have what the stopped attempt left: its last commit in each, at their head or
    under it. Under it when something came on top since, such as the latest of the feature branch from git, which
    confirming the branches brings in (its commit and push through the review, say). A rebuilt workspace replays
    completed steps only, so its commits would be gone."""
    if head != stopped["end"] and not git_ops.is_ancestor(ws, stopped["end"], head):
        return False
    paths = {r["key"]: ws / r["path"] for r in nested}
    for key, now in nested_heads.items():
        was = stopped["repos"].get(key)
        end = was and was.get("end", was.get("start"))
        if end and now != end and not (key in paths and git_ops.is_ancestor(paths[key], end, now)):
            return False
    return True


def _keep_stopped_work(ws: Path, run_id: str, stage: StageDef, attempt: int, code_dir: str, nested: list[dict],
                       start_sha: str, nested_starts: dict[str, str], before_docs: dict[str, str],
                       locked: set[str], docs: str, message: str) -> tuple[str | None, str | None, dict]:
    """When a step fails: keep what it did, so a retry continues from there instead of starting over. Its documents
    are stored for the attempt, and its commits stay on the run's branch in its own repository (uncommitted changes
    committed too); everything else goes back to where the step started, as before. Returns the attempt's end_sha
    (None when it kept nothing: the retry starts over), the diff of the workspace root, and its repos record."""
    partial = [o for o in _documents(ws, [], docs, before_docs) if o.path not in locked]
    contents = {o.path: (ws / o.path).read_text(encoding="utf-8") for o in partial}
    workspace.clear_documents(ws)
    with session_scope() as s:
        branch = s.get(Run, run_id).branch
        for o in partial:
            s.add(Artifact(run_id=run_id, stage=stage.key, attempt=attempt, name=o.name, path=o.path, kind=o.kind,
                           content=contents[o.path]))
    own = (ws / code_dir).resolve() if stage.code else None  # a documents-only step never keeps code changes

    def keep(path: Path, start: str) -> str:
        if not git_ops.has_commits(path):  # emptied by the step (`git init`): rebuilt from the database when next needed
            git_ops.remove_tree(path)
            return start
        if own == path.resolve() and _repo_left(ws, path, branch, start) is None:
            return git_ops.commit_all(path, message)
        _back_to(path, branch, start)  # not its repository, or left where a step may not leave it: undone
        return start

    end = keep(ws, start_sha)
    repos = {key: {"start": start} for key, start in nested_starts.items()}
    for r in nested:
        if r["key"] in nested_starts:
            path, start = ws / r["path"], nested_starts[r["key"]]
            nested_end = keep(path, start)
            if nested_end != start:
                repos[r["key"]].update(end=nested_end, diff=git_ops.diff(path, start, nested_end, binary=True))
    if not partial and end == start_sha and not any("end" in v for v in repos.values()):
        return None, None, repos
    return end, git_ops.diff(ws, start_sha, end, binary=True) if end != start_sha else None, repos


def discard_stopped_work(run_id: str) -> bool:
    """Undo what a stopped attempt kept, so the step starts over (a retry from scratch, or any re-run of the
    workflow): its repositories go back to where it started, and no attempt is continued from any more."""
    with session_scope() as s:
        run = s.get(Run, run_id)
        kept = [ex for ex in run.stages if ex.status == "failed" and ex.end_sha]
        if not kept:
            return False
        latest = max(kept, key=lambda ex: (ex.started_at, ex.id))
        ws, branch = Path(run.workspace), run.branch
        paths = {r["key"]: ws / r["path"] for r in run.repositories or []}
        if ws.exists() and git_ops.head(ws) == latest.end_sha:  # still where it stopped (not rebuilt since)
            _back_to(ws, branch, latest.start_sha)
            for key, rec in (latest.repos or {}).items():
                if key in paths and paths[key].exists() and rec.get("start"):
                    _back_to(paths[key], branch, rec["start"])
        for ex in kept:
            ex.end_sha = None
    return True


def _documents(ws: Path, outputs: list[ArtifactOut], docs: str, before: dict[str, str]) -> list[ArtifactOut]:
    """The stage's documents: what the agent returned plus anything else it wrote or changed in the run's documents
    folder (contract specs, notes), so the database has every document."""
    found = {out.path: out for out in outputs if (ws / out.path).is_file()}
    after = workspace.snapshot_documents(ws)
    for path, digest in after.items():
        if path in found or not path.startswith(docs + "/") or before.get(path) == digest:
            continue
        f = ws / path
        if f.stat().st_size > MAX_DOCUMENT_BYTES:
            continue
        try:
            f.read_text(encoding="utf-8")
        except UnicodeDecodeError:  # not a text document
            continue
        found[path] = ArtifactOut(name=f.name, path=path, kind=kind(path))
    return list(found.values())


def _skip(ctx: AgentContext, stage: StageDef, reason: str, workflow: Workflow) -> list[ArtifactOut]:
    """Skip a Modulith design step the scope decision makes unnecessary: no agent runs, a short note is the document."""
    ctx.log(f"Skipped {stage.title}: {reason}")
    note = ctx.output_dir / f"{stage.key}.md"
    decided_by = next((workflow.by_key[k].title for k in modulith_scope.DECIDED_BY if k in workflow.by_key),
                      "the dependency step")
    note.write_text(modulith_scope.skip_note(stage.key, stage.title, reason, decided_by), encoding="utf-8")
    return [ArtifactOut(name=note.name, path=ctx.rel(note), kind="markdown")]


def _skipped_before_start(run_id: str, stage_key: str, domain: str, operation: str) -> str | None:
    """Why the step will be skipped (modulith_scope.skip_reason), known before it starts: from the run's documents in
    the database (the documents folder is only on disk while a step runs)."""
    if stage_key not in modulith_scope.SKIPPABLE:
        return None
    import tempfile

    folder = docs_dir(domain, operation)
    names = {contracts_store.DOMAIN_DEPENDENCIES_FILE, contracts_store.ORCHESTRATOR_EXTRACTION_FILE,
             contracts_store.ORCHESTRATOR_SERVICE_FILE, contracts_store.DOMAIN_DESIGN_FILE}
    with tempfile.TemporaryDirectory() as tmp:
        for path, content in workspace.effective_documents(run_id).items():
            if path.startswith(folder + "/") and Path(path).name in names:
                f = Path(tmp) / path
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text(content, encoding="utf-8")
        return modulith_scope.skip_reason(stage_key, Path(tmp) / folder)


def _code_dir(stage: StageDef | dict, nested: list[dict], domain: str, project: str | None = None,
              monolith: str | None = None) -> str | None:
    """Where the step changes code, relative to the workspace: the root (the monolith; also a step that writes
    documents only), or the run's checkout of the repository the domain sets for the step's agent (see
    app/delivery.py). None when the run has not checked it out, or the domain hasn't set it: it must not change the
    monolith instead."""
    from app import delivery, projects
    d = stage if isinstance(stage, dict) else stage.to_dict()
    if not d.get("code"):
        return "."
    return delivery.step_checkout(d, nested, domain, project or projects.current(), monolith)


def _missing_repository(run_id: str, stage: dict, domain: str, monolith: str | None) -> str:
    """What to say when the step's repository isn't checked out: the domain hasn't set it, or it changed since."""
    from app import delivery
    project = _project_of(run_id)
    url, _base = delivery.stage_repository(stage, domain, delivery.domain_inputs(project, domain), monolith)
    return url or delivery.missing_repositories([stage], domain, project, when_needed=True) or "its repository"


def _repository_notes(nested: list[dict]) -> list[dict]:
    return [{"key": r["key"], "url": r["url"], "path": r["path"], "base_branch": r.get("base_branch")} for r in nested]


def _undo_code_changes(ws: Path, start_sha: str, nested: list[dict], nested_starts: dict[str, str],
                       include_root: bool = True) -> list[str]:
    """Put the workspace's code (the root, unless not `include_root`, and the given repositories of the run) back as
    it was when a step started, keeping its documents (which git ignores); returns the paths that had changed."""
    undone = []
    for prefix, path, sha in [("", ws, start_sha)] * include_root + [
            (r["path"] + "/", ws / r["path"], nested_starts[r["key"]]) for r in nested if r["key"] in nested_starts]:
        changed = git_ops.git(path, "diff", "--name-only", sha).splitlines()
        changed += git_ops.git(path, "ls-files", "--others", "--exclude-standard").splitlines()
        if changed or git_ops.head(path) != sha:
            git_ops.reset_hard(path, sha)
            git_ops.git(path, "clean", "-fdq")  # untracked files; ignored ones (the documents) stay
            undone += [prefix + f for f in dict.fromkeys(changed)]
    return undone


def _for_this_run(workflow: Workflow, stage: StageDef, config: dict | None) -> dict | None:
    """The agent's config for this run. Analysis in a run whose workflow has no Domain dependencies step (it started
    before there was one) also finds the dependencies, as it did then: their documents are required of it."""
    from app.agents.defaults import ANALYSIS_DEPENDENCY_OUTPUTS, ANALYSIS_WITH_DEPENDENCIES

    if config is None or stage.key != "analysis" or "dependency_analysis" in workflow.by_key:
        return config
    outputs = list(config.get("outputs") or [])
    return {**config, "outputs": [*outputs, *(o for o in ANALYSIS_DEPENDENCY_OUTPUTS if o not in outputs)],
            "instructions": (config.get("instructions") or "") + ANALYSIS_WITH_DEPENDENCIES}


def _log_coverage(run_id: str, stage: StageDef, folder: str, workflow: Workflow) -> None:
    """After a step that reports which ids of the functional specification it covers: a line in the run log."""
    from app import functional_spec

    if stage.key not in functional_spec.COVERAGE_STEPS:
        return
    try:
        documents = workspace.effective_documents(run_id)
        name = functional_spec.COVERAGE_STEPS[stage.key][0]
        report = functional_spec.report(documents, folder, [s.to_dict() for s in workflow.stages])
        line = functional_spec.step_line(documents.get(f"{folder}/{name}"), report, stage.key)
    except Exception as e:  # noqa: BLE001 - a report only: never fails the step
        line = f"Functional coverage could not be read: {e}"
    if line:
        emit(run_id, "log", line, stage.key)


def make_agent_node(workflow: Workflow, stage: StageDef):
    def node(state: MigrationState) -> dict:
        run_id = state["run_id"]
        projects.set_current(_project_of(run_id))  # nodes may run on another thread than the runner's
        ws = _workspace_of(run_id)
        feedback = state.get("feedback", {}).get(stage.key)
        refresh = stage.key in (state.get("refresh") or [])
        settings = get_settings()
        amend = state.get("amend") or {}
        if stage.key in (amend.get("skip") or []):  # a step after an amended one, before its gate: kept as it is
            emit(run_id, "log", f"{stage.title} kept as it is: the reviewer asked for a change in "
                                f"{workflow.by_key[amend['stage']].title if amend.get('stage') in workflow.by_key else 'an earlier step'} only",
                 stage.key)
            return {"amend": {**amend, "skip": [k for k in amend["skip"] if k != stage.key]},
                    "refresh": [k for k in state.get("refresh") or [] if k != stage.key]}
        if stage.key in (amend.get("check") or []):  # following an amendment: only if what it reads changed
            sources = [k for k in FOLLOWS_DOCUMENTS.get(stage.key, ()) if k in workflow.by_key]
            source = amend.get("stage") if amend.get("stage") in sources else next(iter(sources), None)
            if source and not workspace.amendment_changed_inputs(run_id, source, stage.key):
                emit(run_id, "log", f"{stage.title} kept as it is: the change to {workflow.by_key[source].title} "
                                    "didn't touch what it builds on", stage.key)
                return {"amend": {**amend, "check": [k for k in amend["check"] if k != stage.key]},
                        "refresh": [k for k in state.get("refresh") or [] if k != stage.key],
                        "feedback": {k: v for k, v in state.get("feedback", {}).items() if k != stage.key}}
        amending = amend.get("stage") == stage.key  # this step makes a reviewer's specific change, in place

        # Before the first code change in a repository, a person confirms its base branch and the feature branch.
        # (Everything before interrupt() runs again on resume, so nothing above has side effects.)
        from app import delivery
        # A step its scope decision skips (an orchestrator step of a domain-only feature) changes no code: no branches
        # to confirm, no repository to check out for it.
        skipping = _skipped_before_start(run_id, stage.key, state["domain"], state["operation"])
        proposal = None if skipping else delivery.confirmation_needed(run_id, stage.key)
        if proposal:
            answer = interrupt(proposal)  # the runner shows the run as awaiting_branches
            delivery.apply_confirmation(run_id, proposal["repository"]["key"], answer,
                                        lambda msg: emit(run_id, "log", msg, stage.key))
        if stage.code and not skipping:
            # The monolith files the run's steps will change, held from the first such step; raises Waiting while
            # another run holds them or the code graph is behind main (app/reservations.py): the runner retries.
            from app import reservations
            reservations.hold(run_id, stage.key)

        workspace.ensure(run_id)  # rebuilt if it was lost since the run was picked up: git needs it from here on
        workspace.exclude_nested(ws)  # documents live in the database, never in the workspace's git
        workspace.untrack_documents(ws)
        stopped = _stopped_attempt(run_id, stage.key)  # a retry after it failed: continue from what it kept
        with session_scope() as s:
            attempt = 1 + s.scalar(
                select(func.count()).where(StageExecution.run_id == run_id, StageExecution.stage == stage.key)
            )
            run_row = s.get(Run, run_id)
            nested = [dict(r) for r in run_row.repositories or [] if r.get("base_sha")]
            # The step as the run has it now (its code setting follows the workflow), and the monolith it works on
            stage_now = next((d for d in run_row.stage_defs if d["key"] == stage.key), stage.to_dict())
            from app import delivery as _delivery
            monolith = _delivery.run_repository(run_row) or (run_row.legacy or {}).get("url")
            legacy_info, started_by = run_row.legacy, run_row.started_by
            from_scratch = bool((run_row.inputs or {}).get(discovery_store.FROM_SCRATCH))
            start_sha = git_ops.head(ws)
            nested_starts = workspace.nested_heads(ws, nested)  # the run's other repositories, for rollbacks
            code_kept = stopped is not None and _code_kept(stopped, ws, start_sha, nested, nested_starts)
            if code_kept:  # on top of its commits: the step's changes still count from where it first started
                start_sha = stopped["start"]
                nested_starts = {k: (stopped["repos"].get(k) or {}).get("start", v) for k, v in nested_starts.items()}
            execution = StageExecution(run_id=run_id, stage=stage.key, attempt=attempt, status="running",
                                       start_sha=start_sha, feedback=feedback, rerun=refresh or None,
                                       repos={k: {"start": v} for k, v in nested_starts.items()} or None)
            s.add(execution)
            s.flush()
            exec_id = execution.id
        _set_run(run_id, status="running", current_stage=stage.key)
        how = ("re-run, updating its documents" if refresh else "started")
        if stopped:
            how = f"continuing where attempt {stopped['attempt']} stopped" + ("" if code_kept or not stage.code else
                                                                              " (its documents; its code was not kept)")
        emit(run_id, "status", f"{stage.title} {how} (attempt {attempt})", stage.key)
        if not stage.code and stage.key in delivery.CODE_AGENTS:
            emit(run_id, "error", f"{stage.title} changes code, but this workflow's step isn't marked \"Changes code\": "
                                  "the code it changes is undone when it finishes. Tick \"Changes code\" on the step "
                                  "(Workflows page), then re-run it", stage.key)

        try:
            config = agent_store.get(stage.key)
        except KeyError:
            config = None
        config = _for_this_run(workflow, stage, config)
        domain = state["domain"]
        code_dir = _code_dir(stage_now, nested, domain, _project_of(run_id), monolith)
        missing = None if code_dir is not None else _missing_repository(run_id, stage_now, domain, monolith)
        code_dir = code_dir or "."
        discovery = domain == discovery_store.MONOLITH or state["operation"] == discovery_store.FEATURES_OP
        designs = {contracts_store.LINKED_CONTRACTS_FILE, contracts_store.DECISIONS_FILE} & set((config or {}).get("outputs") or [])
        if designs and attempt > 1 and not discovery:
            # The design is redone: the contracts its earlier approval put in the catalogue would steer it back to
            # them (a domain since removed from the dependencies, say). Recorded again when it is approved.
            withdrawn = contracts_store.withdraw_run_contracts(run_id)
            if withdrawn:
                emit(run_id, "log", f"Withdrew this feature's earlier contracts from the catalogue while its design is "
                                    f"redone (recorded again when it is approved): {', '.join(withdrawn)}", stage.key)
        workspace.materialize_documents(run_id, ws)  # the documents in effect, from the database, for this step
        # Re-running in place: which of the documents it builds on changed since its last attempt, and the domains
        changes = (workspace.rerun_changes(run_id, stage.key, workflow.inputs_of(stage.key)) if refresh
                   else (None, None))
        if not discovery and contracts_store.export_specs(ws):
            emit(run_id, "log", f"Copied the contracts catalogue's specs to {contracts_store.CATALOGUE_DIR}/",
                 stage.key)
        before_docs = workspace.snapshot_documents(ws)
        locked = _locked_documents(workflow, run_id, stage)
        resume = None
        if stopped:  # put back what it kept (after the snapshot, so they count as this attempt's documents)
            restored = []
            for path, content in stopped["documents"].items():
                if path not in locked:
                    f = ws / path
                    f.parent.mkdir(parents=True, exist_ok=True)
                    f.write_text(content, encoding="utf-8")
                    restored.append(path)
            own = (ws / code_dir).resolve()
            own_start = start_sha if own == ws.resolve() else next(
                (nested_starts[r["key"]] for r in nested if (ws / r["path"]).resolve() == own and r["key"] in nested_starts),
                None)
            commits, files = [], []
            if code_kept and stage.code and own_start:
                commits = git_ops.git(own, "log", "--format=%h %s", "-n", "30", f"{own_start}..HEAD").splitlines()
                files = git_ops.changed_files(own, own_start, "HEAD")
            resume = {"attempt": stopped["attempt"], "error": stopped["error"], "documents": sorted(restored),
                      "commits": commits, "files": files, "code_kept": code_kept, "base_sha": own_start}
        ctx = AgentContext(
            run_id=run_id, domain=state["domain"], operation=state["operation"], stage=stage.key,
            attempt=attempt, workspace=ws, feedback=feedback, settings=settings,
            log=lambda msg: emit(run_id, "log", msg, stage.key),
            config=config or {}, stage_def=stage, inputs=_inputs(run_id, stage.key),
            previous_artifacts=_previous_artifacts(workflow, run_id, stage),
            # Re-running in place: which of the documents it builds on changed since its last attempt
            changed_inputs=changes[0], dependency_changes=changes[1],
            answered=questions.answered_for(run_id, stage.key),
            catalogue=(discovery_store.domains_brief(domain, from_scratch) if discovery else
                       contracts_store.catalogue_brief(domain, settings)),
            ownership=_ownership(),
            domain_modules=(domain_modules.brief(_project_of(run_id), state["domain"], run_id,
                                                 None if stage.key in domain_modules.DESIGN_STEPS else ws, stage.key)
                            if stage.key in (*domain_modules.STEPS, *domain_modules.DESIGN_STEPS) and not discovery
                            else ""),
            service_dir=code_dir if code_dir != "." else settings["service_dir_pattern"].format(domain=domain),
            code_dir=code_dir, repositories=_repository_notes(nested),
            legacy=legacy_info, legacy_dir=legacy.path_for(_project_of(run_id), legacy_info, started_by),
            ask=lambda question, options=None: questions.ask(run_id, stage.key, attempt, question, options),
            refresh=refresh, previous_outputs=_previous_outputs(run_id, stage.key) if refresh else [],
            locked_documents=locked, resume=resume, amend=amending,
            # Continuing on its commits: the checks compare with where the step first started, not with them.
            base_sha=resume["base_sha"] if resume and resume["code_kept"] and stage.code else None,
        )
        _record_inputs(run_id, exec_id, workflow, stage, ctx)
        try:
            if config is None:
                raise RuntimeError(f"Agent {stage.key!r} no longer exists in the agent library")
            skipped = modulith_scope.skip_reason(stage.key, ctx.output_dir)
            if skipped:
                outputs = _skip(ctx, stage, skipped, workflow)
            elif missing and missing.startswith("Set "):  # the domain has no repository of that kind yet
                raise RuntimeError(f"{stage.title} changes code in the domain's own repository. {missing}, then retry "
                                   "the run")
            elif missing:
                raise RuntimeError(f"{stage.title} changes code in {missing}, but this run has not checked it out, so "
                                   "it would change the wrong repository. Retry the run: it picks up the workflow's "
                                   "current settings and asks for that repository's branches")
            else:
                outputs = get_agent(stage.key, config, settings["ai_provider"]).run(ctx)
            if stage.code and not skipped:  # the step's repository: still on the branch, its history kept
                with session_scope() as s:
                    branch = s.get(Run, run_id).branch
                own = (ws / code_dir).resolve()
                start = start_sha if own == ws.resolve() else next(
                    (nested_starts[r["key"]] for r in nested if (ws / r["path"]).resolve() == own), None)
                problem = start and _repo_left(ws, own, branch, start)
                if problem:
                    raise RuntimeError(f"{problem}. A step commits on top of the branch (or reverts its own commits) "
                                       "and never switches branches or rewrites history; its changes were undone")
        except Exception as e:
            # What it did is kept for a retry to continue from; anything else goes back to where it started, on the
            # run's branch (an agent may have switched to another one).
            subject = discovery_store.subject(state["domain"], state["operation"])
            end, root_diff, repos = _keep_stopped_work(
                ws, run_id, stage, attempt, code_dir, nested, start_sha, nested_starts, before_docs, locked,
                docs_dir(domain, state["operation"]), f"[{stage.key}] {subject} attempt {attempt} (stopped)")
            with session_scope() as s:
                ex = s.get(StageExecution, exec_id)
                ex.status, ex.error, ex.finished_at = "failed", str(e), utcnow()
                ex.usage = ctx.usage.summary(docs_folder=docs_dir(domain, state["operation"]))
                ex.end_sha, ex.diff, ex.repos = end, root_diff, repos or None
                kept = s.scalar(select(func.count()).where(Artifact.run_id == run_id, Artifact.stage == stage.key,
                                                          Artifact.attempt == attempt))
            emit(run_id, "error", f"{stage.title} failed: {e}", stage.key)
            if end:
                emit(run_id, "log", f"Kept what {stage.title} did ({kept} document(s)"
                                    f"{', and its code commits' if root_diff or any('end' in v for v in repos.values()) else ''}"
                                    "): Retry continues from there; Retry from scratch starts over", stage.key)
            raise

        if not stage.code:  # a step that writes documents only never changes code, whatever its agent did
            undone = _undo_code_changes(ws, start_sha, nested, nested_starts)
            if undone:
                emit(run_id, "log", f"{stage.title} writes documents only, so its changes to code were undone: "
                                    f"{', '.join(undone[:20])}{f' and {len(undone) - 20} more' if len(undone) > 20 else ''}",
                     stage.key)
        else:  # a step changes code in its own repository only: changes to the run's others are undone
            own = (ws / code_dir).resolve()
            others = [r for r in nested if (ws / r["path"]).resolve() != own]
            undone = _undo_code_changes(ws, start_sha, others, nested_starts) if own != ws.resolve() else \
                _undo_code_changes(ws, start_sha, others, nested_starts, include_root=False)
            if undone:
                emit(run_id, "log", f"{stage.title} changes code in {code_dir if code_dir != '.' else 'the monolith'} "
                                    f"only, so its changes elsewhere were undone: {', '.join(undone[:20])}"
                                    f"{f' and {len(undone) - 20} more' if len(undone) > 20 else ''}", stage.key)

        message = f"[{stage.key}] {discovery_store.subject(state['domain'], state['operation'])} attempt {attempt}"
        end_sha = git_ops.commit_all(ws, message)
        nested_changes = {}
        for r in nested:  # code changed in the run's other repositories: committed there, diff kept in the database
            if r["key"] not in nested_starts:
                continue
            path, start = ws / r["path"], nested_starts[r["key"]]
            end = git_ops.commit_all(path, message)
            nested_changes[r["key"]] = {"start": start, **({"end": end, "diff": git_ops.diff(path, start, end, binary=True)}
                                                          if end != start else {})}
        outputs = _documents(ws, outputs, docs_dir(domain, state["operation"]), before_docs)
        # The step's documents from its last completed attempt that are still there stay its documents, changed or
        # not: a re-run that updates them in place (or a retry continuing them) is stored with all of them, so they
        # show and can be edited with its latest attempt, and later steps keep getting them. One it deleted is gone;
        # after a rejection the step started from scratch, so none of them were put back.
        stored = {out.path for out in outputs}
        outputs += [ArtifactOut(name=Path(p).name, path=p, kind=kind(p)) for p in _previous_outputs(run_id, stage.key)
                    if p not in stored and (ws / p).is_file()]
        kept_back = sorted(out.path for out in outputs if out.path in ctx.locked_documents)
        if kept_back:  # changed some other way than the file tools: the approved version stays
            outputs = [out for out in outputs if out.path not in ctx.locked_documents]
            emit(run_id, "log", f"{stage.title} may not change documents a gate approved, so its changes to "
                                f"{', '.join(kept_back)} were not kept", stage.key)
        contents = {out.path: (ws / out.path).read_text(encoding="utf-8") for out in outputs}
        workspace.clear_documents(ws)  # stored in the database below; not kept on disk
        with session_scope() as s:
            for out in outputs:
                s.add(Artifact(run_id=run_id, stage=stage.key, attempt=attempt, name=out.name, path=out.path,
                               kind=out.kind, content=contents[out.path]))
            ex = s.get(StageExecution, exec_id)
            ex.status, ex.end_sha, ex.finished_at = "completed", end_sha, utcnow()
            ex.usage = ctx.usage.summary(contents, docs_dir(domain, state["operation"]))
            ex.diff = git_ops.diff(ws, start_sha, end_sha, binary=True)
            ex.repos = nested_changes or None
        emit(run_id, "status", f"{stage.title} completed: {len(outputs)} artifact(s)", stage.key)
        _log_coverage(run_id, stage, docs_dir(domain, state["operation"]), workflow)

        remaining_feedback = {k: v for k, v in state.get("feedback", {}).items() if k != stage.key}
        return {
            "feedback": remaining_feedback,
            "refresh": [k for k in state.get("refresh") or [] if k != stage.key],
            # Where the step started: an attempt in place (a re-run updating it, an amendment) keeps the start of the
            # attempt it builds on, so a later rejection or redo rolls back to before the step, not just this attempt.
            "stage_shas": {**state.get("stage_shas", {}), stage.key: {
                "start": (state.get("stage_shas", {}).get(stage.key) or {}).get("start", start_sha) if refresh else start_sha,
                "end": end_sha}},
            **({"amend": {**amend, "stage": None}} if amending else {}),
        }

    return node


def _publishes(workflow: Workflow, gate: StageDef) -> bool:
    return any(workflow.by_key[k].publish_docs for k in gate.reviews if k in workflow.by_key)


def publish_node_key(key: str) -> str:
    return f"{key}__publish"


def make_publish_node(key: str):
    """Runs started before publishing AS-IS documents to the monolith was removed have a node here (their workflow
    snapshot marks steps "publish_docs"): it passes straight on, so their saved progress stays valid. New runs have
    none."""

    def node(state: MigrationState) -> dict:
        return {}

    return node


SYSTEM_REVIEWER = "Migration Studio"  # who records a gate that passed by itself


def follow_note(changed: str, comments: str, key: str) -> str:
    """What a step that follows an amended earlier one is told: update only where the change reaches it (an acceptance
    suite: run again, unchanged)."""
    return (f"{changed} was changed at the reviewer's request: {comments}\n"
            + (ACCEPTANCE_FOLLOW if key in ACCEPTANCE_STEPS else
               "Update your work only where it follows from that change (what you copied or built on from it); "
               "everything else stays exactly as it is."))
# The acceptance suites prove the code they test: following a fix of that code, they run again unchanged, so the fix is
# proven against the same tests.
ACCEPTANCE_STEPS = ("independent_tests", "orchestrator_tests")
ACCEPTANCE_FOLLOW = ("Run your acceptance suite again against the changed code and update the report with the new "
                     "results. Don't change the tests to make them pass: change a test only where the API it calls "
                     "was changed on purpose by that change, and say which. A test that now fails is a finding.")


def _nothing_to_review(run_id: str, gate: StageDef, state: MigrationState) -> str | None:
    """Why the gate has nothing to review: every step it reviews was skipped by the scope decision (no orchestrator
    for a domain-only feature); None when a person must review."""
    reasons = [_skipped_before_start(run_id, k, state["domain"], state["operation"]) for k in gate.reviews]
    if not reasons or not all(reasons):
        return None
    return "; ".join(dict.fromkeys(reasons))


def _kept_since_approved(run_id: str, workflow: Workflow, gate: StageDef, state: MigrationState) -> str | None:
    """Why the gate passes with its earlier approval: a change to an earlier step kept every step it reviews as it was
    (amend "kept"), and a person approved it before. None when it must ask again."""
    kept = set((state.get("amend") or {}).get("kept") or [])
    reviews = [k for k in gate.reviews if k in workflow.by_key]
    if not kept or not reviews or not set(reviews) <= kept:
        return None
    with session_scope() as s:
        earlier = s.scalar(select(Approval).where(Approval.run_id == run_id, Approval.gate == gate.key,
                                                  Approval.decision == "approve")
                           .order_by(Approval.id.desc()).limit(1))
    if earlier is None:
        return None
    titles = ", ".join(workflow.by_key[k].title for k in reviews)
    return (f"kept: {titles} kept as they were (not updated after the change), approved earlier by "
            f"{earlier.reviewer}")


def make_gate_node(workflow: Workflow, gate: StageDef):
    after = workflow.next_stage(gate.key) or END
    approved_to = publish_node_key(gate.key) if _publishes(workflow, gate) else after

    def node(state: MigrationState) -> dict:
        run_id = state["run_id"]
        nothing = _nothing_to_review(run_id, gate, state) or _kept_since_approved(run_id, workflow, gate, state)
        if nothing:  # every step it reviews was skipped (a domain-only feature at the orchestrator's gate)
            with session_scope() as s:
                attempt = 1 + s.scalar(select(func.count()).where(
                    StageExecution.run_id == run_id, StageExecution.stage == gate.key))
                s.add(StageExecution(run_id=run_id, stage=gate.key, attempt=attempt, status="approved",
                                     feedback=nothing, finished_at=utcnow()))
                s.add(Approval(run_id=run_id, gate=gate.key, decision="approve", comments=nothing,
                               reviewer=SYSTEM_REVIEWER))
            emit(run_id, "approval", f"{gate.title}: passed by itself ({nothing})", gate.key)
            return {"route": approved_to}
        # Everything before interrupt() re-executes on resume, so keep it idempotent.
        with session_scope() as s:
            pending = s.scalar(select(StageExecution).where(
                StageExecution.run_id == run_id, StageExecution.stage == gate.key,
                StageExecution.status == "awaiting_approval"))
            if pending is None:
                attempt = 1 + s.scalar(select(func.count()).where(
                    StageExecution.run_id == run_id, StageExecution.stage == gate.key))
                s.add(StageExecution(run_id=run_id, stage=gate.key, attempt=attempt, status="awaiting_approval"))
                emit(run_id, "status", f"Waiting for human approval: {gate.title}", gate.key)

        decision = interrupt({"gate": gate.key, "reviews": list(gate.reviews)})

        approved = decision.get("decision") == "approve"
        with session_scope() as s:
            ex = s.scalar(select(StageExecution).where(
                StageExecution.run_id == run_id, StageExecution.stage == gate.key,
                StageExecution.status == "awaiting_approval"))
            ex.status = "approved" if approved else "rejected"
            ex.feedback = decision.get("comments")
            ex.finished_at = utcnow()

        if approved:
            emit(run_id, "approval", f"{gate.title}: approved", gate.key)
            return {"route": approved_to}

        target = decision.get("target_stage") or gate.reviews[0]
        comments = decision.get("comments") or "Rejected by reviewer."
        feedback = {**state.get("feedback", {}), target: comments}
        if decision.get("scope", "amend") == "amend":
            # Only the requested change: nothing is rolled back. The target step updates its documents (and code) in
            # place, changing just what the comments ask; the steps between it and the gate keep what they did, except
            # those that change code on top of a step that changes code (below).
            keys = workflow.keys
            between = [k for k in keys[keys.index(target) + 1:keys.index(gate.key)] if workflow.by_key[k].kind == "agent"]
            # A step that changes code is built on by the later steps that change code (the lifted service copies the
            # module, the tests run against it): they follow the change, updating their work in place. Steps that
            # write documents only stay as they are.
            # A documents step built from the target's documents (FOLLOWS_DOCUMENTS: Domain dependencies on Analysis)
            # follows too, when the change touched what it reads (checked when it comes up).
            follow = [k for k in between if (workflow.by_key[target].code and workflow.by_key[k].code)
                      or target in FOLLOWS_DOCUMENTS.get(k, ())]
            skip = [k for k in between if k not in follow]
            for k in follow:  # what they follow, and nothing more
                feedback[k] = follow_note(workflow.by_key[target].title, comments, k)
            check = [k for k in follow if not workflow.by_key[k].code]
            emit(run_id, "approval", f"{gate.title}: rejected, {workflow.by_key[target].title} makes the requested "
                                     "change only"
                 + (f", and {', '.join(workflow.by_key[k].title for k in follow)} update their work to follow it"
                    if follow else "") + "; everything else stays as it is", gate.key)
            return {"route": target, "feedback": feedback,
                    "refresh": [*(state.get("refresh") or []), target, *follow],
                    "amend": {"stage": target, "skip": skip, "check": check}}
        workspace.roll_back(run_id, _workspace_of(run_id), state["stage_shas"][target]["start"], target)
        emit(run_id, "approval", f"{gate.title}: rejected, re-running from {workflow.by_key[target].title}", gate.key)
        return {"route": target, "feedback": feedback, "amend": None}

    return node, list(dict.fromkeys([*gate.reviews, after, approved_to]))


def make_commit_node(stage: StageDef):
    """After a step that changes code: when it left changes not yet committed, the run waits for a person to review
    and commit them (or go on without committing; they're offered again later)."""

    def node(state: MigrationState) -> dict:
        from app import delivery
        projects.set_current(_project_of(state["run_id"]))
        proposal = delivery.commit_needed(state["run_id"], stage.key)
        if proposal:
            interrupt(proposal)  # the runner shows the run as awaiting_commit; committing or going on resumes it
        return {}

    return node


def commit_node_key(stage_key: str) -> str:
    return f"{stage_key}__commit"


def node_before(workflow: Workflow, key: str) -> str:
    """The graph node whose edge leads to step `key`: to continue as if it had just finished, so `key` runs next (a
    restart, a retry with notes). After an agent step that is its last node: its publish node, else its commit node,
    else the step itself; a gate routes by the state's "route"."""
    keys = workflow.keys
    at = keys.index(key)
    if not at:
        return START
    prev = workflow.by_key[keys[at - 1]]
    if prev.kind != "agent":
        return prev.key
    reviewed = {k for st in workflow.stages if st.kind == "gate" for k in st.reviews}
    if prev.publish_docs and prev.key not in reviewed:
        return publish_node_key(prev.key)
    return commit_node_key(prev.key) if prev.code else prev.key


def code_nodes(workflow: Workflow) -> list[str]:
    """The nodes that change code: the steps with `code` and their commit reviews. With queued runs they execute on
    agent workers (app/runqueue.py)."""
    return [n for st in workflow.stages if st.kind == "agent" and st.code
            for n in (st.key, commit_node_key(st.key))]


def build_graph(workflow: Workflow, checkpointer, hand_off: bool = False):
    """`hand_off`: the graph stops before each node that changes code (for the API, which queues them for a worker)."""
    g = StateGraph(MigrationState)
    reviewed = {k for st in workflow.stages if st.kind == "gate" for k in st.reviews}
    for stage in workflow.stages:
        if stage.kind == "agent":
            g.add_node(stage.key, make_agent_node(workflow, stage))
            if stage.code:
                g.add_node(commit_node_key(stage.key), make_commit_node(stage))
            if stage.publish_docs and stage.key not in reviewed:  # no gate approves it: publish right after it
                g.add_node(publish_node_key(stage.key), make_publish_node(stage.key))
        else:
            node, targets = make_gate_node(workflow, stage)
            g.add_node(stage.key, node)
            g.add_conditional_edges(stage.key, lambda s: s["route"], targets)
            if _publishes(workflow, stage):
                g.add_node(publish_node_key(stage.key), make_publish_node(stage.key))
                g.add_edge(publish_node_key(stage.key), workflow.next_stage(stage.key) or END)

    g.add_edge(START, workflow.stages[0].key)
    for stage in workflow.stages:
        if stage.kind == "agent":
            chain = [stage.key]
            if stage.code:
                chain.append(commit_node_key(stage.key))
            if stage.publish_docs and stage.key not in reviewed:
                chain.append(publish_node_key(stage.key))
            chain.append(workflow.next_stage(stage.key) or END)
            for a, b in zip(chain, chain[1:]):
                g.add_edge(a, b)
    return g.compile(checkpointer=checkpointer, interrupt_before=code_nodes(workflow) if hand_off else None)
