import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api, type DomainClusters as Found } from "../../lib/api";
import { Cluster } from "./CodeMapView";

export function DomainClustersBody({ found }: { found: Found }) {
  if (!found.ids.length || !found.available) return <p className="text-xs text-subtle">{found.message}</p>;
  const at = found.sha?.slice(0, 10);
  const link = `/code-graph?tab=codemap${found.sha ? `&sha=${found.sha}` : ""}#${found.ids[0]}`;
  return (
    <div className="space-y-2">
      <p className="text-xs text-subtle">
        Found from code map clusters {found.ids.join(", ")} at {at}: the code discovery grouped into this domain, by how it calls itself and the tables
        it writes. Evidence from that commit, read-only; the owned tables and packages above are the boundary the checks use.{" "}
        <Link className="text-accent hover:underline" to={link}>
          Open in Code map
        </Link>
      </p>
      {found.stale && (
        <p className="text-xs text-warn">
          The monolith has been synced since ({found.current_sha?.slice(0, 10)}): these are the clusters of {at}, when discovery ran. The latest code map
          numbers its clusters afresh.
        </p>
      )}
      {found.missing.length > 0 && <p className="text-xs text-warn">Not in that code map: {found.missing.join(", ")}</p>}
      <div className="grid gap-3 lg:grid-cols-2">
        {found.clusters.map((c) => (
          <Cluster key={c.id} c={c} />
        ))}
      </div>
    </div>
  );
}

/** The code map clusters a domain was found from in discovery, on its Boundary tab. */
export function DomainClusters({ domain }: { domain: string }) {
  const { data: graph } = useQuery({ queryKey: ["codeGraph"], queryFn: api.codeGraph });
  const enabled = !!graph && graph.provider !== "none";
  const { data, error } = useQuery({ queryKey: ["domainClusters", domain], queryFn: () => api.domainClusters(domain), enabled, staleTime: 60_000 });
  if (!enabled) return null;
  return (
    <section className="card max-w-5xl space-y-2 p-4">
      <h3 className="text-sm font-medium">Clusters in the code map</h3>
      {error && <p className="text-xs text-bad">{(error as Error).message}</p>}
      {data ? <DomainClustersBody found={data} /> : !error && <p className="text-xs text-subtle">Loading…</p>}
    </section>
  );
}
