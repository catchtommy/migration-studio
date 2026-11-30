import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, type CodeGraphCheck, type CodeGraphRepo, type CodeGraphState } from "../../lib/api";
import { useCan } from "../../lib/hooks";
import { Link } from "react-router-dom";

const button = "rounded-md border border-border px-2 py-1 text-xs hover:bg-muted disabled:opacity-50";
const BUSY = new Set(["cloning", "syncing"]);
const WATCH_MS = 90_000; // after a Sync now, the status is refreshed this long (the sync runs in the background)

function CheckResult({ check }: { check: CodeGraphCheck }) {
  const ok = check.reachable && check.token_accepted !== false && !check.message;
  return (
    <p className={`text-xs ${ok ? "text-ok" : "text-bad"}`}>
      {check.reachable ? `Reachable${check.milliseconds != null ? ` in ${check.milliseconds} ms` : ""}` : "Not reachable"}
      {check.token_accepted === true && " · token accepted"}
      {check.contract_version && ` · contract ${check.contract_version}`}
      {check.message && ` · ${check.message}`}
    </p>
  );
}

function Coverage({ repoId }: { repoId: string }) {
  const { data, error, isFetching } = useQuery({ queryKey: ["codeGraphCoverage", repoId], queryFn: () => api.codeGraphCoverage(repoId), staleTime: 60_000 });
  if (isFetching && !data) return <p className="text-xs text-subtle">Working out the figures (once per commit; a large repository takes a while)…</p>;
  if (error) return <p className="text-xs text-bad">{(error as Error).message}</p>;
  if (!data) return null;
  if (!data.available) return <p className="text-xs text-subtle">{data.message}</p>;
  return (
    <div className="space-y-2 rounded-md bg-muted/50 p-2 text-xs">
      {data.sha && <p className="text-subtle">At {data.sha.slice(0, 10)}, numbers only:</p>}
      <dl className="grid grid-cols-[1fr_auto] gap-x-4 gap-y-0.5">
        {data.metrics.map((m) => (
          <div key={m.key} className="contents">
            <dt>{m.label}</dt>
            <dd className="text-right tabular-nums">{m.value}</dd>
          </div>
        ))}
      </dl>
      {data.not_read_yet.length > 0 && (
        <div>
          <p className="font-medium">Present but not read by the graph yet (agents search these themselves):</p>
          <ul className="list-disc pl-5">
            {data.not_read_yet.map((n) => (
              <li key={n.what}>
                {n.what}: {n.files} file(s)
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}

function RepoRow({ repo, canManage, onSync, syncing }: { repo: CodeGraphRepo; canManage: boolean; onSync: () => void; syncing: boolean }) {
  const [showCoverage, setShowCoverage] = useState(false);
  const busy = BUSY.has(repo.status) || syncing;
  return (
    <li className="space-y-1">
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
        <span className="font-medium">{repo.repo_id}</span>
        <span className="text-subtle">
          ({repo.role}
          {repo.domain ? `, ${repo.domain}` : ""})
        </span>
        : {repo.synced_sha ? <code>{repo.synced_sha.slice(0, 10)}</code> : "not indexed yet"}
        <span className={repo.status === "failed" ? "text-bad" : "text-subtle"}>· {repo.status}</span>
        {canManage && (
          <span className="ml-auto flex gap-1">
            <button type="button" className={button} disabled={busy} onClick={onSync} aria-label={`Sync ${repo.repo_id} now`}>
              {busy ? "Syncing…" : "Sync now"}
            </button>
            <button type="button" className={button} disabled={!repo.synced_sha} onClick={() => setShowCoverage((v) => !v)} aria-label={`Coverage of ${repo.repo_id}`}>
              {showCoverage ? "Hide coverage" : "Coverage"}
            </button>
          </span>
        )}
      </div>
      {repo.status === "failed" && repo.message && <p className="text-xs text-bad">{repo.message}</p>}
      {showCoverage && <Coverage repoId={repo.repo_id} />}
    </li>
  );
}

/** One line on how far the latest synced code has drifted from the approved domains and features. */
function DriftLine() {
  const { data } = useQuery({ queryKey: ["codeDrift"], queryFn: api.codeDrift, staleTime: 60_000 });
  if (!data?.available) return null;
  return (
    <p className={`text-xs ${data.open ? "text-warn" : "text-subtle"}`}>
      {data.open ? `${data.open} item(s) where the code no longer fits the approved domains and features: ` : "The code fits the approved domains and features. "}
      <Link className="text-accent hover:underline" to="/code-graph?tab=drift">
        Drift
      </Link>
    </p>
  );
}

/** The project's code graph: the connection, each repository's synced commit with Sync now and its coverage, and the
 * domains and features registered with it. The actions are for those who manage domains. */
export function CodeGraphStatus() {
  const queryClient = useQueryClient();
  const canManage = useCan("domains.manage");
  const [watchUntil, setWatchUntil] = useState(0);
  const [syncing, setSyncing] = useState<Set<string>>(new Set());
  const { data, error } = useQuery({
    queryKey: ["codeGraph"],
    queryFn: api.codeGraph,
    // refreshed while a repository is cloning or syncing, and for a while after a Sync now
    refetchInterval: (q) => {
      const repos = q.state.data?.status?.repos ?? [];
      return repos.some((r) => BUSY.has(r.status)) || Date.now() < watchUntil ? 3000 : false;
    },
  });
  const connect = useMutation({
    mutationFn: api.connectCodeGraph,
    onSuccess: (state: CodeGraphState) => queryClient.setQueryData(["codeGraph"], state),
  });
  const check = useMutation({ mutationFn: api.checkCodeGraph });
  const sync = useMutation({
    mutationFn: (repoId: string) => api.syncCodeGraphRepo(repoId),
    onMutate: (repoId) => setSyncing((s) => new Set(s).add(repoId)),
    onSettled: (_d, _e, repoId) => {
      setWatchUntil(Date.now() + WATCH_MS);
      setTimeout(() => setSyncing((s) => { const next = new Set(s); next.delete(repoId); return next; }), 3000);
      queryClient.invalidateQueries({ queryKey: ["codeGraph"] });
      queryClient.invalidateQueries({ queryKey: ["codeGraphCoverage", repoId] });
    },
  });

  if (error) return <p className="text-sm text-bad">{(error as Error).message}</p>;
  if (!data) return <p className="text-sm text-subtle">Loading the code graph…</p>;
  const report = data.anchors?.report;
  const unresolved = report?.unresolved ?? [];
  return (
    <div className="space-y-4 rounded-md border border-border p-3 text-sm">
      <section className="space-y-1">
        <div className="flex flex-wrap items-center gap-2">
          <h3 className="font-semibold">Connection</h3>
          <span className="text-xs text-subtle">
            {data.provider}
            {data.url ? ` · ${data.url}` : ""}
            {data.status?.contract_version ? ` · contract ${data.status.contract_version}` : ""}
          </span>
          {canManage && (
            <button type="button" className={`${button} ml-auto`} disabled={check.isPending} onClick={() => check.mutate()}>
              {check.isPending ? "Testing…" : "Test connection"}
            </button>
          )}
        </div>
        {check.data && <CheckResult check={check.data} />}
        {check.error && <p className="text-xs text-bad">{(check.error as Error).message}</p>}
        {data.status && !data.status.available && <p className="text-bad">The code graph didn't answer: {data.status.message}</p>}
      </section>

      <section className="space-y-1">
        <h3 className="font-semibold">Repositories</h3>
        {data.status?.repos.length ? (
          <ul className="space-y-2">
            {data.status.repos.map((r) => (
              <RepoRow key={r.repo_id} repo={r} canManage={canManage} syncing={syncing.has(r.repo_id)} onSync={() => sync.mutate(r.repo_id)} />
            ))}
          </ul>
        ) : (
          data.status?.available && (
            <p className="text-subtle">No repository is indexed in the code graph yet: registering the domains and features below registers the monolith and the services too.</p>
          )
        )}
        {sync.error && <p className="text-xs text-bad">{(sync.error as Error).message}</p>}
        {data.status?.repos.some((r) => r.role === "monolith" && r.synced_sha) && <DriftLine />}
      </section>

      <section className="space-y-1">
        <h3 className="font-semibold">Domains and features</h3>
        {report ? (
          <p>
            {report.registered} domain and feature anchor(s) registered
            {unresolved.length ? `; ${unresolved.length} matched no code:` : ", all matched the code."}
          </p>
        ) : (
          <p className="text-subtle">The domains and features haven't been registered with the code graph yet.</p>
        )}
        {unresolved.length > 0 && (
          <ul className="mt-1 max-h-48 list-disc space-y-0.5 overflow-auto pl-5 text-subtle">
            {unresolved.map((u, i) => (
              <li key={i}>
                {u.feature ? `${u.feature.domain} / ${u.feature.key}` : u.domain}: <code>{u.value}</code> ({u.reason})
              </li>
            ))}
          </ul>
        )}
        {data.anchors?.error && <p className="mt-1 text-bad">Last registration failed: {data.anchors.error}</p>}
        {canManage && (
          <div className="flex items-center gap-3 pt-1">
            <button type="button" onClick={() => connect.mutate()} disabled={connect.isPending} className="rounded-md border border-border px-3 py-1.5 text-sm hover:bg-muted disabled:opacity-50">
              {connect.isPending ? "Registering…" : "Register domains and features now"}
            </button>
            <span className="text-xs text-subtle">Also registers the monolith and each domain's service repositories.</span>
            {connect.error && <span className="text-bad">{(connect.error as Error).message}</span>}
          </div>
        )}
      </section>
    </div>
  );
}
