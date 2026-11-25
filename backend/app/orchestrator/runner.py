"""Drives each run's graph. One LangGraph thread (thread_id = run id) per run, checkpointed in the database.

Where a run executes (app/runqueue.py): with STUDIO_RUN_MODE=inprocess, every step on this process's threads. With
STUDIO_RUN_MODE=db, the API's runner (role "api") executes the steps that read and write documents and the gates, and
its graph stops before each step that changes code (and its commit review): the run is then queued, and an agent
worker's runner (role "worker", app/worker.py) continues it from the checkpoint until the next gate, question, review
or the end. What decides is the graph's next node: a resume, retry or restart whose next node changes code is queued
too. A worker never hands a run back: it executes whatever comes until the run stops."""

import json
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from langgraph.types import Command

from sqlalchemy import delete

from app.db.models import Run, StageExecution
from app.db.session import emit, session_scope
from app import delivery, git_auth, legacy, projects, repos
from app.orchestrator import questions
from app.orchestrator.checkpointer import SqlAlchemySaver
from app.config import queued_runs
from app import reservations, runqueue
from app.orchestrator.graph import build_graph, code_nodes, follow_note, node_before
from app.orchestrator.stages import FOLLOWS_DOCUMENTS, Workflow
from app.tools import git_ops
from app.workspace import ensure as ensure_workspace
from app.workspace import exclude_nested, recut, release_workspace, start_fresh

log = logging.getLogger(__name__)



def _fetch_for_question(run_id: str, url: str) -> None:
    """A step asks for its branches in a repository the run hasn't checked out: bring the server's copy up to date
    first, so the question can say whether the feature branch already exists there. Best effort: confirming fetches
    again and reports a failure."""
    from app import repos
    with session_scope() as s:
        run = s.get(Run, run_id)
        project, user_id = run.project, run.started_by
    try:
        repos.fetch(project, url, user_id)
    except Exception as e:  # network, credentials: the question shows what the last fetch knew
        log.warning("Could not fetch %s for run %s: %s", url, run_id, e)


def reads_latest_on_rerun(run: Run) -> bool:
    """Discovery runs (bounded contexts, feature listings) only read the monolith and change no code: a step they
    re-run (a redo, a rejection) reads its latest commit rather than the one the run started from. A migration keeps
    its commit, as its code branch was cut from it."""
    return (run.scope or "operation") != "operation" and bool(run.legacy)


def read_latest_monolith(run_id: str, user_id: int | None = None) -> None:
    """Fetch the monolith and point a discovery run at the base branch's latest commit (see reads_latest_on_rerun).
    When git can't be reached, the run reads the copy last fetched (said in the log)."""
    with session_scope() as s:
        run = s.get(Run, run_id)
        if run is None or not reads_latest_on_rerun(run):
            return
        project, branch, before = run.project, run.base_branch, dict(run.legacy)
        user_id = user_id or run.started_by
    try:
        repos.fetch(project, None, user_id)
        legacy.refresh(project)
    except Exception as e:  # noqa: BLE001 - network, credentials: the last fetched copy
        emit(run_id, "log", f"Could not fetch the latest of the monolith, so the re-run reads the copy last fetched: "
                            f"{git_auth.scrub(str(e))}")
    shared = legacy.snapshot(project, user_id, branch)
    if not shared:
        return
    if shared["sha"] == before.get("sha") and shared["url"] == before.get("url"):
        emit(run_id, "log", f"The monolith has no newer commit: the re-run reads {shared['sha'][:10]} as before")
        return
    with session_scope() as s:
        s.get(Run, run_id).legacy = shared
    emit(run_id, "status", f"Re-running on the monolith's latest: {shared['branch'] or 'its default branch'} at "
                           f"{shared['sha'][:10]}{': ' + shared['subject'] if shared.get('subject') else ''} "
                           f"(was {str(before.get('sha') or '')[:10]})")


RunBusyError = runqueue.RunBusyError


class Runner:
    # Generous: a run whose agent is waiting for an answer holds its worker thread.
    def __init__(self, max_workers: int = 16, role: str = "api"):
        self.role = role  # "api" | "worker" (app/worker.py)
        self._saver = SqlAlchemySaver()  # checkpoints live in the studio database
        self._graphs: dict[str, object] = {}  # workflow definition (JSON) -> compiled graph
        self._pool = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="run")
        self._active: set[str] = set()
        self._lock = threading.Lock()
        self._job = threading.local()  # on a worker: the job the thread executes (app/runqueue.py)

    @property
    def hands_off(self) -> bool:
        """Steps that change code go to the agent workers (the API, with queued runs)."""
        return self.role == "api" and queued_runs()

    @staticmethod
    def _config(run_id: str) -> dict:
        return {"configurable": {"thread_id": run_id}}

    def is_active(self, run_id: str) -> bool:
        """Executing here, or queued for or executing on an agent worker."""
        with self._lock:
            if run_id in self._active:
                return True
        return queued_runs() and runqueue.has_open(run_id)

    def has_active(self) -> bool:
        with self._lock:
            return bool(self._active)

    def graph_for(self, run_id: str, stages: list[dict] | None = None):
        """The compiled graph for the workflow snapshot this run started with (`stages`: Run.stage_defs, when the
        caller has the run already: no database read)."""
        if stages is None:
            with session_scope() as s:
                stages = s.get(Run, run_id).stage_defs
        hand_off = self.hands_off
        key = json.dumps([stages, hand_off], sort_keys=True)
        with self._lock:
            if key not in self._graphs:
                self._graphs[key] = build_graph(Workflow.from_dicts(stages), self._saver, hand_off=hand_off)
            return self._graphs[key]

    def pending_gate(self, run_id: str, stages: list[dict] | None = None) -> dict | None:
        snapshot = self.graph_for(run_id, stages).get_state(self._config(run_id))
        for task in snapshot.tasks:
            for intr in task.interrupts:
                return intr.value
        return None

    def start(self, run_id: str) -> None:
        self._submit(run_id, None, initial=True)

    def resume(self, run_id: str, decision: dict, user_id: int | None = None) -> None:
        """Continue past a gate. A rejection re-runs steps: a discovery run reads the monolith's latest for them."""
        prepare = []
        if decision.get("decision") == "reject":
            with session_scope() as s:
                if reads_latest_on_rerun(s.get(Run, run_id)):
                    prepare = [{"op": "read_latest", "user": user_id}]
        self._submit(run_id, decision, prepare=prepare)

    def restart(self, run_id: str, stage: str, notes: str | None = None, fresh: bool = False,
                new_branch: str | None = None, user_id: int | None = None) -> None:
        """Run the workflow again from a stage that already ran, whatever the run's state (completed, failed, or
        waiting at a gate). That stage and every later agent stage re-run with the agents' current settings; gates
        ask for approval again. By default they update their existing documents in place; `fresh` first rolls the
        workspace back to where the stage started, so they regenerate everything (earlier attempts stay recorded)."""
        with session_scope() as s:
            run = s.get(Run, run_id)
            stages = run.stage_defs
            ran = {e.stage for e in run.stages if e.status == "completed"}
        keys = [d["key"] for d in stages]
        at = keys.index(stage)
        # Steps that ran update their documents; a step the workflow gained since (never run here) runs as new.
        values: dict = {"refresh": [] if fresh else [d["key"] for d in stages[at:] if d["kind"] == "agent"
                                                     and d["key"] in ran],
                        "route": stage, "amend": None}  # a re-run of the workflow, not a reviewer's amendment
        if notes:
            # the first step gets the notes; the later steps re-running in place are told why the workflow re-runs
            title = next((d.get("title") or d["key"] for d in stages if d["key"] == stage), stage)
            values["feedback"] = {stage: notes, **{k: f"The workflow is re-running from {title} with these notes: {notes}"
                                                   for k in values["refresh"] if k != stage}}
        # Continue as if the step before had just finished (START for the first step); a pending gate is dropped.
        previous = node_before(Workflow.from_dicts(stages), stage)
        if self.is_active(run_id):
            raise RunBusyError(f"Run {run_id} is already executing")
        with session_scope() as s:
            # The dropped gate never got a decision. Left as it is, the gate would reuse it when the workflow reaches
            # it again, older than the steps re-run since, so the timeline would show the gate as superseded.
            s.execute(delete(StageExecution).where(StageExecution.run_id == run_id,
                                                   StageExecution.status == "awaiting_approval"))
        self.graph_for(run_id).update_state(self._config(run_id), values, as_node=previous)
        prepare = []
        if new_branch:  # fresh, on a new feature branch cut from the latest base branch
            prepare.append({"op": "recut", "stage": stage, "branch": new_branch, "user": user_id})
        elif fresh:
            prepare.append({"op": "start_fresh", "stage": stage})
        with session_scope() as s:
            if reads_latest_on_rerun(s.get(Run, run_id)):  # a discovery run re-runs on the monolith's latest
                prepare.append({"op": "read_latest", "user": user_id})
        self._submit(run_id, None, prepare=prepare)

    def amend(self, run_id: str, stage: str, notes: str, follow: list[str]) -> None:
        """A change to an approved step, fixed forward: `stage` makes only the requested change (in place) and its gate
        asks again; of the steps after it that already ran, those in `follow` update their work where the change
        reaches them, the others are kept as they are (and a gate reviewing only kept steps keeps its approval)."""
        with session_scope() as s:
            run = s.get(Run, run_id)
            stages = run.stage_defs
            ran = {e.stage for e in run.stages if e.status == "completed"}
        keys = [d["key"] for d in stages]
        at = keys.index(stage)
        titles = {d["key"]: d.get("title") or d["key"] for d in stages}
        later = [d["key"] for d in stages[at + 1:] if d["kind"] == "agent" and d["key"] in ran]
        follow = [k for k in later if k in follow]
        kept = [k for k in later if k not in follow]
        values: dict = {
            "route": stage, "refresh": [stage, *follow],
            "feedback": {stage: notes, **{k: follow_note(titles[stage], notes, k) for k in follow}},
            # Domain dependencies following Analysis re-runs only if the change touched what it reads
            "amend": {"stage": stage, "skip": kept, "kept": kept,
                      "check": [k for k in follow if stage in FOLLOWS_DOCUMENTS.get(k, ())]},
        }
        previous = node_before(Workflow.from_dicts(stages), stage)
        if self.is_active(run_id):
            raise RunBusyError(f"Run {run_id} is already executing")
        with session_scope() as s:  # the gate waiting now is dropped (as in restart)
            s.execute(delete(StageExecution).where(StageExecution.run_id == run_id,
                                                   StageExecution.status == "awaiting_approval"))
        self.graph_for(run_id).update_state(self._config(run_id), values, as_node=previous)
        self._submit(run_id, None)

    def retry(self, run_id: str, notes: str | None = None) -> None:
        """Run the failed step again. `notes` reach its agent with the step (what to do differently), as a reviewer's
        comments do."""
        if not self.graph_for(run_id).get_state(self._config(run_id)).values:
            # It failed before the first step started (e.g. preparing its workspace), so nothing was saved to resume
            # from: start it again, without what a failed checkout may have left behind.
            with session_scope() as s:
                ws = Path(s.get(Run, run_id).workspace)
            git_ops.remove_tree(ws)
            self._submit(run_id, None, initial=True)
            return
        if notes:
            with session_scope() as s:
                run = s.get(Run, run_id)
                stages, stage = run.stage_defs, run.current_stage
            keys = [d["key"] for d in stages]
            if stage in keys and stages[keys.index(stage)]["kind"] == "agent":
                graph = self.graph_for(run_id)
                feedback = {**(graph.get_state(self._config(run_id)).values.get("feedback") or {}), stage: notes}
                # As a restart does: continue as if the step before had just finished, so the failed step runs next.
                graph.update_state(self._config(run_id), {"feedback": feedback, "route": stage},
                                   as_node=node_before(Workflow.from_dicts(stages), stage))
        # Invoking with None continues from the last checkpoint, re-running the node that failed.
        self._submit(run_id, None)

    def _goes_to_worker(self, run_id: str, initial: bool) -> bool:
        """With queued runs: whether this execution starts with a step that changes code (always, on a worker)."""
        if not queued_runs():
            return False
        if self.role == "worker":
            return True
        with session_scope() as s:
            stages = s.get(Run, run_id).stage_defs
        nodes = set(code_nodes(Workflow.from_dicts(stages)))
        if not nodes:
            return False
        if initial:
            return stages[0]["key"] in nodes
        return bool(nodes & set(self.graph_for(run_id, stages).get_state(self._config(run_id)).next))

    def _submit(self, run_id: str, resume: dict | None = None, initial: bool = False,
                prepare: list[dict] | None = None) -> None:
        """Execute the run (here or, with queued runs, on an agent worker): resume its pending interrupt with `resume`,
        or continue from its checkpoint."""
        prepare = prepare or []
        if self._goes_to_worker(run_id, initial):
            if self.is_active(run_id) and self.role == "api":
                raise RunBusyError(f"Run {run_id} is already executing")
            self._queue(run_id, runqueue.Job(run_id, resume, initial, prepare))
            return
        with self._lock:
            if run_id in self._active:
                raise RunBusyError(f"Run {run_id} is already executing")
            self._active.add(run_id)
        try:  # shown as running at once, so the page that asked (an approval, a re-run) doesn't offer it again
            if queued_runs() and runqueue.has_open(run_id):
                raise RunBusyError(f"Run {run_id} is already executing")
            with session_scope() as s:
                run = s.get(Run, run_id)
                run.status, run.error = "running", None
                if queued_runs():
                    run.executor = "api"
        except Exception:
            with self._lock:
                self._active.discard(run_id)
            raise
        self._pool.submit(self._drive, run_id, resume, initial, prepare)

    def _queue(self, run_id: str, job: runqueue.Job) -> None:
        """Queue the run for an agent worker; it shows as running (waiting for a worker) meanwhile."""
        runqueue.enqueue(job, replacing=getattr(self._job, "id", None))
        with session_scope() as s:
            run = s.get(Run, run_id)
            run.status, run.error = "running", None
            stage = next((d for d in run.stage_defs if d["key"] == run.current_stage), None)
        emit(run_id, "status", "Waiting for an agent worker to take the steps that change code"
                               f"{' (' + (stage.get('title') or stage['key']) + ')' if stage else ''}")

    def _wait(self, run_id: str, waiting: "reservations.Waiting") -> None:
        """The run's next code step waits (files held by another run, the code graph behind main): try again in
        RETRY_SECONDS, on a worker (queued, so no worker is held meanwhile) or on this process's timer."""
        reservations.wait(run_id, waiting)
        if queued_runs():
            try:
                runqueue.enqueue(runqueue.Job(run_id), replacing=getattr(self._job, "id", None),
                                 delay=reservations.RETRY_SECONDS)
            except RunBusyError:
                pass  # queued already
            return

        def again():
            with session_scope() as s:
                run = s.get(Run, run_id)
                still = run is not None and run.status == "running" and run.waiting_on
            if still and not self.is_active(run_id):
                try:
                    self._submit(run_id, None)
                except Exception:  # noqa: BLE001 - e.g. started otherwise meanwhile
                    log.exception("Trying run %s's waiting step again failed", run_id)

        timer = threading.Timer(reservations.RETRY_SECONDS, again)
        timer.daemon = True
        timer.start()

    def _prepare(self, run_id: str, steps: list[dict]) -> None:
        """What a restart or rejection does before the graph continues (it may clone the monolith, so here)."""
        for step in steps:
            op = step["op"]
            if op == "recut":  # fresh, on a new feature branch cut from the latest base branch
                recut(run_id, step["stage"], step["branch"], step.get("user"))
            elif op == "start_fresh":
                start_fresh(run_id, step["stage"])
            elif op == "read_latest":
                read_latest_monolith(run_id, step.get("user"))
            else:
                raise ValueError(f"Unknown preparation {op}")

    def execute(self, claim: runqueue.Claim) -> None:
        """On an agent worker: execute a claimed job until the run stops (a gate, a question, a review, the end)."""
        job, run_id = claim.job, claim.job.run_id
        with self._lock:
            if run_id in self._active:
                raise RunBusyError(f"Run {run_id} is already executing")
            self._active.add(run_id)
        self._job.id = claim.id
        try:
            resume, initial, prepare = job.resume, job.initial, job.prepare
            if claim.recovered:  # the worker that had it stopped: continue from the last checkpoint
                questions.cancel_open(run_id)
                snapshot = self.graph_for(run_id).get_state(self._config(run_id))
                if snapshot.values:
                    initial = False
                    if not any(t.interrupts for t in snapshot.tasks):
                        resume = None  # the decision was taken in: the graph went on from there
                if prepare:
                    emit(run_id, "log", "The agent worker that was preparing this run stopped: preparing it again")
                emit(run_id, "status", "Continuing on another agent worker from the last finished step")
            with session_scope() as s:
                run = s.get(Run, run_id)
                run.status, run.error = "running", None
            self._drive(run_id, resume, initial, prepare)
        finally:
            self._job.id = None
            with self._lock:
                self._active.discard(run_id)

    def _drive(self, run_id: str, resume: dict | None, initial: bool, prepare: list[dict] | None = None) -> None:
        inp = Command(resume=resume) if resume is not None else None
        hand_off, waiting = False, None
        try:
            with session_scope() as s:
                run = s.get(Run, run_id)
                run.status, run.error = "running", None
                domain, operation, workspace, branch = run.domain, run.operation, run.workspace, run.branch
                repository, source_branch, started_by = delivery.run_repository(run), run.base_branch, run.started_by
                projects.set_current(run.project)  # this worker thread now works for the run's project
            if initial and repository:
                # The run reads the project's shared read-only copy of the monolith, and its own workspace holds only
                # documents (and other repositories it changes). A step that changes the monolith's code gets the
                # run its own checkout just before it starts (workspace.check_out_monolith); the base branch chosen
                # for that is kept until then.
                # The base branch as it is now (features merged into it since included): fetched first, so the run
                # reads, and later cuts its branch from, its latest commit. When git can't be reached, the copy last
                # fetched (said in the log).
                try:
                    repos.fetch(projects.current(), None, started_by)
                    legacy.refresh(projects.current())
                except Exception as e:  # noqa: BLE001 - network, credentials: the last fetched copy
                    emit(run_id, "log", f"Could not fetch the latest of the monolith, so this run reads the copy last "
                                        f"fetched: {git_auth.scrub(str(e))}")
                shared = legacy.snapshot(projects.current(), started_by, source_branch)
                git_ops.init_workspace(Path(workspace), None, branch)
                with session_scope() as s:
                    run = s.get(Run, run_id)
                    run.legacy, run.repository = shared, ""
                exclude_nested(Path(workspace))
                emit(run_id, "status", f"Reading the monolith from the shared read-only copy of "
                                       f"{shared['branch'] or 'its default branch'} at {shared['sha'][:10]}"
                                       f"{': ' + shared['subject'] if shared.get('subject') else ''}")
                inp = {"run_id": run_id, "domain": domain, "operation": operation,
                       "feedback": {}, "stage_shas": {}}
            elif initial:
                emit(run_id, "status", f"Preparing workspace: branch {branch}"
                                       f"{f' from {source_branch}' if source_branch else ''}")
                # The server's copy of the repository, shared by the project's runs, fetched first (as the user who
                # started the run) so the run starts from the latest commit.
                source = repos.latest_for_run(projects.current(), repository, started_by,
                                              lambda m: emit(run_id, "log", m))
                base_sha = git_ops.init_workspace(Path(workspace), source, branch, source_branch=source_branch)
                with session_scope() as s:
                    run = s.get(Run, run_id)
                    run.base_sha = base_sha
                    if source and not source_branch:  # the repository's default branch: record which it is
                        run.base_branch = repos.default_branch(Path(source))
                # The other repositories steps change code in are checked out when their branches are confirmed,
                # just before the first such step (see app/delivery.py).
                exclude_nested(Path(workspace))
                inp = {"run_id": run_id, "domain": domain, "operation": operation,
                       "feedback": {}, "stage_shas": {}}
            else:
                ensure_workspace(run_id)
            if prepare:  # e.g. a fresh restart's rollback, done here as it may clone the monolith
                self._prepare(run_id, prepare)

            graph = self.graph_for(run_id)
            graph.invoke(inp, self._config(run_id))
            gate, error = self.pending_gate(run_id), None
            if gate is None and self.hands_off:  # stopped before a step that changes code: a worker continues
                with session_scope() as s:
                    stages = s.get(Run, run_id).stage_defs
                hand_off = bool(set(code_nodes(Workflow.from_dicts(stages)))
                                & set(graph.get_state(self._config(run_id)).next))
        except reservations.Waiting as w:  # its next code step can't start yet: tried again later
            gate, error, waiting = None, None, w
        except Exception as e:
            log.exception("Run %s failed", run_id)
            gate, error = None, e
        finally:
            # Release the run before publishing its new status: a decision or retry sent as soon as the status
            # shows must not be refused as "already executing".
            with self._lock:
                self._active.discard(run_id)
            from app.agents.common import request_stop
            request_stop(run_id, on=False)  # a stop asked for ends with this execution; a retry runs normally

        if self._apply_pending_change(run_id):  # a change to an approved step was asked for while it worked
            return
        if waiting is not None:
            self._wait(run_id, waiting)
            return
        if hand_off and error is None:
            try:
                self._queue(run_id, runqueue.Job(run_id))
                return
            except Exception as e:  # noqa: BLE001 - the run shows it instead of staying "running"
                log.exception("Queuing run %s for an agent worker failed", run_id)
                error = e
        if gate and gate.get("kind") == "branches" and not gate["repository"].get("checked_out"):
            _fetch_for_question(run_id, gate["repository"]["url"])
        review = error is None and not gate and delivery.wants_review(run_id)
        if error is None and not gate and not review:
            # Finished: nothing on disk is needed any more (documents and diffs are in the database, commits
            # pushed). Removed before the run shows as completed, so a completed run never still has a workspace.
            release_workspace(run_id)
        with session_scope() as s:
            run = s.get(Run, run_id)
            run.waiting_on = None
            if error is not None:
                run.status, run.error = "failed", str(error)
            elif gate and gate.get("kind") == "branches":  # a step waits for its branches to be confirmed
                run.status, run.current_stage = "awaiting_branches", gate["stage"]
            elif gate and gate.get("kind") == "commit":  # a step's code changes wait to be reviewed and committed
                run.status, run.current_stage = "awaiting_commit", gate["stage"]
            elif gate:
                run.status, run.current_stage = "awaiting_approval", gate["gate"]
            elif review:  # the workflow is done; a person reviews the code changes and commits them
                run.status, run.current_stage = "awaiting_commit", None
            else:
                run.status, run.current_stage = "completed", None
        if error is not None:
            emit(run_id, "error", f"Run failed: {error}")
        elif gate and gate.get("kind") == "branches":
            emit(run_id, "status", f"Confirm the branches for {gate['repository']['name']} before "
                                   f"{gate['stage_title']} changes code", gate["stage"])
        elif gate and gate.get("kind") == "commit":
            emit(run_id, "status", f"Review the code {gate['stage_title']} changed in {gate['repository']['name']} "
                                   "and commit it", gate["stage"])
        elif review:
            emit(run_id, "status", "Workflow finished: review the code changes and commit them to git")
        elif not gate:
            emit(run_id, "status", "Migration run completed")
        if error is None and not gate and not review:
            reservations.after_run(run_id)  # nothing more changes its files, unless a merge is awaited

    def _apply_pending_change(self, run_id: str) -> bool:
        """When a change to an approved step was asked for while the run worked: now that the working step stopped (or
        the run reached a gate, or finished), go back to that step instead of showing the run as failed or waiting."""
        from app.orchestrator import graph

        with session_scope() as s:
            run = s.get(Run, run_id)
            change = run.pending_change if run is not None else None
            if not change:
                return False
            run.pending_change = None
            run.status, run.error, run.pending_rerun, run.current_stage = "running", None, None, change["stage"]
        graph.discard_stopped_work(run_id)  # the stopped step starts over later: its unfinished work is undone
        questions.cancel_open(run_id)
        title = next((d.get("title") for d in run.stage_defs if d["key"] == change["stage"]), change["stage"])
        emit(run_id, "status", f"Going back to {title} for the change {change.get('by') or 'a reviewer'} asked for",
             change["stage"])
        try:
            delivery.refresh_code_settings(run_id)
            self.amend(run_id, change["stage"], change["notes"], change.get("follow") or [])
        except Exception as e:  # noqa: BLE001 - the run shows what happened instead of staying "running"
            log.exception("Applying the change to run %s failed", run_id)
            with session_scope() as s:
                run = s.get(Run, run_id)
                run.status, run.error = "failed", f"Couldn't go back to {title} for the requested change: {e}"
            emit(run_id, "error", f"Couldn't go back to {title} for the requested change: {e}", change["stage"])
        return True

    def forget(self, run_id: str) -> None:
        """Drop a deleted run's checkpoints."""
        self._saver.delete_thread(run_id)

    def shutdown(self) -> None:
        questions.shutting_down.set()  # agents waiting for an answer give up so their threads can finish
        self._pool.shutdown(wait=True, cancel_futures=True)

    def release_publish_waits(self) -> None:
        """Runs left waiting to publish their AS-IS documents to the monolith (a feature since removed) go on: their
        publish step now passes straight through."""
        with session_scope() as s:
            waiting = [r.id for r in s.query(Run).filter(Run.status == "awaiting_publish")]
        for run_id in waiting:
            emit(run_id, "status", "Publishing AS-IS documents to the monolith was removed: the run goes on")
            try:
                self.resume(run_id, {"skip": True})
            except RunBusyError:
                pass

    def recover_interrupted(self) -> None:
        """Runs left running (or waiting for an answer) by a previous API process are failed; the user can retry them
        from the UI. Runs queued for or executing on agent workers go on: a worker that stopped is noticed by the
        others (its claim expires, app/runqueue.py)."""
        if queued_runs():
            elsewhere = runqueue.runs_with_open_jobs()
        else:  # no longer queuing runs: what was queued executes nowhere
            runqueue.cancel_all("Runs are no longer queued for agent workers (STUDIO_RUN_MODE)")
            elsewhere = set()
        questions.cancel_open(exclude=elsewhere)
        with session_scope() as s:
            for run in s.query(Run).filter(Run.status.in_(["running", "awaiting_input"])):
                if run.id not in elsewhere:
                    run.status, run.error = "failed", "Interrupted by a server restart. Retry to resume."


runner: Runner | None = None


def get_runner() -> Runner:
    global runner
    if runner is None:
        runner = Runner()
    return runner


def use_runner(r: Runner) -> None:
    """This process's runner (an agent worker's, app/worker.py)."""
    global runner
    runner = r
