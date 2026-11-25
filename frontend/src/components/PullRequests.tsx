import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, type PullRequestCheck, type RunDetail, type RunPullRequest } from "../lib/api";
import { useCan } from "../lib/hooks";

const PLATFORM: Record<string, { name: string; kind: string; mark: string }> = {
  gitlab: { name: "GitLab", kind: "Merge request", mark: "!" },
  azure_devops: { name: "Azure DevOps", kind: "Pull request", mark: "#" },
};

const SUMMARY: Record<RunPullRequest["summary"], { label: string; style: string }> = {
  passed: { label: "Checks passed", style: "bg-ok/15 text-ok" },
  failed: { label: "Checks failed", style: "bg-bad/15 text-bad" },
  running: { label: "Checks running", style: "bg-accent/15 text-accent" },
  none: { label: "No checks yet", style: "bg-muted text-subtle" },
};

const CHECK: Record<PullRequestCheck["state"], string> = {
  passed: "text-ok",
  failed: "text-bad",
  cancelled: "text-bad",
  running: "text-accent",
  pending: "text-subtle",
  skipped: "text-subtle",
};

/** Whether the run pushed to a repository where a pull request was opened (or couldn't be). */
export function hasPullRequests(run: RunDetail): boolean {
  return Object.values(run.delivery?.repos ?? {}).some((r) => r.pull_request || r.pull_request_error);
}

/**
 * The run's draft merge/pull requests on GitLab and Azure DevOps, with the checks their pipelines report (build,
 * module boundaries, acceptance and parity tests, switch coverage). Shown at the gates that review built code, so
 * the reviewer decides with them in view.
 */
export function PullRequests({ run, atGate }: { run: RunDetail; atGate?: boolean }) {
  const canOpen = useCan("runs.approve");
  const queryClient = useQueryClient();
  const { data = [], isFetching, refetch, error } = useQuery({
    queryKey: ["pullRequests", run.id],
    queryFn: ({ signal }) => api.pullRequests(run.id, signal),
    refetchInterval: (q) => ((q.state.data ?? []).some((p) => p.summary === "running") ? 30_000 : false),
  });
  const reopen = useMutation({
    mutationFn: (repo: string) => api.openPullRequest(run.id, repo),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["pullRequests", run.id] });
      queryClient.invalidateQueries({ queryKey: ["run", run.id] });
    },
  });
  if (!hasPullRequests(run)) return null;

  return (
    <section className="rounded-lg border border-border bg-surface p-4" aria-label="Pull requests">
      <div className="flex items-center justify-between gap-3">
        <h2 className="text-sm font-semibold">
          Pull requests{atGate && <span className="font-normal text-subtle"> · what the pipelines say about the code under review</span>}
        </h2>
        <button type="button" className="text-xs text-accent hover:underline disabled:opacity-50" disabled={isFetching} onClick={() => refetch()}>
          {isFetching ? "Checking…" : "Check again"}
        </button>
      </div>
      {error && <p className="mt-2 text-sm text-bad">{(error as Error).message}</p>}
      <ul className="mt-3 space-y-3">
        {data.map((p) => (
          <li key={p.repo} className="text-sm">
            <PullRequestRow pr={p} canOpen={canOpen} opening={reopen.isPending && reopen.variables === p.repo} onOpen={() => reopen.mutate(p.repo)} />
          </li>
        ))}
      </ul>
      {reopen.error && <p className="mt-2 text-sm text-bad">{(reopen.error as Error).message}</p>}
    </section>
  );
}

export function PullRequestRow({ pr, canOpen, opening, onOpen }: { pr: RunPullRequest; canOpen: boolean; opening: boolean; onOpen: () => void }) {
  const request = pr.pull_request;
  const platform = request ? PLATFORM[request.platform] : undefined;
  return (
    <div>
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-medium">{pr.name}</span>
        {request && platform && (
          <>
            <a className="text-accent hover:underline" href={request.url} target="_blank" rel="noreferrer">
              {platform.kind} {platform.mark}
              {request.id}
            </a>
            <span className="text-xs text-subtle">
              {request.source_branch} → {request.target_branch} · {request.state === "merged" ? `merged${request.merge_sha ? ` as ${request.merge_sha.slice(0, 10)}` : ""}` : request.state === "closed" ? "closed" : request.draft ? "draft" : "open"}
            </span>
            <span className={`rounded-full px-2 py-0.5 text-xs font-medium ${SUMMARY[pr.summary].style}`}>{SUMMARY[pr.summary].label}</span>
          </>
        )}
      </div>
      {pr.error && (
        <p className="mt-1 text-xs text-warn">
          {pr.error}
          {!request && canOpen && (
            <button type="button" className="ml-2 text-accent hover:underline disabled:opacity-50" disabled={opening} onClick={onOpen}>
              {opening ? "Opening…" : "Open it now"}
            </button>
          )}
        </p>
      )}
      {pr.checks.length > 0 && (
        <ul className="mt-1 grid gap-x-4 gap-y-0.5 pl-1 text-xs sm:grid-cols-2">
          {pr.checks.map((c) => (
            <li key={c.name} className="flex min-w-0 items-baseline gap-1.5">
              <span className={`font-medium ${CHECK[c.state]}`}>{c.state}</span>
              {c.url ? (
                <a className="truncate hover:underline" href={c.url} target="_blank" rel="noreferrer">
                  {c.name}
                </a>
              ) : (
                <span className="truncate">{c.name}</span>
              )}
              {c.description && <span className="truncate text-subtle">({c.description})</span>}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
