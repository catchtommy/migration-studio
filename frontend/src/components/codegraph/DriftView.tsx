import type { ReactNode } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api, type CodeDrift } from "../../lib/api";
import { useCan } from "../../lib/hooks";

const button = "rounded-md border border-border px-2 py-0.5 text-xs hover:bg-muted disabled:opacity-50";

type Row = { key: string; what: ReactNode; fix: ReactNode };

function Group({ title, hint, rows, canManage, onKnown, busy }: {
  title: string; hint: string; rows: Row[]; canManage: boolean; onKnown: (keys: string[]) => void; busy: boolean;
}) {
  if (!rows.length) return null;
  return (
    <section className="space-y-1.5 rounded-lg border border-border p-3 text-sm">
      <div className="flex flex-wrap items-baseline gap-2">
        <h3 className="font-semibold">
          {title} ({rows.length})
        </h3>
        {canManage && rows.length > 1 && (
          <button type="button" className={`${button} ml-auto`} disabled={busy} onClick={() => onKnown(rows.map((r) => r.key))}>
            Mark all as known
          </button>
        )}
      </div>
      <p className="text-xs text-subtle">{hint}</p>
      <ul className="max-h-80 space-y-1 overflow-y-auto">
        {rows.map((r) => (
          <li key={r.key} className="flex flex-wrap items-center gap-x-3 gap-y-0.5 border-t border-border pt-1 first:border-t-0 first:pt-0">
            <span className="min-w-0 break-all">{r.what}</span>
            <span className="ml-auto flex items-center gap-2 text-xs">
              {r.fix}
              {canManage && (
                <button type="button" className={button} disabled={busy} onClick={() => onKnown([r.key])} aria-label={`Mark ${r.key} as known`}>
                  Known
                </button>
              )}
            </span>
          </li>
        ))}
      </ul>
    </section>
  );
}

const link = "text-accent hover:underline";

export function DriftBody({ drift, canManage, busy, onKnown, onReset }: {
  drift: CodeDrift; canManage: boolean; busy: boolean; onKnown: (keys: string[]) => void; onReset: () => void;
}) {
  if (!drift.available) return <p className="text-sm text-subtle">{drift.message}</p>;
  const open = drift.open ?? 0;
  return (
    <div className="space-y-4">
      <p className="text-sm">
        {open ? <span className="text-warn">{open} item(s) to review</span> : <span className="text-ok">The code fits the approved domains and features.</span>}
        <span className="text-subtle">
          {" "}
          · at {drift.graph_sha?.slice(0, 10) ?? "the latest sync"}
          {drift.known ? ` · ${drift.known} reviewed earlier, hidden` : ""}
        </span>
        {canManage && !!drift.known && (
          <button type="button" className={`${button} ml-2`} disabled={busy} onClick={onReset}>
            Show reviewed again
          </button>
        )}
      </p>
      <p className="text-xs text-subtle">
        Measured on every sync against the domains and features approved in discovery. Nothing changes by itself: fix an item where it links to, or mark it as
        known (shared code, out of scope, accepted) so only what a later merge brings shows here.
      </p>
      <Group
        title="Feature entry points that match no code"
        hint="Renamed or removed since the feature was listed: its analysis would find nothing to start from."
        canManage={canManage}
        busy={busy}
        onKnown={onKnown}
        rows={drift.broken_entry_points.map((i) => ({
          key: i.key,
          what: (
            <>
              <code className="text-xs">{i.value}</code> <span className="text-xs text-subtle">in {i.domain} / {i.feature}</span>
            </>
          ),
          fix: (
            <Link className={link} to={`/domains/${i.domain}/features/${i.feature}`}>
              Edit the feature
            </Link>
          ),
        }))}
      />
      <Group
        title="Entry points no feature covers"
        hint="URLs, scheduled jobs and listeners in a domain's code that none of its features names: new since the list, or missed."
        canManage={canManage}
        busy={busy}
        onKnown={onKnown}
        rows={drift.uncovered_entry_points.map((i) => ({
          key: i.key,
          what: (
            <>
              <code className="text-xs">{i.name}</code> <span className="text-xs text-subtle">→ {i.handler} · {i.domain}</span>
            </>
          ),
          fix: (
            <Link className={link} to={`/domains/${i.domain}?tab=features`}>
              List the features again
            </Link>
          ),
        }))}
      />
      <Group
        title="Tables the code writes that no domain owns"
        hint="A new table, or one discovery left out: give it an owner, or mark it as shared."
        canManage={canManage}
        busy={busy}
        onKnown={onKnown}
        rows={drift.unowned_tables.map((i) => ({
          key: i.key,
          what: (
            <>
              <code className="text-xs">{i.table}</code>
              {i.written_by.length > 0 && <span className="text-xs text-subtle"> written by {i.written_by.join(", ")}</span>}
            </>
          ),
          fix: (
            <Link className={link} to={i.written_by[0] ? `/domains/${i.written_by[0]}?tab=boundary` : "/domains"}>
              Assign
            </Link>
          ),
        }))}
      />
      <Group
        title="Packages no domain owns"
        hint="Code no domain's packages or module folders cover: new code, or shared code to mark as known."
        canManage={canManage}
        busy={busy}
        onKnown={onKnown}
        rows={drift.unowned_packages.map((i) => ({
          key: i.key,
          what: (
            <>
              <code className="text-xs">{i.package}</code> <span className="text-xs text-subtle">{i.classes} class(es)</span>
            </>
          ),
          fix: (
            <Link className={link} to="/domains">
              Assign
            </Link>
          ),
        }))}
      />
      <Group
        title="Tables another domain's code writes"
        hint="Owned by one domain, written by another's code: a dependency to plan for, or ownership to revisit."
        canManage={canManage}
        busy={busy}
        onKnown={onKnown}
        rows={drift.foreign_writes.map((i) => ({
          key: i.key,
          what: (
            <>
              <code className="text-xs">{i.table}</code> <span className="text-xs text-subtle">owned by {i.owner}, written by {i.written_by}</span>
            </>
          ),
          fix: (
            <Link className={link} to={`/domains/${i.owner}?tab=boundary`}>
              Review
            </Link>
          ),
        }))}
      />
      <Group
        title="Contract operations nothing answers"
        hint="A contract marked as provided whose operation no endpoint answers where it should be: not built yet, a different path, or a status to correct. Information to review; it stops nothing."
        canManage={canManage}
        busy={busy}
        onKnown={onKnown}
        rows={(drift.unserved_operations ?? []).map((i) => ({
          key: i.key,
          what: (
            <>
              <code className="text-xs">{i.operation}</code>{" "}
              <span className="text-xs text-subtle">
                {i.contract} · expected in the {i.expected_in === "service" ? `${i.provider} service` : "monolith"}
              </span>
            </>
          ),
          fix: (
            <Link className={link} to="/contracts">
              Review the contract
            </Link>
          ),
        }))}
      />
      <Group
        title="Calls between domains no contract covers"
        hint="Code calling another domain's endpoint over HTTP without a contract for it, or an internal API nothing answers: add the contract, or mark it as known. Information to review; it stops nothing."
        canManage={canManage}
        busy={busy}
        onKnown={onKnown}
        rows={(drift.undeclared_calls ?? []).map((i) => ({
          key: i.key,
          what: (
            <>
              <code className="text-xs">{i.call}</code>{" "}
              <span className="text-xs text-subtle">
                from {i.caller}
                {i.from_domain ? ` (${i.from_domain})` : ""}
                {i.endpoint ? ` → ${i.endpoint}${i.to_domain ? ` (${i.to_domain})` : ""}` : " → nothing answers it"}
              </span>
            </>
          ),
          fix: (
            <Link className={link} to="/contracts">
              Contracts
            </Link>
          ),
        }))}
      />
    </div>
  );
}

/** Where the latest synced code no longer fits the approved domains and features: what a merge brought that nobody
 * has reviewed. */
export function DriftView() {
  const queryClient = useQueryClient();
  const canManage = useCan("domains.manage");
  const { data, error, isLoading } = useQuery({ queryKey: ["codeDrift"], queryFn: api.codeDrift });
  const mark = useMutation({
    mutationFn: ({ keys, known }: { keys: string[]; known: boolean }) => api.markDriftKnown(keys, known),
    onSuccess: (d) => queryClient.setQueryData(["codeDrift"], d),
  });
  if (isLoading) return <p className="text-sm text-subtle">Measuring the code against the domains…</p>;
  if (error) return <p className="text-sm text-bad">{(error as Error).message}</p>;
  if (!data) return null;
  return (
    <>
      <DriftBody
        drift={data}
        canManage={canManage}
        busy={mark.isPending}
        onKnown={(keys) => mark.mutate({ keys, known: true })}
        onReset={() => mark.mutate({ keys: ["*"], known: false })}
      />
      {mark.error && <p className="mt-2 text-sm text-bad">{(mark.error as Error).message}</p>}
    </>
  );
}
