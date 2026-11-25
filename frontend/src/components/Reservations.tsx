import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api, type RunDetail, type WaitingOn } from "../lib/api";
import { useIsAdmin } from "../lib/hooks";

/** What the run's next step that changes code waits for: files another run holds, or a code graph behind main. */
export function WaitingNote({ waiting }: { waiting?: WaitingOn | null }) {
  if (!waiting) return null;
  return (
    <div role="status" className="rounded-lg border border-warn/40 bg-warn/10 p-3 text-sm">
      <p className="font-medium text-warn">Waiting before its next step changes code</p>
      <p className="mt-1">{waiting.reason}.</p>
      {waiting.runs.length > 0 && (
        <p className="mt-1">
          Held by{" "}
          {waiting.runs.map((r, i) => (
            <span key={r.id}>
              {i > 0 && ", "}
              <Link className="text-accent hover:underline" to={`/runs/${r.id}`}>
                {r.domain}/{r.operation}
              </Link>
            </span>
          ))}
          : {waiting.files.join(", ")}
        </p>
      )}
      <p className="mt-1 text-xs text-subtle">It tries again every minute on its own; nothing is lost meanwhile.</p>
    </div>
  );
}

/** The monolith files the run holds until its change is merged; an admin can release them. */
export function ReservedFiles({ run }: { run: RunDetail }) {
  const isAdmin = useIsAdmin();
  const queryClient = useQueryClient();
  const { data = [] } = useQuery({ queryKey: ["reservations", run.id], queryFn: ({ signal }) => api.reservations(run.id, signal) });
  const release = useMutation({
    mutationFn: () => api.releaseReservations(run.id),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["reservations", run.id] }),
  });
  if (!data.length) return null;
  return (
    <details className="rounded-lg border border-border bg-surface p-3 text-sm">
      <summary className="cursor-pointer">
        Holds {data.length} monolith file{data.length === 1 ? "" : "s"} until its change is merged
      </summary>
      <ul className="mt-2 space-y-0.5 text-xs">
        {data.map((r) => (
          <li key={r.path}>
            <span className="font-mono">{r.path}</span> <span className="text-subtle">· {r.reason}</span>
          </li>
        ))}
      </ul>
      {isAdmin && (
        <button
          type="button"
          className="mt-2 rounded-md border border-border px-2 py-1 text-xs hover:bg-muted disabled:opacity-50"
          disabled={release.isPending}
          onClick={() => window.confirm("Release these files? Runs waiting for them go on, even though this run's change isn't merged.") && release.mutate()}
        >
          Release them
        </button>
      )}
      {release.error && <p className="mt-1 text-xs text-bad">{(release.error as Error).message}</p>}
    </details>
  );
}
