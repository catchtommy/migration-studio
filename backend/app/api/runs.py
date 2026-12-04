import asyncio
import json
import logging
import threading
import time
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session, defer, load_only, selectinload
from sqlalchemy.orm.attributes import set_committed_value
from sse_starlette.sse import EventSourceResponse

from app.api.schemas import (
    AgentInputsIn, AnswerIn, ApprovalOut, ArtifactOut, ArtifactSummary, ArtifactUpdate, ChangeStep, ChecklistTick,
    Decision, EventOut,
    QuestionOut,
    RetryIn, RunCreate, RunDetail, RunOut, RunSummary, Rerun, Restart, StartOverIn, WorkflowUpdateIn,
)
from app.agents import common
from app.agents.base_agent import DOCS_ROOT
from app.config import queued_runs, settings
from app.db.models import Approval, Artifact, AuditEvent, Domain, Question, Run, StageExecution, utcnow
from app.db.session import emit, emitted, get_db, session_scope
from app import (agent_store, auth, code_graph, contracts_store, delivery, discovery_store, document_export,
                 domain_modules, gate_checklist, projects, pull_requests, repos, reservations, run_cleanup, run_workflow, settings_store, workflow_store, workspace)
from app.auth import CurrentUser, ProjectAccess, project_context, require, require_admin
from app.domain_store import normalize_inputs
from app.orchestrator import graph, questions
from app.orchestrator.runner import RunBusyError, get_runner
from app.tools import git_ops

router = APIRouter(prefix="/api")


def _run_or_404(db: Session, run_id: str) -> Run:
    run = db.get(Run, run_id)
    if run is None or run.project != projects.current():  # runs of other projects don't exist here
        raise HTTPException(404, "Run not found")
    return run


@router.get("/runs", response_model=list[RunSummary])
def list_runs(db: Session = Depends(get_db)):
    # Polled by the dashboard: only the columns RunSummary shows (each run has several long texts it doesn't)
    return db.scalars(select(Run).where(Run.project == projects.current()).order_by(Run.domain, Run.operation)
                      .options(load_only(Run.id, Run.domain, Run.operation, Run.scope, Run.workflow,
                                         Run.workflow_stages, Run.status, Run.current_stage, Run.created_at,
                                         Run.updated_at))).all()


SCOPE_LABELS = {"operation": "migration", "domain": "feature listing", "monolith": "bounded-context discovery"}


# Starting runs one at a time: the checks that a feature has no unfinished run and that its branch is free, and the
# insert, happen together, so two people starting the same feature at once can't both get a run.
_starting = threading.Lock()


def start_run(db: Session, domain: str, operation: str, scope: str, workflow_key: str | None,
              inputs: dict | None = None, base_branches: dict | None = None,
              feature_branch: str | None = None, listed: bool = False) -> Run:
    """Create a run of a workflow of the given scope and start it. `listed`: only if the feature is still in the domain
    now that no move can be in progress (app/feature_move.py)."""
    with _starting:
        if listed and discovery_store.feature(domain, operation) is None:
            raise HTTPException(409, f"{operation} isn't in this domain's feature list any more")
        run, name = _create_run(db, domain, operation, scope, workflow_key, inputs, base_branches, feature_branch)
    emit(run.id, "status", f"Run created for {discovery_store.subject(domain, operation)} ({name})")
    get_runner().start(run.id)
    return run


def _create_run(db: Session, domain: str, operation: str, scope: str, workflow_key: str | None,
                inputs: dict | None, base_branches: dict | None, feature_branch: str | None) -> tuple[Run, str]:
    try:
        workflow = workflow_store.get(workflow_key or "")
    except KeyError:
        raise HTTPException(422, f"Unknown workflow {workflow_key}" if workflow_key else
                                 "There is no workflow for this; add one on the Workflows page")
    if workflow["scope"] != scope:
        raise HTTPException(422, f"{workflow['name']} is not a {SCOPE_LABELS[scope]} workflow")
    active = db.scalar(select(Run).where(Run.project == projects.current(), Run.domain == domain,
                                         Run.operation == operation,
                                         Run.status != "completed"))
    if active:
        raise HTTPException(409, f"{discovery_store.subject(domain, operation)} already has an unfinished run")
    if scope == "operation":  # a migration: its repository, base branch and feature branch (see app/delivery.py)
        git = delivery.plan(projects.current(), workflow, domain, operation, base_branches, feature_branch)
        try:
            delivery.check_branches(projects.current(), git)
        except ValueError as e:
            raise HTTPException(422, str(e))
        branch = git["feature_branch"]
        root = next((r for r in git["repositories"] if r["root"]), None)
        repository, base_branch = (root["url"], root["base_branch"] or None) if root else ("", None)
        nested = [{"key": r["key"], "name": r["name"], "url": r["url"], "kind": r.get("kind"),
                   "base_branch": r["base_branch"] or None, "path": f"{delivery.NESTED_DIR}/{r['key']}",
                   "base_sha": None}
                  for r in git["repositories"] if not r["root"]]
        commit = git["commit"]
    else:
        repository = repos.project_repository(projects.current())
        base_branch, nested, commit = settings_store.get("monolith_branch") or None, [], False
        branch = "discovery/bounded-contexts" if scope == "monolith" else f"discovery/{domain}/features"
    run = Run(project=projects.current(), domain=domain, operation=operation, branch=branch, inputs=inputs, scope=scope,
              workflow=workflow["key"], workflow_stages=workflow["stages"], repository=repository or "",
              base_branch=base_branch, repositories=nested or None, started_by=auth.acting_user_id(),
              delivery={"commit": commit})
    db.add(run)
    db.flush()
    run.workspace = str(settings.workspaces_dir / run.id)
    db.commit()
    if scope == "operation" and git.get("earlier_branch"):
        emit(run.id, "status", f"Branch {git['earlier_branch']} already exists (from an earlier run of this feature): "
                               f"this run starts fresh on {branch}, cut from the base branch. To continue on the "
                               f"earlier work instead, rename the branch to {git['earlier_branch']} when confirming "
                               "the branches")
    return run, workflow["name"]


@router.post("/runs", response_model=RunOut, status_code=201, dependencies=[Depends(require("runs.start"))])
def create_run(body: RunCreate, db: Session = Depends(get_db)):
    """A migration of one feature. The domain's features must have been listed first."""
    domain = db.get(Domain, (projects.current(), body.domain))
    if domain is None:
        raise HTTPException(422, f"Unknown domain {body.domain}; add it on the Domains page first")
    feature = discovery_store.feature(body.domain, body.operation)
    if feature is None:
        if not discovery_store.features_of(body.domain):
            raise HTTPException(422, f"List {domain.name}'s features first: open the domain's Features tab")
        raise HTTPException(422, f"{body.operation} is not in {domain.name}'s feature list; add it on the domain's "
                                 "Features tab first")
    inputs = normalize_inputs(body.inputs.model_dump()) if body.inputs else {"paths": [], "notes": ""}
    if not inputs["paths"]:
        inputs["paths"] = feature["entry_points"]
    return start_run(db, body.domain, body.operation, "operation",
                     body.workflow or workflow_store.default_for(domain),
                     inputs if inputs["paths"] or inputs["notes"] else None,
                     {**body.base_branches, **({delivery.ROOT: body.base_branch} if body.base_branch else {})},
                     body.feature_branch, listed=True)


@router.post("/runs/{run_id}/start-over", response_model=RunOut, status_code=201)
def start_over(run_id: str, body: StartOverIn, db: Session = Depends(get_db),
               access: ProjectAccess = Depends(project_context),
               user: CurrentUser = Depends(require_admin("start a feature over with another workflow"))):
    """Start the run's feature over with another workflow: every run of the feature, in progress or not (one that is
    working is stopped first), is deleted with everything recorded for it (app/run_cleanup.py), and a new run starts
    with `workflow`."""
    run = _run_or_404(db, run_id)
    if (run.scope or "operation") != "operation":
        raise HTTPException(422, "Only a feature's migration can be started over with another workflow")
    if workflow_store.scope_of(body.workflow) != "operation":
        raise HTTPException(422, f"{body.workflow} is not a migration workflow")
    domain, operation, old_workflow = run.domain, run.operation, run.workflow
    runs = run_cleanup.feature_runs(run.project, domain, operation)
    db.close()
    try:
        deleted = run_cleanup.stop_and_delete(access.project, runs)
    except run_cleanup.StillWorking as e:
        raise HTTPException(409, str(e))
    new = create_run(RunCreate(domain=domain, operation=operation, workflow=body.workflow), db)
    emit(new.id, "status", f"{user.display_name} started {operation} over with the {body.workflow} workflow "
                           f"(it was on {old_workflow}); its {deleted} earlier run(s) and their data were deleted")
    return new


@router.post("/runs/{run_id}/discard", status_code=204)
def discard(run_id: str, db: Session = Depends(get_db), access: ProjectAccess = Depends(project_context),
            _user: CurrentUser = Depends(require("domains.manage"))) -> Response:
    """Leave an unfinished discovery run (bounded contexts, a feature listing) without recording its results: it is
    stopped if working and deleted with its documents, approvals and logs. The domains and features stay as they are,
    and a new run can be started (reading the monolith's latest). What a gate of it approved earlier stays recorded."""
    run = _run_or_404(db, run_id)
    if (run.scope or "operation") == "operation":
        raise HTTPException(422, "Only a discovery run can be discarded; a migration is reset from its feature")
    if run.status == "completed":
        raise HTTPException(409, "The run has finished: its results are recorded already")
    db.close()
    try:
        run_cleanup.stop_and_delete(access.project, [run_id])
    except run_cleanup.StillWorking as e:
        raise HTTPException(409, str(e))
    return Response(status_code=204)


@router.get("/runs-git-plan")
def git_plan(domain: str, feature: str, workflow: str | None = None, db: Session = Depends(get_db)):
    """Where a new migration would work (repository, base and feature branch), for the New migration form."""
    domain_row = db.get(Domain, (projects.current(), domain))
    try:
        wf = workflow_store.get(workflow or workflow_store.default_for(domain_row) or "")
    except KeyError:
        raise HTTPException(404, "Workflow not found")
    return delivery.plan(projects.current(), wf, domain, feature)


def _functional_coverage(run: Run, db: Session | None = None) -> dict | None:
    """The functional specification's coverage, from the run's documents in effect; None for a run whose workflow has
    no Analysis step writing one. `db`: the request's session (it has the run and its attempts loaded)."""
    from app import functional_spec
    from app.agents.base_agent import docs_dir

    if not any(d.get("key") == "analysis" for d in run.stage_defs or []):
        return None
    try:
        report = functional_spec.report(workspace.effective_documents(run.id, db=db),
                                        docs_dir(run.domain, run.operation), run.stage_defs)
    except Exception as e:  # noqa: BLE001 - a report only: never breaks the run page
        return {"available": False, "message": f"The functional coverage could not be read: {e}"}
    if not report["available"] and any(d.get("key") == "dependency_analysis" for d in run.stage_defs):
        try:
            outdated = "functional-spec.md" not in (agent_store.get("analysis", run.project).get("outputs") or [])
        except KeyError:
            outdated = False
        if outdated:
            report["message"] = ("No functional specification for this run: the Analysis agent doesn't write one (its "
                                 "instructions were edited before the release that added it, so they weren't "
                                 "upgraded). Reset it on the Agents page, or add functional-spec.md to it.")
    return report


@router.get("/runs/{run_id}", response_model=RunDetail)
def get_run(run_id: str, db: Session = Depends(get_db), access: ProjectAccess = Depends(project_context)):
    # The newest audit event this state includes (read first): the page refreshes only for events after it.
    last_event_id = db.scalar(select(func.max(AuditEvent.id)).where(AuditEvent.run_id == run_id)) or 0
    # The attempts in one query, without their diffs and prompts (megabytes on a long run; the page fetches them
    # separately, see stage_diff and stage_prompt), and without what each was given unless the user may see it
    inspect = access.can("runs.inspect")
    stages = selectinload(Run.stages).defer(StageExecution.diff).defer(StageExecution.prompt).defer(StageExecution.repos)
    if not inspect:
        stages = stages.defer(StageExecution.inputs)
    run = db.get(Run, run_id, options=[stages, selectinload(Run.approvals)])
    if run is None or run.project != projects.current():
        raise HTTPException(404, "Run not found")
    branches = _branches_to_confirm(run_id) if run.status == "awaiting_branches" else None
    if branches:
        db.refresh(run)  # the workflow's current code settings, picked up while it waits
    if not inspect:  # what each attempt was given: for users allowed to inspect agents (not loaded above)
        for ex in run.stages:
            set_committed_value(ex, "inputs", None)  # serialized as None instead of loading it now
    detail = RunDetail.model_validate(run)
    detail.last_event_id = last_event_id
    detail.rerun_blocked = workspace.rerun_blocked(run, list(run.stages))
    detail.changeable = changeable(run, list(run.stages))
    migration = (run.scope or "operation") == "operation"  # older runs have no scope stored
    if migration or run.legacy:  # a discovery run too: re-running its steps reads the latest (runner.resume)
        detail.monolith_behind = (repos.behind(run.project, run.legacy["url"], run.legacy["branch"], run.legacy["sha"])
                                  if run.legacy else
                                  repos.behind(run.project, delivery.run_repository(run), run.base_branch, run.base_sha))
    if migration and run.status in ("awaiting_approval", "changes_requested", "completed"):
        detail.functional_coverage = _functional_coverage(run, db)
    if run.status in ("awaiting_approval", "changes_requested"):
        detail.pending_gate = get_runner().pending_gate(run_id, run.stage_defs)
        if detail.pending_gate and detail.pending_gate.get("gate"):
            detail.pending_gate = {**detail.pending_gate,
                                   "checklist": gate_checklist.state(db, run, detail.pending_gate["gate"])}
    if run.status == "awaiting_branches":
        detail.pending_branches = branches or get_runner().pending_gate(run_id, run.stage_defs)
    if run.status == "awaiting_commit" and run.current_stage:
        detail.pending_commit = get_runner().pending_gate(run_id, run.stage_defs)
    update = None if get_runner().is_active(run_id) else run_workflow.plan(run)
    detail.workflow_update = update and {k: v for k, v in update.items() if k not in ("stages", "rerun_stages")}
    detail.stopping = common.stop_requested(run_id)
    if queued_runs() and run.status in WORKING:
        from app import runqueue
        detail.queue = runqueue.state(run_id)
    return detail


@router.post("/runs/{run_id}/update-workflow", response_model=RunOut)
def update_workflow(run_id: str, body: WorkflowUpdateIn | None = None, db: Session = Depends(get_db),
                    user: CurrentUser = Depends(require("runs.start"))):
    """Bring the run up to date with its workflow and agents. By default only the steps it has not reached yet change:
    the steps it has reached stay as they ran, and the run goes on with the workflow's current steps. With `rerun`, the
    run takes all of the workflow's current steps and runs again from the earliest step a change affects (in the
    workflow, or an agent edited since its step ran), updating those documents with the current agents."""
    run = _run_or_404(db, run_id)
    if get_runner().is_active(run_id):
        raise HTTPException(409, "The run is working; wait for it to stop or reach a gate, then update it")
    update = run_workflow.plan(run)
    if body is not None and body.keep_agents:
        if not update or not update.get("agents_changed"):
            raise HTTPException(422, "No agent changed since its step ran")
        run.agents_kept_at = utcnow()
        db.commit()
        emit(run_id, "status", f"{user.display_name} kept what {', '.join(update['agents_changed'])} produced; the "
                               "steps the run hasn't reached use the current agents", run.current_stage)
        db.refresh(run)
        return run
    if body is not None and body.rerun:
        if not update or not update.get("rerun"):
            raise HTTPException(422, "Nothing the run has already run differs from its workflow and agents")
        target = update["rerun"]
        run.workflow_stages = update["rerun_stages"]
        db.commit()
        emit(run_id, "status", f"{user.display_name} updated the run to the workflow's current steps and agents, "
                               f"re-running from {target['title']}: {'; '.join(target['reasons'])}", run.current_stage)
        return _restart(db, run, target["from"], user, must_have_run=False)
    if update is None or not update.get("stages"):
        if update and update.get("blocked"):
            raise HTTPException(409, update["blocked"])
        raise HTTPException(422, "The run's upcoming steps already match its workflow"
                            + (" (re-run it to apply the changed agents)" if update and update.get("rerun") else ""))
    run.workflow_stages = update["stages"]
    db.commit()
    emit(run_id, "status", f"{user.display_name} updated the run to the workflow's current steps: "
                           f"{run_workflow.summary(update)}", run.current_stage)
    delivery.refresh_code_settings(run_id)  # repositories the new steps change, checked out when first needed
    db.refresh(run)
    return run


@router.post("/runs/{run_id}/decision", response_model=ApprovalOut)
def decide(run_id: str, body: Decision, db: Session = Depends(get_db),
           user: CurrentUser = Depends(require("runs.approve"))):
    run = _run_or_404(db, run_id)
    runner = get_runner()
    gate = runner.pending_gate(run_id) if run.status == "awaiting_approval" else None
    if gate is None:
        raise HTTPException(409, "Run is not waiting for approval")
    if body.decision == "approve":
        missing = gate_checklist.missing(db, run, gate["gate"])
        if missing:
            raise HTTPException(422, f"Tick every checklist item before approving; still open: {'; '.join(missing)}")
    if body.replace and (body.decision != "approve" or run.scope != "monolith"):
        raise HTTPException(422, "Replacing the domains' data is only for approving bounded contexts")
    if body.decision == "reject":
        if not body.comments:
            raise HTTPException(422, "Comments are required when rejecting")
        if body.target_stage and body.target_stage not in gate["reviews"]:
            raise HTTPException(422, f"target_stage must be one of {gate['reviews']}")
    else:
        # The functional allocation, as the reviewer left it (amended or not), is what the design builds on.
        try:
            contracts_store.check_functional_allocation(run_id, list(gate["reviews"]))
        except contracts_store.InvalidDocument as e:
            raise HTTPException(422, f"The functional allocation is invalid: {e}. Edit it or reject the step.")
        # An approved design becomes part of the company-wide contracts catalogue before the run moves on.
        try:
            linked = contracts_store.record_linked_domain_contracts(run_id, list(gate["reviews"]))
        except contracts_store.InvalidDocument as e:
            raise HTTPException(422, f"The linked-domain contracts can't be recorded: {e}. Edit the file or reject "
                                     "the design.")
        if linked:
            emit(run_id, "artifact", f"Recorded {linked} linked-domain contract(s) in the contracts catalogue as "
                                     "proposed", gate["gate"])
        try:
            recorded = contracts_store.record_approved_design(run_id, list(gate["reviews"]))
        except contracts_store.InvalidDocument as e:
            raise HTTPException(422, f"The integration decisions can't be recorded: {e}. Edit the file or reject "
                                     "the design.")
        if recorded:
            emit(run_id, "artifact", f"Recorded {recorded} cross-domain decision(s) in the contracts catalogue",
                 gate["gate"])
        if linked or recorded:
            code_graph.schedule()  # the graph names the calls between repositories by the contracts
        try:
            summary = discovery_store.record_approved(run_id, list(gate["reviews"]), replace=body.replace)
        except contracts_store.InvalidDocument as e:
            raise HTTPException(422, f"The discovery results can't be recorded: {e}. Edit the file or reject it.")
        if summary:
            emit(run_id, "artifact", summary, gate["gate"])
            code_graph.schedule()  # the graph learns the approved domains / features

    target = (body.target_stage or gate["reviews"][0]) if body.decision == "reject" else None
    gate_checklist.settle(db, run, gate["gate"])
    approval = Approval(run_id=run_id, gate=gate["gate"], decision=body.decision, comments=body.comments,
                        target_stage=target, reviewer=user.display_name)
    db.add(approval)
    if body.decision == "reject" and body.rerun == "later":
        # The graph stays paused at the gate; agents and inputs are read when a stage starts, so amendments made now
        # apply to the re-run.
        run.status = "changes_requested"
        run.pending_rerun = {"gate": gate["gate"], "target_stage": target, "comments": body.comments,
                             "scope": body.scope}
        db.commit()
        emit(run_id, "approval", f"Changes requested by {user.display_name}; {_stage_title(run, target)} re-runs once "
                                 "the amendments are made", gate["gate"])
        return approval
    db.commit()
    delivery.refresh_code_settings(run_id)  # steps still to run use the current code settings
    try:
        runner.resume(run_id, body.model_dump(), user.id)
    except RunBusyError as e:
        raise HTTPException(409, str(e))
    return approval


@router.post("/runs/{run_id}/checklist")
def tick_checklist(run_id: str, body: ChecklistTick, db: Session = Depends(get_db),
                   user: CurrentUser = Depends(require("runs.approve"))) -> list[dict]:
    """Tick (or untick) an item of the checklist of the gate the run waits at; approving needs every item ticked."""
    run = _run_or_404(db, run_id)
    gate = get_runner().pending_gate(run_id) if run.status == "awaiting_approval" else None
    if gate is None:
        raise HTTPException(409, "Run is not waiting for approval")
    try:
        out = gate_checklist.tick(db, run, gate["gate"], body.item, body.done, user.display_name)
    except gate_checklist.ChecklistError as e:
        raise HTTPException(422, str(e))
    db.commit()
    emit(run_id, "approval", f"{user.display_name} {'ticked' if body.done else 'unticked'} {body.item!r}", gate["gate"])
    return out


def _stage_title(run: Run, key: str) -> str:
    return next((s["title"] for s in run.stage_defs if s["key"] == key), key)


def _held(db: Session, run_id: str) -> Run:
    run = _run_or_404(db, run_id)
    if run.status != "changes_requested" or not run.pending_rerun:
        raise HTTPException(409, "The run is not waiting for amendments")
    return run


@router.post("/runs/{run_id}/rerun", response_model=RunOut, dependencies=[Depends(require("runs.approve"))])
def rerun(run_id: str, body: Rerun, db: Session = Depends(get_db)):
    """Re-run a rejection that was held for amendments, from its target stage, with its (possibly updated)
    comments."""
    run = _held(db, run_id)
    pending = dict(run.pending_rerun)
    gate = get_runner().pending_gate(run_id)
    if body.target_stage:
        if gate is None or body.target_stage not in gate["reviews"]:
            raise HTTPException(422, f"target_stage must be one of {gate['reviews'] if gate else []}")
        pending["target_stage"] = body.target_stage
    if body.comments is not None:
        if not body.comments.strip():
            raise HTTPException(422, "Comments are required when rejecting")
        pending["comments"] = body.comments
    if body.scope is not None:
        pending["scope"] = body.scope
    latest = db.scalar(select(Approval).where(Approval.run_id == run_id, Approval.gate == pending["gate"])
                       .order_by(Approval.id.desc()).limit(1))
    if latest is not None and latest.decision == "reject":
        latest.comments, latest.target_stage = pending["comments"], pending["target_stage"]
    run.status, run.pending_rerun = "running", None
    db.commit()
    emit(run_id, "approval", f"Amendments done: re-running from {_stage_title(run, pending['target_stage'])}",
         pending["gate"])
    delivery.refresh_code_settings(run_id)
    try:
        get_runner().resume(run_id, {"decision": "reject", "target_stage": pending["target_stage"],
                                     "comments": pending["comments"], "scope": pending.get("scope", "amend")})
    except RunBusyError as e:
        raise HTTPException(409, str(e))
    return run


@router.post("/runs/{run_id}/back-to-review", response_model=RunOut, dependencies=[Depends(require("runs.approve"))])
def back_to_review(run_id: str, db: Session = Depends(get_db)):
    """Withdraw a rejection held for amendments: the gate is open for a decision again."""
    run = _held(db, run_id)
    gate = run.pending_rerun["gate"]
    latest = db.scalar(select(Approval).where(Approval.run_id == run_id, Approval.gate == gate)
                       .order_by(Approval.id.desc()).limit(1))
    if latest is not None and latest.decision == "reject":
        db.delete(latest)  # it never took effect
    run.status, run.pending_rerun = "awaiting_approval", None
    db.commit()
    emit(run_id, "approval", "Rejection withdrawn; waiting for a decision again", gate)
    return run


@router.put("/runs/{run_id}/inputs", response_model=RunDetail, dependencies=[Depends(require("runs.edit"))])
def update_inputs(run_id: str, body: AgentInputsIn, db: Session = Depends(get_db),
                  access: ProjectAccess = Depends(project_context)):
    """Change the run's own paths and notes. Stages started afterwards (re-runs and retries) get the new ones."""
    run = _run_or_404(db, run_id)
    if run.status not in ("awaiting_approval", "changes_requested", "failed"):
        raise HTTPException(409, "Inputs can be changed while the run waits for approval or amendments, or failed")
    inputs = normalize_inputs(body.model_dump())
    if (run.inputs or {}).get(discovery_store.FROM_SCRATCH):  # how the run lists features is not an input to edit
        inputs[discovery_store.FROM_SCRATCH] = True
    run.inputs = inputs if inputs["paths"] or inputs["notes"] or inputs.get(discovery_store.FROM_SCRATCH) else None
    db.commit()
    emit(run_id, "status", "Run inputs updated")
    return get_run(run_id, db, access)


RESTARTABLE = ("completed", "failed", "awaiting_approval", "changes_requested", "awaiting_commit", "awaiting_branches")


WORKING = ("running", "awaiting_input")


def changeable(run: Run, executions: list[StageExecution]) -> dict[str, str]:
    """The run's steps a person can change after they ran (Change this step): completed agent steps that write
    documents only and that a gate reviews (Analysis, Domain dependencies, Modulith design in the lean workflow), by
    key with their title. Code steps are re-run with Re-run from here instead."""
    completed = {e.stage for e in executions if e.status == "completed"}
    reviewed = {k for d in run.stage_defs if d["kind"] == "gate" for k in d.get("reviews") or []}
    return {d["key"]: d.get("title") or d["key"] for d in run.stage_defs
            if d["kind"] == "agent" and not d.get("code") and d["key"] in completed and d["key"] in reviewed}


@router.post("/runs/{run_id}/change", response_model=RunOut)
def change_step(run_id: str, body: ChangeStep, db: Session = Depends(get_db),
                access: ProjectAccess = Depends(project_context)):
    """Change an approved documents step and fix forward: it makes only the requested change, and the already-run
    steps in `follow` update their work in place (the others are kept). While the run works, the change waits for the
    working step to stop at its next turn."""
    if not (access.can("runs.start") or access.can("runs.approve")):
        raise HTTPException(403, "Changing a step needs the permission to run or approve migrations")
    user = access.user
    run = _run_or_404(db, run_id)
    executions = list(db.scalars(select(StageExecution).where(StageExecution.run_id == run_id)
                                 .options(defer(StageExecution.diff), defer(StageExecution.prompt), defer(StageExecution.repos), defer(StageExecution.inputs))))
    allowed = changeable(run, executions)
    if body.stage not in allowed:
        raise HTTPException(422, f"{body.stage} can't be changed this way: only a completed step that writes documents "
                                 "and that a gate approves (use Re-run from here for a step that changes code)")
    notes = body.notes.strip()
    if not notes:
        raise HTTPException(422, "Say what to change")
    blocked = workspace.rerun_blocked(run, executions).get(body.stage)
    if blocked:
        raise HTTPException(409, f"{allowed[body.stage]} can't be changed yet: {blocked}")
    if run.pending_change:
        raise HTTPException(409, f"A change to {run.pending_change['stage']} is already waiting for the working step "
                                 "to stop")
    keys = [d["key"] for d in run.stage_defs]
    completed = {e.stage for e in executions if e.status == "completed"}
    later = [k for k in keys[keys.index(body.stage) + 1:] if k in completed
             and next(d for d in run.stage_defs if d["key"] == k)["kind"] == "agent"]
    wrong = [k for k in body.follow if k not in later]
    if wrong:
        raise HTTPException(422, f"Only steps after {allowed[body.stage]} that already ran can follow the change: "
                                 f"{', '.join(wrong)}")
    follow = list(body.follow)
    working = run.status in WORKING or get_runner().is_active(run_id)
    if working and run.current_stage in later and run.current_stage not in follow:
        follow.append(run.current_stage)  # the step being stopped starts over: it always follows
    # A step whose work is no longer in effect (a step before it started over, or failed starting over) has nothing
    # to keep: it runs again whatever was ticked, or the steps after it would miss its documents and code.
    in_effect = {e.stage for e in workspace._effective(executions, run.stage_defs, None)}
    undone = [k for k in later if k not in in_effect and k not in follow]
    follow += undone
    follow = [k for k in later if k in follow]  # in workflow order
    change = {"stage": body.stage, "notes": notes, "follow": follow, "by": user.display_name,
              "at": utcnow().isoformat()}
    title = allowed[body.stage]
    if working:
        run.pending_change = change
        db.commit()
        common.request_stop(run_id, reason=f"Stopped: {user.display_name} asked to change {title}")
        questions.cancel_open(run_id)
        emit(run_id, "status", f"{user.display_name} asked to change {title}: the working step stops at its next turn, "
                               f"then the run goes back to {title}", body.stage)
        if not get_runner().is_active(run_id):  # it finished meanwhile: nothing will stop, so apply the change now
            common.request_stop(run_id, on=False)
            get_runner()._apply_pending_change(run_id)
        db.refresh(run)
        return run
    if run.status not in RESTARTABLE:
        raise HTTPException(409, "The run can't go back to an earlier step right now")
    if run.status == "changes_requested" and run.pending_rerun:
        latest = db.scalar(select(Approval).where(Approval.run_id == run_id, Approval.gate == run.pending_rerun["gate"])
                           .order_by(Approval.id.desc()).limit(1))
        if latest is not None and latest.decision == "reject":
            db.delete(latest)  # the held rejection never took effect; the change replaces it
    graph.discard_stopped_work(run_id)
    before, before_stage = run.status, run.current_stage
    run.status, run.error, run.pending_rerun, run.current_stage = "running", None, None, body.stage
    db.commit()
    kept = [k for k in later if k not in follow]
    emit(run_id, "status", f"{user.display_name} changed {title}: {notes[:200]}"
         + (f"; {len(follow)} later step(s) update in place" if follow else "")
         + (f", {len(kept)} kept as they are" if kept else ""), body.stage)
    if undone:
        titles = {d["key"]: d.get("title") or d["key"] for d in run.stage_defs}
        emit(run_id, "log", f"{', '.join(titles[k] for k in undone)} run again too: their earlier work is no longer in "
                            "effect (a step before them started over), so there is nothing to keep", body.stage)
    delivery.refresh_code_settings(run_id)
    db.refresh(run)
    try:
        get_runner().amend(run_id, body.stage, notes, follow)
    except RunBusyError as e:
        run.status, run.current_stage = before, before_stage
        db.commit()
        raise HTTPException(409, str(e))
    return run


@router.post("/runs/{run_id}/restart", response_model=RunOut)
def restart(run_id: str, body: Restart, db: Session = Depends(get_db),
            user: CurrentUser = Depends(require("runs.start"))):
    """Re-run the workflow from a stage that already completed, e.g. after its agent's instructions changed. That
    stage and the ones after it update their existing documents with the agents' current settings, or with `fresh`
    regenerate them from where the stage started (earlier attempts, approvals and diffs stay recorded)."""
    run = _run_or_404(db, run_id)
    new_branch = (body.new_branch or "").strip() or None
    if new_branch:
        _check_new_branch(run, new_branch, body.fresh)
    return _restart(db, run, body.stage, user, body.notes, body.fresh, new_branch=new_branch)


def _check_new_branch(run: Run, branch: str, fresh: bool) -> None:
    """A fresh re-run on a new feature branch: a valid name other than the run's branch and its base branches."""
    from app.tools.git_ops import valid_branch
    if not fresh:
        raise HTTPException(422, "A new branch is only cut for a fresh re-run")
    if not delivery.run_repos(run):
        raise HTTPException(422, "The run hasn't checked out any repository yet, so there is no branch to cut again")
    bases = {run.base_branch, *(r.get("base_branch") for r in run.repositories or [])}
    if not valid_branch(branch) or branch == run.branch or branch in bases:
        raise HTTPException(422, f"{branch!r} can't be the new branch: choose a valid name other than {run.branch} "
                                 "and the base branch")
    for repo in delivery.run_repos(run):  # as last fetched; cutting it fetches again and checks once more
        mirror = repos.mirror_dir(run.project, repo["url"])
        if mirror.exists() and git_ops.commit_info(mirror, f"refs/heads/{branch}") is not None:
            raise HTTPException(409, f"{repo['name']} already has a branch {branch}: choose another name")


def _restart(db: Session, run: Run, stage: str, user: CurrentUser, notes: str | None = None, fresh: bool = False,
             must_have_run: bool = True, new_branch: str | None = None) -> Run:
    """Run the workflow again from `stage`. `must_have_run`: only from a stage that completed (a re-run that brings
    the run up to date may start at a step the workflow added before the point it had reached)."""
    run_id = run.id
    if run.status not in RESTARTABLE or get_runner().is_active(run_id):
        raise HTTPException(409, "The run is working; wait for it to stop or reach a gate, then re-run")
    step = next((s for s in run.stage_defs if s["key"] == stage), None)
    if step is None or step["kind"] != "agent":
        raise HTTPException(422, f"{stage} is not an agent step of this run's workflow")
    executions = list(db.scalars(select(StageExecution).where(StageExecution.run_id == run_id)
                                 .options(defer(StageExecution.diff), defer(StageExecution.prompt), defer(StageExecution.repos), defer(StageExecution.inputs))))
    blocked = workspace.rerun_blocked(run, executions).get(stage)
    if blocked:  # top down: an earlier step must complete first
        raise HTTPException(409, f"{step['title']} can't be re-run yet: {blocked}")
    if not fresh and workspace.own_work_rolled_back(run, executions, stage):
        fresh = True  # nothing of it to update in place: it starts over
        emit(run_id, "log", f"{step['title']}'s earlier work was rolled back (its latest attempt failed), so it "
                            "starts fresh rather than updating its documents in place", stage)
    if must_have_run and not db.scalar(select(StageExecution.id).where(
            StageExecution.run_id == run_id, StageExecution.stage == stage, StageExecution.status == "completed").limit(1)):
        raise HTTPException(422, f"{step['title']} hasn't completed yet, so there is nothing to re-run")
    if run.status == "changes_requested" and run.pending_rerun:
        latest = db.scalar(select(Approval).where(Approval.run_id == run_id, Approval.gate == run.pending_rerun["gate"])
                           .order_by(Approval.id.desc()).limit(1))
        if latest is not None and latest.decision == "reject":
            db.delete(latest)  # the held rejection never took effect; the restart replaces it
    if graph.discard_stopped_work(run_id):  # a re-run starts the steps over: nothing stopped is continued
        emit(run_id, "log", "What the failed attempt kept was undone, as the workflow re-runs")
    if not new_branch and (run.delivery or {}).get("failed_cut"):  # re-run on the run's branch after all
        run.delivery = {k: v for k, v in run.delivery.items() if k != "failed_cut"}
    before, before_stage = run.status, run.current_stage
    # current_stage moves now, so the timeline shows the step re-running at once, not only once its agent starts.
    run.status, run.error, run.pending_rerun, run.current_stage = "running", None, None, stage
    db.commit()
    later = sum(1 for s in run.stage_defs[run.stage_defs.index(step) + 1:] if s["kind"] == "agent")
    how = (f"starting fresh on a new branch {new_branch} cut from the latest base branch" if new_branch else
           "starting fresh: the workspace is rolled back and the documents regenerated" if fresh else
           "documents are updated with the agents' current settings")
    emit(run_id, "status", f"{user.display_name} re-ran the workflow from {step['title']}"
                           + (f" and the {later} step(s) after it" if later else "") + f": {how}", stage)
    delivery.refresh_code_settings(run_id)  # the workflow's current code settings (which steps change code, where)
    db.refresh(run)
    try:
        get_runner().restart(run_id, stage, notes, fresh=fresh, new_branch=new_branch, user_id=user.id)
    except RunBusyError as e:
        run.status, run.current_stage = before, before_stage
        db.commit()
        raise HTTPException(409, str(e))
    return run


@router.post("/runs/{run_id}/retry", response_model=RunOut)
def retry(run_id: str, body: RetryIn | None = None, db: Session = Depends(get_db),
          user: CurrentUser = Depends(require("runs.start"))):
    """Run the failed step again. It continues from what its stopped attempt kept (documents, and commits in its
    repository), so finished work isn't paid for twice; with `fresh` it starts over from where the step started."""
    run = _run_or_404(db, run_id)
    if run.status != "failed":
        raise HTTPException(409, "Only failed runs can be retried")
    cut = (run.delivery or {}).get("failed_cut")
    if cut:  # cutting a fresh re-run's new branch failed: cut it again (nothing of the re-run ran yet)
        return _restart(db, run, cut["stage"], user, fresh=True, new_branch=cut["branch"])
    fresh = body is not None and body.fresh
    notes = ((body.notes if body else None) or "").strip() or None
    if fresh and graph.discard_stopped_work(run_id):
        emit(run_id, "status", "Retrying from scratch: what the failed attempt kept was undone")
    else:
        emit(run_id, "status", "Retrying" + ("" if fresh else ", continuing from what the failed attempt kept"))
    if notes:
        emit(run_id, "log", f"Notes for the retry: {notes}", run.current_stage)
    delivery.refresh_code_settings(run_id)
    try:
        get_runner().retry(run_id, notes)
    except RunBusyError as e:
        raise HTTPException(409, str(e))
    return run


@router.post("/runs/{run_id}/stop", status_code=202)
def stop_run(run_id: str, db: Session = Depends(get_db), access: ProjectAccess = Depends(project_context),
             user: CurrentUser = Depends(require_admin("stop a run"))) -> dict:
    """Stop a run whose agent is working (e.g. going round in circles): it ends at its next turn or tool call, and a
    question it waits on is cancelled. The step fails, keeping what it did; retry it, with notes or changed inputs,
    or from scratch."""
    run = _run_or_404(db, run_id)
    if not get_runner().is_active(run_id) and run.status == "running" and run.waiting_on:
        # waiting to try its code step again (app/reservations.py): it stops now
        run.status, run.error, run.waiting_on = "failed", f"Stopped by {user.display_name} while waiting", None
        db.commit()
        emit(run_id, "error", f"Run failed: stopped by {user.display_name} while waiting", run.current_stage)
        return {"stopping": False}
    if not get_runner().is_active(run_id):
        raise HTTPException(409, "The run isn't working right now, so there is nothing to stop")
    common.request_stop(run_id)
    questions.cancel_open(run_id)
    emit(run_id, "status", f"{user.display_name} stopped the run: the agent ends at its next step", run.current_stage)
    return {"stopping": True}


@router.get("/runs/{run_id}/questions", response_model=list[QuestionOut])
def list_questions(run_id: str, db: Session = Depends(get_db)):
    _run_or_404(db, run_id)
    return db.scalars(select(Question).where(Question.run_id == run_id).order_by(Question.id)).all()


@router.post("/questions/{question_id}/answer", response_model=QuestionOut)
def answer_question(question_id: int, body: AnswerIn, db: Session = Depends(get_db),
                    user: CurrentUser = Depends(require("runs.edit"))):
    question = db.get(Question, question_id)
    if question is None:
        raise HTTPException(404, "Question not found")
    _run_or_404(db, question.run_id)
    db.close()
    try:
        return questions.answer(question_id, body.answer, user.display_name)
    except KeyError:
        raise HTTPException(404, "Question not found")
    except ValueError as e:
        raise HTTPException(409, str(e))


@router.get("/runs/{run_id}/artifacts", response_model=list[ArtifactSummary])
def list_artifacts(run_id: str, db: Session = Depends(get_db)):
    run = _run_or_404(db, run_id)
    # Without the documents' content (every attempt's documents; the list doesn't show it), each with its group
    from app import contracts_store, document_groups

    rows = db.scalars(select(Artifact).where(Artifact.run_id == run_id).order_by(Artifact.id)
                      .options(defer(Artifact.content))).all()
    listings = db.scalars(select(Artifact).where(
        Artifact.run_id == run_id,
        Artifact.name.in_((contracts_store.LINKED_CONTRACTS_FILE, contracts_store.DECISIONS_FILE)))).all()
    group = document_groups.groups(rows, run.domain or "", listings)
    return [ArtifactSummary.model_validate(a).model_copy(update={"group": group.get(a.id)}) for a in rows]


@router.get("/runs/{run_id}/documents.zip")
def run_documents_zip(run_id: str, db: Session = Depends(get_db)):
    """Every document the run's agents generated (latest attempt of each stage), as one zip, a folder per stage."""
    run = _run_or_404(db, run_id)
    name = document_export.filename(run.domain, run.operation)
    return Response(document_export.run_zip(db, run), media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.get("/artifacts/{artifact_id}", response_model=ArtifactOut)
def get_artifact(artifact_id: int, db: Session = Depends(get_db)):
    artifact = db.get(Artifact, artifact_id)
    if artifact is None:
        raise HTTPException(404, "Artifact not found")
    _run_or_404(db, artifact.run_id)
    return artifact


@router.put("/artifacts/{artifact_id}", response_model=ArtifactOut)
def edit_artifact(artifact_id: int, body: ArtifactUpdate, db: Session = Depends(get_db),
                  user: CurrentUser = Depends(require("runs.edit"))):
    """Manual edit before approval: stored, so later stages (which get documents from the database) build on it."""
    artifact = db.get(Artifact, artifact_id)
    if artifact is None:
        raise HTTPException(404, "Artifact not found")
    run = _run_or_404(db, artifact.run_id)
    if run.status not in ("awaiting_approval", "changes_requested"):
        raise HTTPException(409, "Artifacts can only be edited while the run is waiting for approval or amendments")
    artifact.content = body.content
    db.commit()
    emit(run.id, "artifact", f"Artifact edited by {user.display_name}: {artifact.path}", artifact.stage)
    return artifact


@router.get("/runs/{run_id}/stages/{execution_id}/prompt", dependencies=[Depends(require("runs.inspect"))])
def stage_prompt(run_id: str, execution_id: int, db: Session = Depends(get_db)) -> dict:
    """The full prompt the attempt's agent was given: its system prompt (instructions and guardrails), its task message
    (with the documents, the domain's guidance, notes and answers) and its tools; with the provider it ran on."""
    import json

    _run_or_404(db, run_id)
    ex = db.get(StageExecution, execution_id)
    if ex is None or ex.run_id != run_id:
        raise HTTPException(404, "No such step attempt")
    if not ex.prompt:
        raise HTTPException(404, "Not recorded for this attempt (it ran before prompts were recorded, or is a gate)")
    return json.loads(ex.prompt)


@router.get("/runs/{run_id}/stages/{execution_id}/diff")
def stage_diff(run_id: str, execution_id: int, db: Session = Depends(get_db)):
    run = _run_or_404(db, run_id)
    ex = db.get(StageExecution, execution_id)
    if ex is None or ex.run_id != run_id:
        raise HTTPException(404, "No diff for this stage execution")
    code = ex.diff
    if code is None and ex.start_sha and ex.end_sha and ex.start_sha != ex.end_sha:
        try:  # attempts from before diffs were stored
            code = git_ops.diff(Path(run.workspace), ex.start_sha, ex.end_sha)
        except git_ops.GitError:
            raise HTTPException(410, "This attempt was rolled back and its commits are no longer available")
    nested = "".join((c or {}).get("diff") or "" for c in (ex.repos or {}).values())
    # Documents live in the database, so their changes are worked out from the versions stored there (attempts
    # from when documents were in git already have them in the code diff).
    docs = "" if code and f"a/{DOCS_ROOT}/" in code else _document_diff(db, ex)
    return {"diff": "".join(part for part in (code or "", nested, docs) if part)}


def _document_diff(db: Session, ex: StageExecution) -> str:
    import difflib
    out = []
    mine = db.scalars(select(Artifact).where(Artifact.run_id == ex.run_id, Artifact.stage == ex.stage,
                                             Artifact.attempt == ex.attempt).order_by(Artifact.id)).all()
    # Documents a stopped attempt kept are where a retry continued from: the diff is against the version before them.
    stopped = {(stage, attempt) for stage, attempt in db.execute(select(StageExecution.stage, StageExecution.attempt)
               .where(StageExecution.run_id == ex.run_id, StageExecution.status == "failed"))} - {(ex.stage, ex.attempt)}
    for a in mine:
        before = next((b for b in db.scalars(select(Artifact).where(
            Artifact.run_id == ex.run_id, Artifact.path == a.path, Artifact.id < a.id).order_by(Artifact.id.desc()))
            if (b.stage, b.attempt) not in stopped), None)
        old = before.content if before is not None else ""
        if old == a.content:
            continue
        lines = list(difflib.unified_diff(old.splitlines(keepends=True), a.content.splitlines(keepends=True),
                                          "/dev/null" if before is None else f"a/{a.path}", f"b/{a.path}"))
        if lines:
            header = f"diff --git a/{a.path} b/{a.path}\n" + ("new file mode 100644\n" if before is None else "")
            out.append(header + "".join(line if line.endswith("\n") else line + "\n" for line in lines))
    return "".join(out)


EVENTS_BATCH = 500
EVENTS_FALLBACK_SECONDS = 10


@router.get("/runs/{run_id}/events")
async def events(run_id: str, request: Request, after: int = 0):
    """Server-sent events: the run's audit log, then live updates. Once the stored log has been sent, a `ready` event
    tells the page that what follows is new (the page refreshes the run for those, not for the history). A browser
    reconnecting sends Last-Event-ID: only what it missed is sent again."""
    def check() -> None:
        with session_scope() as s:
            _run_or_404(s, run_id)

    await asyncio.to_thread(check)  # off the event loop, like every database call here

    def fetch(last_id: int) -> list[EventOut]:
        with session_scope() as s:
            rows = s.scalars(select(AuditEvent).where(AuditEvent.run_id == run_id, AuditEvent.id > last_id)
                             .order_by(AuditEvent.id).limit(EVENTS_BATCH)).all()
            return [EventOut.model_validate(r) for r in rows]

    try:
        resumed = int(request.headers.get("last-event-id") or 0)
    except ValueError:
        resumed = 0

    async def stream():
        last_id, ready = max(after, resumed), False
        while not await request.is_disconnected():
            mark, read_at = emitted(run_id), time.monotonic()
            batch = await asyncio.to_thread(fetch, last_id)
            for ev in batch:
                last_id = ev.id
                yield {"id": str(ev.id), "event": "audit", "data": json.dumps(ev.model_dump(mode="json"))}
            if len(batch) == EVENTS_BATCH:
                continue  # more of the stored log: send it straight away
            if not ready:
                ready = True
                yield {"event": "ready", "data": str(last_id)}
            # The database is read again only once this process recorded an event of the run (checked every 0.5 s),
            # or after EVENTS_FALLBACK_SECONDS in case one was recorded some other way
            # (with agent workers, events are recorded by other processes too: the database is read every second)
            fallback = 1 if queued_runs() else EVENTS_FALLBACK_SECONDS
            while (emitted(run_id) == mark and time.monotonic() - read_at < fallback
                   and not await request.is_disconnected()):
                await asyncio.sleep(0.5)

    return EventSourceResponse(stream())


# --- reviewing and committing the code changes (app/delivery.py) ---------------------------------------------------

class CommitIn(BaseModel):
    repo: str = delivery.ROOT  # which of the run's repositories (see /runs/{id}/repositories)
    message: str = Field(min_length=1, max_length=10_000)
    branch: str = Field(min_length=1, max_length=255)
    files: list[str] = Field(min_length=1)
    resolutions: dict[str, dict] = {}  # path: {"content": str} | {"use": "ours" | "theirs"} | {"delete": true}
    latest_sha: str = Field(pattern=r"^[0-9a-f]{40}$")  # the base branch commit the review showed
    head_sha: str = Field(pattern=r"^[0-9a-f]{40}$")  # the run's commit the review showed


def _deliverable(db: Session, run_id: str) -> Run:
    run = _run_or_404(db, run_id)
    if run.scope not in (None, "operation") or not delivery.run_repos(run):
        raise HTTPException(409, "This run doesn't work on a repository")
    return run


PREPARING = "Preparing the run's workspace: checking out its repositories and replaying its steps' changes…"


def _workspace_ready(run_id: str) -> None:
    """503 (the page retries) while the run's workspace is being rebuilt in the background: a request never waits for
    a clone and a replay of every step."""
    if not workspace.ready_or_preparing(run_id):
        raise HTTPException(503, PREPARING)


@router.get("/runs/{run_id}/repositories")
def run_repositories(run_id: str, db: Session = Depends(get_db)):
    """The repositories the run works on: which it changed, and what was committed to each. 503 while its workspace
    is being rebuilt (the page asks again)."""
    _deliverable(db, run_id)
    db.close()
    try:
        _workspace_ready(run_id)
        return delivery.repositories(run_id)
    except (delivery.DeliveryError, git_ops.GitError) as e:
        raise HTTPException(409, str(e))


@router.get("/runs/{run_id}/changes")
def run_changes(run_id: str, repo: str = delivery.ROOT, db: Session = Depends(get_db),
                user: CurrentUser = Depends(auth.current_user)):
    """The files the run changed in one repository, and how they merge with its latest base branch (fetched now, as
    the user)."""
    _deliverable(db, run_id)
    if get_runner().is_active(run_id):
        raise HTTPException(409, "The run is working; review its changes when it stops")
    db.close()
    try:
        _workspace_ready(run_id)
        return delivery.changes(run_id, repo, user.id)
    except (delivery.DeliveryError, git_ops.GitError) as e:
        raise HTTPException(409, str(e))


@router.get("/runs/{run_id}/changes/file")
def run_change_file(run_id: str, path: str, latest: str, repo: str = delivery.ROOT, db: Session = Depends(get_db)):
    _deliverable(db, run_id)
    db.close()
    try:
        return delivery.file_detail(run_id, repo, path, latest)
    except (delivery.DeliveryError, git_ops.GitError) as e:
        raise HTTPException(409, str(e))


@router.post("/runs/{run_id}/commit")
def commit_changes(run_id: str, body: CommitIn, db: Session = Depends(get_db),
                   user: CurrentUser = Depends(require("runs.approve"))):
    """Commit the chosen files on the feature branch, as the user, and push it with their git credentials."""
    run = _deliverable(db, run_id)
    if run.status != "awaiting_commit":
        raise HTTPException(409, "The run isn't waiting for its changes to be committed")
    after_step = run.current_stage is not None
    db.close()  # pushing can take a while; don't hold a connection
    try:
        result = delivery.commit(run_id, body.repo, user.id, body.message, body.branch.strip(), body.files,
                                 body.resolutions, body.latest_sha, body.head_sha)
    except (delivery.DeliveryError, git_ops.GitError) as e:
        raise HTTPException(409, str(e))
    # a draft merge/pull request on GitLab or Azure DevOps (app/pull_requests.py); never fails the commit
    try:
        opened = pull_requests.open_for(run_id, body.repo, user.id)
    except Exception:  # noqa: BLE001 - logged; Open again on the run page retries
        logging.getLogger(__name__).exception("Opening the pull request of run %s failed", run_id)
        opened = None
    if opened:
        result = {**result, "pull_request": opened}
    if after_step:
        _go_on(run_id)  # committed right after the step: the workflow continues
    else:
        workspace.release_if_completed(run_id)  # the last commit finished the run
        reservations.after_run(run_id)  # its files stay held only while its monolith pull request is open
    return result


@router.get("/runs/{run_id}/reservations")
def run_reservations(run_id: str, db: Session = Depends(get_db)) -> list[dict]:
    """The monolith files the run holds until its change is merged (app/reservations.py)."""
    _run_or_404(db, run_id)
    return [{"path": r.path, "reason": r.reason, "repository": r.repository, "since": r.reserved_at.isoformat()}
            for r in reservations.held(run_id)]


@router.post("/runs/{run_id}/reservations/release")
def release_reservations(run_id: str, db: Session = Depends(get_db),
                         user: CurrentUser = Depends(require_admin("release a run's files"))) -> dict:
    """Release the files a run holds (it sits at a gate for days, its change was merged some other way): runs
    waiting for them go on."""
    _run_or_404(db, run_id)
    return {"released": reservations.release(run_id, f"released by {user.display_name}")}


@router.get("/reservations")
def all_reservations(access: ProjectAccess = Depends(project_context)) -> list[dict]:
    """Every monolith file held in the project, by run."""
    return reservations.project_reservations(access.project)


@router.get("/runs/{run_id}/pull-requests")
def run_pull_requests(run_id: str, db: Session = Depends(get_db), user: CurrentUser = Depends(auth.current_user)) -> list:
    """The run's draft merge/pull requests with their pipelines' checks, read from GitLab or Azure DevOps (as the
    person looking, with their access token for the host), and the repositories where one couldn't be opened."""
    _run_or_404(db, run_id)
    db.close()  # the platforms may take a while to answer
    return pull_requests.statuses(run_id, user.id)


@router.post("/runs/{run_id}/pull-requests/{repo}")
def open_pull_request(run_id: str, repo: str, db: Session = Depends(get_db),
                      user: CurrentUser = Depends(require("runs.approve"))) -> dict:
    """Open the repository's pull request again (after one couldn't be: no access token, the platform down)."""
    run = _run_or_404(db, run_id)
    record = ((run.delivery or {}).get("repos") or {}).get(repo)
    if not record or record.get("status") != "pushed":
        raise HTTPException(409, "Nothing was pushed to that repository yet")
    db.close()
    opened = pull_requests.open_for(run_id, repo, user.id)
    if opened is None:
        found = ((pull_requests.statuses(run_id, user.id)) or [])
        error = next((p["error"] for p in found if p["repo"] == repo and p["error"]), None)
        raise HTTPException(409, error or "The repository is on no platform the Studio opens pull requests on "
                                          "(GitLab, Azure DevOps): set it in Project settings → Git platforms")
    return opened


def _go_on(run_id: str) -> None:
    """Resume a run that waits right after a step (to commit its code). Like every way a
    run goes on, it first picks up the workflow's current code settings for the steps still to run."""
    delivery.refresh_code_settings(run_id)
    with session_scope() as s:
        s.get(Run, run_id).status = "running"
    get_runner().resume(run_id, {"go_on": True})


@router.post("/runs/{run_id}/finish", status_code=204)
def finish_without_commit(run_id: str, db: Session = Depends(get_db),
                          user: CurrentUser = Depends(require("runs.approve"))):
    run = _run_or_404(db, run_id)
    if run.status != "awaiting_commit":
        raise HTTPException(409, "The run isn't waiting for its changes to be committed")
    after_step, stage = run.current_stage is not None, run.current_stage
    db.close()
    if after_step:  # right after a step: go on without committing; the changes are offered again later
        emit(run_id, "status", f"{user.display_name} went on without committing yet", stage)
        _go_on(run_id)
    else:
        delivery.finish_without_commit(run_id, user.id)
        workspace.release_if_completed(run_id)


def _branches_to_confirm(run_id: str) -> dict | None:
    """What a run waiting at a branch confirmation asks, with the workflow's current code settings: a change to the
    step's repository or base branch since the run got there shows (and applies) at once. The step works out the same
    question when it goes on, so the answer fits it."""
    if get_runner().is_active(run_id):
        return None
    pending = get_runner().pending_gate(run_id)
    if not pending or pending.get("kind") != "branches":
        return None
    delivery.refresh_code_settings(run_id)
    return delivery.confirmation_needed(run_id, pending["stage"])


class BranchesIn(BaseModel):
    feature_branch: str = Field(min_length=1, max_length=255)
    base_branch: str | None = Field(default=None, max_length=255)  # for a repository not checked out yet
    update_base: bool = False  # also bring in (merge) the latest of the repository's base branch


@router.post("/runs/{run_id}/branches", response_model=RunOut)
def confirm_branches(run_id: str, body: BranchesIn, db: Session = Depends(get_db),
                     user: CurrentUser = Depends(require("runs.start"))):
    """Confirm (or change) the branches a step is about to change code on; the step then starts."""
    run = _run_or_404(db, run_id)
    pending = get_runner().pending_gate(run_id) if run.status == "awaiting_branches" else None
    if not pending or pending.get("kind") != "branches":
        raise HTTPException(409, "The run isn't waiting for branches to be confirmed")
    pending = _branches_to_confirm(run_id) or pending  # as the step will see it when it goes on
    key = pending["repository"]["key"]
    db.close()
    try:
        delivery.check_confirmation(run_id, key, body.feature_branch.strip(), body.base_branch, user.id)
    except ValueError as e:
        raise HTTPException(422, str(e))
    emit(run_id, "status", f"{user.display_name} confirmed branch {body.feature_branch.strip()} for "
                           f"{pending['repository']['name']}", pending["stage"])
    get_runner().resume(run_id, {"feature_branch": body.feature_branch.strip(), "base_branch": body.base_branch,
                                 "update_base": body.update_base, "user_id": user.id})
    with session_scope() as s:
        out = RunOut.model_validate(s.get(Run, run_id))
    return out
