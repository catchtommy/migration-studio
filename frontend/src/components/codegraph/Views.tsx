import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link, useSearchParams } from "react-router-dom";
import { api, type DomainMap, type FeatureTrace, type GraphDiff, type GraphDiffFile, type TraceEntry } from "../../lib/api";
import { citation, flowDiagram, LIFECYCLE } from "../../lib/codeGraph";
import { useDomains } from "../../lib/hooks";
import { MermaidDiagram } from "../MermaidDiagram";
import { GraphCanvas } from "./GraphCanvas";
import { LifecycleBadge } from "./Explorer";

const select = "rounded-md border border-border bg-surface px-2 py-1.5 text-sm";

/** A domain and one of its features, kept in the page's URL (?domain=&feature=) so a view can be linked. */
export function useFeatureChoice() {
  const [params, setParams] = useSearchParams();
  const domain = params.get("domain") ?? "";
  const feature = params.get("feature") ?? "";
  const choose = (d: string, f: string) => {
    const next = new URLSearchParams(params);
    if (d) next.set("domain", d);
    else next.delete("domain");
    if (f) next.set("feature", f);
    else next.delete("feature");
    setParams(next, { replace: true });
  };
  return { domain, feature, choose };
}

export function FeaturePicker({ domain, feature, onChange }: { domain: string; feature: string; onChange: (d: string, f: string) => void }) {
  const { data: domains = [] } = useDomains();
  const { data: features = [] } = useQuery({ queryKey: ["features", domain], queryFn: () => api.features(domain), enabled: !!domain });
  return (
    <div className="flex flex-wrap gap-2">
      <select aria-label="Domain" className={select} value={domain} onChange={(e) => onChange(e.target.value, "")}>
        <option value="">Domain…</option>
        {domains
          .filter((d) => !d.key.startsWith("_"))
          .map((d) => (
            <option key={d.key} value={d.key}>
              {d.name}
            </option>
          ))}
      </select>
      <select aria-label="Feature" className={select} value={feature} disabled={!domain} onChange={(e) => onChange(domain, e.target.value)}>
        <option value="">Feature…</option>
        {features.map((f) => (
          <option key={f.key} value={f.key}>
            {f.name || f.key}
          </option>
        ))}
      </select>
    </div>
  );
}

/** A feature's code from its entry points down to the SQL and tables, as a diagram and as a cited list. */
export function FeatureFlow() {
  const { domain, feature, choose } = useFeatureChoice();
  const { data, error, isFetching } = useQuery({ queryKey: ["graphFlow", domain, feature], queryFn: () => api.graphFlow(domain, feature), enabled: !!domain && !!feature });
  const diagram = data?.available ? flowDiagram(data) : null;
  return (
    <div className="space-y-4">
      <FeaturePicker domain={domain} feature={feature} onChange={choose} />
      {isFetching && <p className="text-sm text-subtle">Loading…</p>}
      {error && <p className="text-sm text-bad">{(error as Error).message}</p>}
      {data && !data.available && <p className="text-sm text-subtle">{data.message}</p>}
      {data?.available && diagram && (
        <>
          {data.message && <p className="text-xs text-subtle">{data.message}</p>}
          <MermaidDiagram code={diagram.code} />
          {diagram.cut > 0 && <p className="text-xs text-subtle">{diagram.cut} more nodes are in the list below and in the Explorer.</p>}
          <table className="w-full text-left text-sm">
            <thead className="text-xs text-subtle">
              <tr>
                <th className="py-1 pr-3 font-normal">Step</th>
                <th className="py-1 pr-3 font-normal">Code</th>
                <th className="py-1 pr-3 font-normal">Where</th>
                <th className="py-1 font-normal" />
              </tr>
            </thead>
            <tbody>
              {[...data.nodes]
                .sort((a, b) => (a.depth ?? 0) - (b.depth ?? 0))
                .map((n) => (
                  <tr key={n.ref} className="border-t border-border align-top">
                    <td className="py-1 pr-3 text-xs text-subtle">{n.depth ?? ""}</td>
                    <td className="py-1 pr-3">
                      <span className="text-xs text-subtle">{n.kind} </span>
                      <code className="break-all">{n.name}</code>
                    </td>
                    <td className="py-1 pr-3 text-xs text-subtle">{citation(n)}</td>
                    <td className="py-1">
                      <Link className="text-xs text-accent hover:underline" to={`/code-graph?tab=explorer&node=${encodeURIComponent(n.ref)}`}>
                        Explore
                      </Link>
                    </td>
                  </tr>
                ))}
            </tbody>
          </table>
        </>
      )}
    </div>
  );
}

function Entries({ entries }: { entries: TraceEntry[] }) {
  if (!entries.length) return <span className="text-subtle">—</span>;
  return (
    <ul className="space-y-0.5">
      {entries.map((e) => {
        const node = e.nodes?.[0];
        return (
          <li key={e.name}>
            {node ? (
              <Link className="font-mono text-xs text-accent hover:underline" to={`/code-graph?tab=explorer&node=${encodeURIComponent(node.ref)}`} title={citation(node) ?? undefined}>
                {e.name}
              </Link>
            ) : e.pending ? (
              <span className="font-mono text-xs text-subtle" title="This run's code, not merged yet: the code graph has it once it is merged and synced">
                {e.name} <span className="font-sans">(not merged yet)</span>
              </span>
            ) : (
              <span className={`font-mono text-xs ${e.nodes ? "text-bad" : ""}`} title={e.nodes ? "Not found in the code graph" : undefined}>
                {e.name}
              </span>
            )}
          </li>
        );
      })}
    </ul>
  );
}

/** Each requirement, rule and message of the feature, from the legacy code that does it to the tests that prove it. */
export function TraceView() {
  const { domain, feature, choose } = useFeatureChoice();
  const { data, error, isFetching } = useQuery({ queryKey: ["graphTrace", domain, feature], queryFn: () => api.graphTrace(domain, feature), enabled: !!domain && !!feature });
  return (
    <div className="space-y-4">
      <FeaturePicker domain={domain} feature={feature} onChange={choose} />
      {isFetching && <p className="text-sm text-subtle">Loading…</p>}
      {error && <p className="text-sm text-bad">{(error as Error).message}</p>}
      {data && <TraceTable trace={data} />}
    </div>
  );
}

export function TraceTable({ trace }: { trace: FeatureTrace }) {
  if (!trace.available) return <p className="text-sm text-subtle">{trace.message}</p>;
  const gaps = trace.items.filter((i) => i.gaps.length).length;
  // Monolith integration maps the messages back to the monolith's calls: shown once that step has run
  const integration = (trace.ran ?? []).includes("integration") || trace.items.some((i) => i.integration.length);
  return (
    <div className="space-y-2">
      <p className="text-sm">
        {trace.items.length} ids · {gaps ? <span className="text-warn">{gaps} with gaps</span> : <span className="text-ok">no gaps</span>}
        {!!trace.pending && <span className="text-subtle"> · {trace.pending} names of this run's code not merged yet (linked once merged and synced)</span>}
        {trace.run_id && (
          <>
            {" · from "}
            <Link className="text-accent hover:underline" to={`/runs/${trace.run_id}`}>
              its latest run
            </Link>
          </>
        )}
      </p>
      {trace.message && <p className="text-xs text-subtle">{trace.message}</p>}
      <div className="overflow-x-auto">
        <table className="w-full min-w-[56rem] text-left text-sm">
          <thead className="text-xs text-subtle">
            <tr>
              <th className="py-1 pr-3 font-normal">Id</th>
              <th className="py-1 pr-3 font-normal">Legacy code</th>
              <th className="py-1 pr-3 font-normal">Module</th>
              <th className="py-1 pr-3 font-normal">Service</th>
              <th className="py-1 pr-3 font-normal">Tests</th>
              {integration && <th className="py-1 pr-3 font-normal">Integration</th>}
              <th className="py-1 font-normal">Gaps</th>
            </tr>
          </thead>
          <tbody>
            {trace.items.map((i) => (
              <tr key={i.id} className={`border-t border-border align-top ${i.gaps.length ? "bg-warn/5" : ""}`}>
                <td className="max-w-[16rem] py-1.5 pr-3">
                  <span className="font-mono text-xs font-semibold">{i.id}</span>
                  {i.enforced_in === "ui" && <span className="ml-1 text-xs text-subtle">(UI)</span>}
                  <p className="text-xs">{i.text}</p>
                  {i.scenarios.length > 0 && <p className="text-xs text-subtle">{i.scenarios.join(", ")}</p>}
                </td>
                <td className="py-1.5 pr-3">
                  <Entries entries={i.legacy} />
                </td>
                <td className="py-1.5 pr-3">
                  <Entries entries={i.module} />
                </td>
                <td className="py-1.5 pr-3">
                  <Entries entries={i.service} />
                </td>
                <td className="py-1.5 pr-3">
                  <Entries entries={i.tests} />
                </td>
                {integration && (
                  <td className="py-1.5 pr-3">
                    <Entries entries={i.integration} />
                  </td>
                )}
                <td className="py-1.5 text-xs text-warn">
                  {i.gaps.map((g) => (
                    <p key={g}>{g}</p>
                  ))}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

/** The domains with how far each has moved (legacy, module, service), the calls between them and the tables they share. */
export function DomainMapView() {
  const { data, error, isLoading } = useQuery({ queryKey: ["graphDomainMap"], queryFn: api.graphDomainMap });
  if (isLoading) return <p className="text-sm text-subtle">Loading…</p>;
  if (error) return <p className="text-sm text-bad">{(error as Error).message}</p>;
  if (!data) return null;
  return <DomainMapBody map={data} />;
}

export function DomainMapBody({ map }: { map: DomainMap }) {
  if (!map.available) return <p className="text-sm text-subtle">{map.message}</p>;
  const stage = (c: DomainMap["domains"][number]["classes"]) =>
    (c.service ?? 0) > 0 && (c.deprecated ?? 0) > 0 ? "deprecated" : (c.service ?? 0) > 0 ? "service" : (c.module ?? 0) > 0 ? "module" : "legacy";
  const total = (l: DomainMap["links"][number]) => l.calls + (l.http_calls ?? 0);
  const most = Math.max(1, ...map.links.map(total));
  return (
    <div className="space-y-4">
      <GraphCanvas
        layout="circle"
        height={420}
        nodes={map.domains.map((d) => ({ id: d.key, label: d.key, lifecycle: stage(d.classes), size: 24 + Math.min(40, Math.sqrt((d.classes.legacy ?? 0) + (d.classes.module ?? 0)) * 3) }))}
        edges={map.links.map((l) => ({
          id: `${l.from}>${l.to}`,
          source: l.from,
          target: l.to,
          label: l.http_calls ? `${l.calls} + ${l.http_calls} over HTTP` : String(l.calls),
          width: 1 + (4 * total(l)) / most,
        }))}
      />
      <table className="w-full text-left text-sm">
        <thead className="text-xs text-subtle">
          <tr>
            <th className="py-1 pr-3 font-normal">Domain</th>
            {(["legacy", "module", "deprecated", "service"] as const).map((k) => (
              <th key={k} className="py-1 pr-3 font-normal">
                {LIFECYCLE[k].label}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {map.domains.map((d) => (
            <tr key={d.key} className="border-t border-border">
              <td className="py-1 pr-3">
                <Link className="text-accent hover:underline" to={`/domains/${d.key}?tab=module`}>
                  {d.key}
                </Link>
              </td>
              {(["legacy", "module", "deprecated", "service"] as const).map((k) => (
                <td key={k} className="py-1 pr-3 tabular-nums">
                  {d.classes[k] ?? 0}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
      <p className="text-xs text-subtle">Classes in the monolith (legacy, carved into the module, deprecated); endpoints of the service.</p>
      {map.tables.length > 0 && (
        <section>
          <h3 className="text-sm font-semibold">Tables several domains use ({map.tables.length})</h3>
          <ul className="mt-1 text-sm">
            {map.tables.map((t) => (
              <li key={t.table}>
                <code>{t.table}</code> <span className="text-subtle">· {t.domains.join(", ")}</span>
              </li>
            ))}
          </ul>
        </section>
      )}
    </div>
  );
}

/** What changed between two indexed commits of a repository (what carving out a module moved, what a merge brought). */
export function ChangesView() {
  const { data: graph } = useQuery({ queryKey: ["codeGraph"], queryFn: api.codeGraph });
  const repos = graph?.status?.repos ?? [];
  const [chosen, setRepo] = useState("");
  const repo = chosen || repos.find((r) => r.role === "monolith")?.repo_id || repos[0]?.repo_id || "";
  const [a, setA] = useState("");
  const [b, setB] = useState("");
  const [asked, setAsked] = useState<[string, string, string] | null>(null);
  const { data, error, isFetching } = useQuery({ queryKey: ["graphDiff", asked], queryFn: () => api.graphDiff(...asked!), enabled: !!asked });
  return (
    <div className="space-y-4">
      <form
        className="flex flex-wrap gap-2"
        onSubmit={(e) => {
          e.preventDefault();
          setAsked([repo, a.trim(), b.trim() || (repos.find((r) => r.repo_id === repo)?.synced_sha ?? "")]);
        }}
      >
        <select aria-label="Repository" className={select} value={repo} onChange={(e) => setRepo(e.target.value)}>
          {repos.map((r) => (
            <option key={r.repo_id} value={r.repo_id}>
              {r.repo_id}
            </option>
          ))}
        </select>
        <input aria-label="From commit" className={`${select} font-mono`} placeholder="from commit (e.g. the baseline)" value={a} onChange={(e) => setA(e.target.value)} />
        <input aria-label="To commit" className={`${select} font-mono`} placeholder="to commit (default: latest synced)" value={b} onChange={(e) => setB(e.target.value)} />
        <button type="submit" disabled={!a.trim()} className="rounded-md border border-border px-3 py-1 text-sm hover:bg-muted disabled:opacity-50">
          Compare
        </button>
      </form>
      {isFetching && <p className="text-sm text-subtle">Loading…</p>}
      {error && <p className="text-sm text-bad">{(error as Error).message}</p>}
      {data && <DiffBody diff={data} />}
    </div>
  );
}

export function DiffBody({ diff }: { diff: GraphDiff }) {
  if (!diff.available) return <p className="text-sm text-subtle">{diff.message}</p>;
  const group = (title: string, files: GraphDiffFile[], tone: string) =>
    files.length > 0 && (
      <section key={title}>
        <h3 className={`text-sm font-semibold ${tone}`}>
          {title} ({files.length})
        </h3>
        <ul className="mt-1 space-y-0.5 text-sm">
          {files.map((f) => (
            <li key={f.path} className="flex flex-wrap items-center gap-2">
              <code className="break-all text-xs">{f.path}</code>
              <LifecycleBadge lifecycle={f.lifecycle} />
              {f.types.length > 0 && <span className="text-xs text-subtle">{f.types.join(", ")}</span>}
            </li>
          ))}
        </ul>
      </section>
    );
  return (
    <div className="space-y-3">
      <p className="text-xs text-subtle">
        {diff.repo}: {diff.sha_a.slice(0, 10)} → {diff.sha_b.slice(0, 10)}
      </p>
      {group("Added", diff.added, "text-ok")}
      {group("Changed", diff.changed, "")}
      {group("Removed", diff.removed, "text-bad")}
      {!diff.added.length && !diff.changed.length && !diff.removed.length && <p className="text-sm text-subtle">No files changed.</p>}
    </div>
  );
}
