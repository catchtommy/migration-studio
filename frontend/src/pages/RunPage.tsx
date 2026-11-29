import { useEffect, useState } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api, MONOLITH, runSubject, type RunQueueState } from "../lib/api";
import { useRunEvents, useWorkflows, useCan } from "../lib/hooks";
import { ActivityLog } from "../components/ActivityLog";
import { AmendPanel } from "../components/AmendPanel";
import { ApprovalPanel } from "../components/ApprovalPanel";
import { FunctionalCoverage } from "../components/FunctionalCoverage";
import { QuestionPanel } from "../components/QuestionPanel";
import { StageDetail } from "../components/StageDetail";
import { StageTimeline } from "../components/StageTimeline";
import { CommitReview, DeliverySummary } from "../components/CommitReview";
import { BranchConfirmation } from "../components/BranchConfirmation";
import { StatusBadge } from "../components/StatusBadge";
import { DomainAvatar } from "../components/DomainAvatar";
import { WorkflowUpdate } from "../components/WorkflowUpdate";
import { DiscardRun, StartOver } from "../components/StartOver";
import { runTokens } from "../components/TokenUsage";
import { FailedRun, StopRun } from "../components/RunControls";
import { hasPullRequests, PullRequests } from "../components/PullRequests";
import { ReservedFiles, WaitingNote } from "../components/Reservations";

export function RunPage() {
  const canRetry = useCan("runs.start");
  const { runId = "" } = useParams();
  const { data: workflows = [] } = useWorkflows();
  const { data: run, error } = useQuery({ queryKey: ["run", runId], queryFn: ({ signal }) => api.run(runId, signal) });
  const events = useRunEvents(runId);
  const { data: questions = [] } = useQuery({ queryKey: ["questions", runId], queryFn: ({ signal }) => api.questions(runId, signal) });
  const openQuestion = questions.find((q) => q.status === "open");
  // A link to a document version (?step=) opens that step and keeps it, as if the user had picked it.
  const [params] = useSearchParams();
  const linkedStep = params.get("step");
  const [selected, setSelected] = useState<string | null>(linkedStep);

  // Follow the run's current stage until the user picks one themselves.
  const [pinned, setPinned] = useState(!!linkedStep);
  useEffect(() => {
    if (!pinned && run?.current_stage) setSelected(run.current_stage);
  }, [run?.current_stage, pinned]);
  useEffect(() => {
    if (linkedStep) {
      setSelected(linkedStep);
      setPinned(true);
    }
  }, [linkedStep, params]);

  if (error) return <p className="text-bad">{(error as Error).message}</p>;
  if (!run) return <p className="text-subtle">Loading…</p>;

  const stages = run.workflow_stages;
  const tokens = runTokens(run.stages);
  const workflowName = workflows.find((w) => w.key === run.workflow)?.name ?? run.workflow;

  const stage = stages.find((s) => s.key === selected);

  return (
    <div className="space-y-6">
      <div>
        <Link to="/" className="text-sm text-subtle hover:text-fg">
          ← All migrations
        </Link>
        <div className="mt-2 flex flex-wrap items-center gap-3">
          <DomainAvatar name={run.domain === MONOLITH ? "Monolith" : run.domain} domainKey={run.domain} />
          <h1 className="text-2xl font-semibold tracking-tight">
            {run.scope === "operation" ? (
              <>
                <span className="text-subtle">{run.domain} /</span> {run.operation}
              </>
            ) : (
              runSubject(run)
            )}
          </h1>
          <StatusBadge status={run.status} />
          <StopRun run={run} />
          {!run.waiting_on && <QueueNote queue={run.queue} />}
          {run.pending_change && (
            <span className="text-sm text-warn">
              Change to {run.changeable?.[run.pending_change.stage] ?? run.pending_change.stage} requested by {run.pending_change.by}: stopping the working step…
            </span>
          )}
        </div>
        <p className="mt-1 text-xs text-subtle">
          <span className="font-mono">{run.branch}</span>
          {run.repository && run.base_branch && <span className="font-mono"> ← {run.base_branch}</span>}
          {!!run.repositories?.length && <> · also in {run.repositories.map((r) => r.name).join(", ")}</>}
          {workflowName && <> · {workflowName} workflow</>}
          {run.inputs?.from_scratch && <> · listing features from scratch</>}
          {run.base_sha && (
            <>
              {" "}
              · from monolith commit <span className="font-mono">{run.base_sha.slice(0, 10)}</span>
            </>
          )}
          {run.legacy && (
            <span title="Shared by the project's runs; never changed">
              {" "}
              · reads the monolith (read-only) at <span className="font-mono">{run.legacy.sha.slice(0, 10)}</span>
            </span>
          )}
          {tokens.total > 0 && (
            <span title={`${tokens.input.toLocaleString()} input + ${tokens.output.toLocaleString()} output, every step and attempt (each step's Tokens tab has the detail)`}>
              {" "}
              · {tokens.total.toLocaleString()} AI tokens
            </span>
          )}
        </p>
        {!!run.monolith_behind && run.status !== "awaiting_commit" && !run.delivery?.repos?.monolith && (
          <p className="mt-2 rounded-md bg-warn/10 px-3 py-1.5 text-sm text-warn">
            The monolith's base branch has {run.monolith_behind} newer commit{run.monolith_behind === 1 ? "" : "s"} since this run started.{" "}
            {run.scope === "operation" ? (
              <>
                This run keeps working on the commit it started from; a new run, or <em>Start over</em>, starts from the latest.
              </>
            ) : (
              <>
                Rejecting, or re-running a step, reads the latest first. To leave this run without recording anything, use <em>Discard run</em>.
              </>
            )}
          </p>
        )}
        <WorkflowUpdate run={run} workflowName={workflowName ?? null} canUpdate={canRetry} />
        <div className="mt-2">
          <StartOver run={run} />
          <DiscardRun run={run} />
        </div>
        {run.inputs && (run.inputs.paths.length > 0 || run.inputs.notes) && (
          <details className="mt-2 text-sm">
            <summary className="cursor-pointer text-subtle hover:text-fg">{run.scope === "operation" ? "Operation inputs" : "Paths and notes"} given to the agents</summary>
            <div className="mt-2 space-y-2 rounded-md border border-border bg-surface p-3">
              {run.inputs.paths.length > 0 && (
                <ul className="font-mono text-xs">
                  {run.inputs.paths.map((p) => (
                    <li key={p}>{p}</li>
                  ))}
                </ul>
              )}
              {run.inputs.notes && <p className="whitespace-pre-wrap">{run.inputs.notes}</p>}
            </div>
          </details>
        )}
      </div>

      {run.status === "awaiting_input" && openQuestion && <QuestionPanel key={openQuestion.id} runId={run.id} question={openQuestion} stages={stages} />}

      {run.status === "awaiting_approval" && run.pending_gate && (
        <ApprovalPanel key={run.pending_gate.gate + run.stages.length} runId={run.id} gate={run.pending_gate} stages={stages} coverage={run.functional_coverage} replaceOption={run.scope === "monolith"} />
      )}

      {run.status === "running" && <WaitingNote waiting={run.waiting_on} />}
      <ReservedFiles key={`${run.status}:${run.waiting_on ? 1 : 0}`} run={run} />

      {hasPullRequests(run) && <PullRequests run={run} atGate={run.status === "awaiting_approval"} />}

      {run.status === "awaiting_branches" && run.pending_branches && <BranchConfirmation key={`${run.pending_branches.stage}:${run.pending_branches.repository.key}`} runId={run.id} pending={run.pending_branches} />}
      {run.status === "awaiting_commit" && <CommitReview run={run} />}
      {run.status === "completed" && <DeliverySummary run={run} />}
      {run.status === "completed" && run.functional_coverage && <FunctionalCoverage coverage={run.functional_coverage} gate="completed" />}

      {run.status === "changes_requested" && run.pending_rerun && <AmendPanel key={run.pending_rerun.gate + run.stages.length} run={run} />}

      {run.status === "failed" && <FailedRun key={run.stages.length} run={run} />}

      <div className="grid gap-6 lg:grid-cols-[18rem_1fr]">
        <aside className="card p-2 lg:sticky lg:top-4 lg:self-start">
          <StageTimeline
            stages={stages}
            run={run}
            selected={selected}
            onSelect={(s) => {
              setSelected(s);
              setPinned(true);
            }}
          />
        </aside>
        <main className="min-w-0">
          {stage ? (
            <StageDetail stage={stage} stages={stages} run={run} events={events} questions={questions} />
          ) : (
            <div className="space-y-3">
              <h2 className="text-lg font-semibold">Activity</h2>
              <ActivityLog events={events} />
            </div>
          )}
        </main>
      </div>
    </div>
  );
}

/** Where a run's code steps stand with the agent workers (STUDIO_RUN_MODE=db). */
export function QueueNote({ queue }: { queue?: RunQueueState | null }) {
  if (!queue) return null;
  if (queue.status === "queued" && queue.workers === 0) {
    return (
      <span role="alert" className="text-sm text-warn">
        Waiting for an agent worker, but none is running: start one with <code>python -m app.worker</code> (STUDIO_RUN_MODE=db), or{" "}
        <code>STUDIO_RUN_MODE=db ./dev.sh</code>
      </span>
    );
  }
  if (queue.status === "queued") {
    return (
      <span className="text-sm text-subtle" title="Steps that change code run on agent workers">
        Waiting for an agent worker{queue.position ? ` (${ordinal(queue.position)} in the queue)` : ""}
        {queue.attempts > 0 && " · continuing from the last finished step"}
      </span>
    );
  }
  return <span className="text-sm text-subtle">On agent worker {queue.worker}</span>;
}

function ordinal(n: number): string {
  const tens = n % 100;
  const suffix = tens >= 11 && tens <= 13 ? "th" : ({ 1: "st", 2: "nd", 3: "rd" } as Record<number, string>)[n % 10] ?? "th";
  return `${n}${suffix}`;
}
