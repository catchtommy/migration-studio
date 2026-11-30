import { useQuery } from "@tanstack/react-query";
import { Link, useSearchParams } from "react-router-dom";
import { api } from "../lib/api";
import { Explorer } from "../components/codegraph/Explorer";
import { CodeMapView } from "../components/codegraph/CodeMapView";
import { DriftView } from "../components/codegraph/DriftView";
import { ChangesView, DomainMapView, FeatureFlow, TraceView } from "../components/codegraph/Views";
import { CodeGraphStatus } from "./ProjectSettingsPage";

const TABS = [
  { key: "explorer", label: "Explorer" },
  { key: "codemap", label: "Code map" },
  { key: "flow", label: "Feature flow" },
  { key: "trace", label: "Trace" },
  { key: "map", label: "Domain map" },
  { key: "changes", label: "Changes" },
  { key: "drift", label: "Drift" },
  { key: "status", label: "Sync status" },
] as const;
type Tab = (typeof TABS)[number]["key"];

/** The project's code graph, to look at and trace through: every view comes from the graph's contract, so it works
 * the same with our Code Brain or a third party's. */
export function CodeGraphPage() {
  const [params, setParams] = useSearchParams();
  const tab = (TABS.find((t) => t.key === params.get("tab"))?.key ?? "explorer") as Tab;
  const { data: graph, isLoading } = useQuery({ queryKey: ["codeGraph"], queryFn: api.codeGraph });

  if (isLoading) return <p className="text-subtle">Loading…</p>;
  if (!graph || graph.provider === "none") {
    return (
      <div className="space-y-2">
        <h1 className="text-2xl font-semibold tracking-tight">Code graph</h1>
        <p className="text-sm text-subtle">
          No code graph is connected to this project. Choose one under{" "}
          <Link className="text-accent hover:underline" to="/project">
            Project settings → Code graph
          </Link>
          .
        </p>
      </div>
    );
  }
  const synced = graph.status?.repos ?? [];
  return (
    <div className="space-y-5">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight">Code graph</h1>
        <p className="mt-1 text-xs text-subtle">
          {synced.length
            ? synced.map((r) => `${r.repo_id} at ${r.synced_sha ? r.synced_sha.slice(0, 10) : "not synced"}`).join(" · ")
            : graph.status?.message || "No repositories are indexed yet"}
        </p>
      </div>
      <nav className="flex flex-wrap gap-4 border-b border-border text-sm">
        {TABS.map((t) => (
          <button
            key={t.key}
            type="button"
            onClick={() => setParams({ tab: t.key }, { replace: true })}
            className={`-mb-px border-b-2 pb-2 ${tab === t.key ? "border-accent font-medium" : "border-transparent text-subtle hover:text-fg"}`}
          >
            {t.label}
          </button>
        ))}
      </nav>
      {tab === "explorer" && <Explorer />}
      {tab === "codemap" && <CodeMapView />}
      {tab === "flow" && <FeatureFlow />}
      {tab === "trace" && <TraceView />}
      {tab === "map" && <DomainMapView />}
      {tab === "changes" && <ChangesView />}
      {tab === "drift" && <DriftView />}
      {tab === "status" && <CodeGraphStatus />}
    </div>
  );
}
