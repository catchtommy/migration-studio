import { useEffect } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link, useSearchParams } from "react-router-dom";
import { api, type CodeCluster, type CodeMap } from "../../lib/api";

export function Cluster({ c }: { c: CodeCluster }) {
  return (
    <article id={c.id} className="space-y-1.5 rounded-lg border border-border bg-surface p-3 text-sm">
      <header className="flex flex-wrap items-baseline gap-x-2">
        <h3 className="font-semibold">
          {c.id}: {c.hint.join(", ") || "?"}
        </h3>
        <span className="text-xs text-subtle">
          {c.classes} classes · {c.entry_points} entry points{c.cohesion != null ? ` · cohesion ${c.cohesion}` : ""}
        </span>
      </header>
      {c.central.length > 0 && (
        <p className="text-xs">
          <span className="text-subtle">Central: </span>
          {c.central.slice(0, 8).map((x, i) => (
            <span key={x.fqn}>
              {i > 0 && ", "}
              <Link className="font-mono text-accent hover:underline" to={`/code-graph?tab=explorer&q=${encodeURIComponent(x.name)}`} title={x.citations[0]?.path}>
                {x.name}
              </Link>
            </span>
          ))}
        </p>
      )}
      {c.packages.length > 0 && (
        <p className="text-xs">
          <span className="text-subtle">Packages: </span>
          {c.packages.map((p) => `${p.package} (${p.classes} of ${p.of}${p.whole ? ", all" : ""})`).join(", ")}
        </p>
      )}
      {c.entry_samples.length > 0 && (
        <p className="text-xs">
          <span className="text-subtle">Entry points: </span>
          <span className="font-mono">{c.entry_samples.join(", ")}</span>
          {c.entry_points > c.entry_samples.length && ` and ${c.entry_points - c.entry_samples.length} more`}
        </p>
      )}
      {c.writes.length > 0 && (
        <p className="text-xs">
          <span className="text-subtle">Writes: </span>
          <span className="font-mono">{c.writes.join(", ")}</span>
          {c.writes_total > c.writes.length && ` and ${c.writes_total - c.writes.length} more`}
        </p>
      )}
      {c.reads.length > 0 && (
        <p className="text-xs">
          <span className="text-subtle">Only reads: </span>
          <span className="font-mono">{c.reads.join(", ")}</span>
        </p>
      )}
      {c.depends_on.length > 0 && (
        <p className="text-xs">
          <span className="text-subtle">Calls into: </span>
          {c.depends_on.map((d, i) => (
            <span key={d.cluster}>
              {i > 0 && ", "}
              <a className="text-accent hover:underline" href={`#${d.cluster}`}>
                {d.cluster}
              </a>{" "}
              ({d.calls})
            </span>
          ))}
        </p>
      )}
    </article>
  );
}

const weak = (map: CodeMap) => (map.stats?.largest_share ?? 0) > 0.25 || (map.stats?.modularity ?? 1) < 0.3;

export function CodeMapBody({ map }: { map: CodeMap }) {
  if (!map.available) return <p className="text-sm text-subtle">{map.message}</p>;
  return (
    <div className="space-y-4">
      <p className="text-sm text-subtle">
        {map.classes} classes{map.repo_id ? ` in ${map.repo_id}` : ""}
        {map.graph_sha ? ` at ${map.graph_sha.slice(0, 10)}` : ""}, grouped by how they hang together (calls, injections, the tables
        their SQL writes) into {map.clusters.length} clusters. They are the evidence the bounded contexts are found from: a context is
        usually one cluster or several related ones.
      </p>
      {map.stats && (map.stats.largest_share != null || map.stats.modularity != null) && (
        <p className={`text-xs ${weak(map) ? "text-warn" : "text-subtle"}`}>
          Largest cluster {Math.round((map.stats.largest_share ?? 0) * 100)}% of the classes · modularity {map.stats.modularity ?? "–"}
          {weak(map) ? " · this code clusters weakly: the clusters are a rough first cut, read the code before deciding" : ""}
        </p>
      )}
      {((map.hubs?.length ?? 0) > 0 || (map.god_classes?.length ?? 0) > 0) && (
        <div className="grid gap-3 md:grid-cols-2">
          {(map.god_classes?.length ?? 0) > 0 && (
            <section className="rounded-lg border border-border p-3 text-sm">
              <h3 className="font-semibold">Classes split across clusters ({map.god_classes!.length})</h3>
              <p className="text-xs text-subtle">Large classes clustered method by method: one class, several business areas.</p>
              <ul className="mt-1 text-xs">
                {map.god_classes!.map((g) => (
                  <li key={g.fqn}>
                    <span className="font-mono">{g.name}</span> ({g.methods} methods): {g.clusters.map((c) => `${c.methods} in ${c.cluster}`).join(", ")}
                  </li>
                ))}
              </ul>
            </section>
          )}
          {(map.hubs?.length ?? 0) > 0 && (
            <section className="rounded-lg border border-border p-3 text-sm">
              <h3 className="font-semibold">Hubs ({map.hubs!.length})</h3>
              <p className="text-xs text-subtle">Code that calls into many areas (orchestration, facades), set apart from the clusters.</p>
              <p className="mt-1 font-mono text-xs">{map.hubs!.map((h) => `${h.name} (${h.uses})`).join(", ")}</p>
            </section>
          )}
        </div>
      )}
      {(map.shared.length > 0 || map.contested_tables.length > 0) && (
        <div className="grid gap-3 md:grid-cols-2">
          {map.shared.length > 0 && (
            <section className="rounded-lg border border-border p-3 text-sm">
              <h3 className="font-semibold">Shared code ({map.shared_total})</h3>
              <p className="text-xs text-subtle">Used from all over: no context's own.</p>
              <p className="mt-1 font-mono text-xs">{map.shared.map((s) => `${s.name} (${s.used_by})`).join(", ")}</p>
            </section>
          )}
          {map.contested_tables.length > 0 && (
            <section className="rounded-lg border border-warn/40 bg-warn/5 p-3 text-sm">
              <h3 className="font-semibold">Tables several clusters write ({map.contested_tables.length})</h3>
              <p className="text-xs text-subtle">Each needs one owner: the context whose business rules decide its state.</p>
              <ul className="mt-1 text-xs">
                {map.contested_tables.map((t) => (
                  <li key={t.table}>
                    <span className="font-mono">{t.table}</span>: {t.clusters.join(", ")}
                  </li>
                ))}
              </ul>
            </section>
          )}
        </div>
      )}
      <div className="grid gap-3 lg:grid-cols-2">
        {map.clusters.map((c) => (
          <Cluster key={c.id} c={c} />
        ))}
      </div>
    </div>
  );
}

/** The monolith's code clustered into candidate bounded contexts: what discovery starts from, and what a reviewer of
 * the bounded contexts compares them with. */
export function CodeMapView() {
  const [params] = useSearchParams();
  const sha = params.get("sha"); // a domain's clusters are those of the code map its discovery was given
  const { data, error, isLoading } = useQuery({ queryKey: ["graphCodeMap", sha], queryFn: () => api.graphCodeMap(sha), staleTime: 60_000 });
  useEffect(() => {
    if (data && window.location.hash) document.getElementById(window.location.hash.slice(1))?.scrollIntoView();
  }, [data]);
  if (isLoading) return <p className="text-sm text-subtle">Clustering the code (once per commit)…</p>;
  if (error) return <p className="text-sm text-bad">{(error as Error).message}</p>;
  if (!data) return null;
  return <CodeMapBody map={data} />;
}
