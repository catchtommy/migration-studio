import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, type GraphFact, type ModuleParity as Parity } from "../lib/api";
import { useCan } from "../lib/hooks";

function where(f: GraphFact): string | null {
  const c = f.citations?.[0];
  return c ? `${c.path}:${c.start_line}` : null;
}

function Fact({ fact }: { fact: GraphFact }) {
  const at = where(fact);
  return (
    <span>
      <code>{fact.name}</code>
      {at && <span className="ml-1 text-xs text-subtle">{at}</span>}
    </span>
  );
}

/**
 * The domain's module in the monolith (the canary) beside the service that replaces it, from the code graph: their
 * endpoints paired for parity tests, what only one side has, and the switch to deprecate the module once all traffic
 * is on the service.
 */
export function ModuleParity({ domain }: { domain: string }) {
  const canManage = useCan("domains.manage");
  const queryClient = useQueryClient();
  const { data: graph } = useQuery({ queryKey: ["codeGraph"], queryFn: api.codeGraph });
  const enabled = !!graph && graph.provider !== "none";
  const { data, error, isLoading } = useQuery({ queryKey: ["moduleParity", domain], queryFn: () => api.moduleParity(domain), enabled });
  const setState = useMutation({
    mutationFn: (state: "active" | "deprecated") => api.setModuleState(domain, state),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["moduleParity", domain] }),
  });

  if (graph && !enabled) {
    return <p className="text-sm text-subtle">Connect a code graph (Project settings → Code graph) to compare the domain's module with its service.</p>;
  }
  if (isLoading || !graph) return <p className="text-sm text-subtle">Loading…</p>;
  if (error) return <p className="text-sm text-bad">{(error as Error).message}</p>;
  if (!data) return null;
  return <ParityView parity={data} canManage={canManage} busy={setState.isPending} onState={(s) => setState.mutate(s)} failure={setState.error as Error | null} />;
}

export function ParityView({
  parity,
  canManage,
  busy,
  onState,
  failure,
}: {
  parity: Parity;
  canManage: boolean;
  busy: boolean;
  onState: (state: "active" | "deprecated") => void;
  failure?: Error | null;
}) {
  const deprecated = parity.module_state === "deprecated";
  return (
    <div className="space-y-5 text-sm">
      {!parity.available && <p className="text-subtle">{parity.message}</p>}
      <section className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-border bg-surface p-3">
        <p>
          The module in the monolith is{" "}
          {deprecated ? (
            <strong className="text-warn">deprecated</strong>
          ) : (
            <strong>active</strong>
          )}
          {deprecated
            ? ": all traffic is on the service; the module's code is shown as code to delete and no longer offered for reuse."
            : ": it serves the canary share of the traffic beside the service."}
        </p>
        {canManage && (
          <button
            type="button"
            disabled={busy}
            className="rounded-md border border-border px-3 py-1 text-sm hover:bg-muted disabled:opacity-50"
            onClick={() =>
              deprecated
                ? onState("active")
                : window.confirm("Deprecate the module? Do this once 100% of the traffic goes to the service.") && onState("deprecated")
            }
          >
            {deprecated ? "Make the module active again" : "Deprecate the module"}
          </button>
        )}
        {failure && <p className="w-full text-bad">{failure.message}</p>}
      </section>

      <section>
        <h3 className="font-semibold">Endpoints in both ({parity.pairs.length})</h3>
        <p className="text-xs text-subtle">What the parity tests compare and the canary switch routes between.</p>
        {parity.pairs.length === 0 ? (
          <p className="mt-2 text-subtle">None yet.</p>
        ) : (
          <table className="mt-2 w-full text-left">
            <thead className="text-xs text-subtle">
              <tr>
                <th className="py-1 pr-3 font-normal">Route</th>
                <th className="py-1 pr-3 font-normal">Module</th>
                <th className="py-1 font-normal">Service</th>
              </tr>
            </thead>
            <tbody>
              {parity.pairs.map((p) => (
                <tr key={p.route} className="border-t border-border align-top">
                  <td className="py-1 pr-3 font-mono text-xs">{p.route}</td>
                  <td className="py-1 pr-3">
                    <Fact fact={p.module} />
                  </td>
                  <td className="py-1">
                    <Fact fact={p.service} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>

      {[
        { title: "Only in the module", hint: "The service doesn't have these yet.", facts: parity.module_only },
        { title: "Only in the service", hint: "New in the service: nothing in the module to compare them with.", facts: parity.service_only },
      ].map((group) =>
        group.facts.length ? (
          <section key={group.title}>
            <h3 className="font-semibold">
              {group.title} ({group.facts.length})
            </h3>
            <p className="text-xs text-subtle">{group.hint}</p>
            <ul className="mt-1 space-y-0.5">
              {group.facts.map((f) => (
                <li key={f.name}>
                  <Fact fact={f} />
                </li>
              ))}
            </ul>
          </section>
        ) : null,
      )}
    </div>
  );
}
