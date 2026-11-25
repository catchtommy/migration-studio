import type { GraphEdge, GraphNode, GraphView } from "./api";

/** Where code stands in a domain's migration, as the view colours it. */
export const LIFECYCLE: Record<string, { label: string; color: string }> = {
  legacy: { label: "Legacy (monolith)", color: "#64748b" },
  module: { label: "Domain module (canary)", color: "#2563eb" },
  service: { label: "Service", color: "#16a34a" },
  deprecated: { label: "Deprecated module", color: "#d97706" },
};

/** The edge kinds people filter on, in reading order. */
export const EDGE_KINDS: { key: string; label: string }[] = [
  { key: "routes_to", label: "routes to" },
  { key: "calls", label: "calls" },
  { key: "executes", label: "runs SQL" },
  { key: "reads", label: "reads" },
  { key: "writes", label: "writes" },
  { key: "renders", label: "renders" },
  { key: "links_to", label: "links to" },
  { key: "includes", label: "includes" },
  { key: "injects", label: "injects" },
  { key: "instantiates", label: "creates" },
  { key: "extends", label: "extends" },
  { key: "implements", label: "implements" },
];

export function citation(n: GraphNode): string | null {
  const c = n.citations?.[0];
  return c ? `${c.path}:${c.start_line}${c.end_line && c.end_line !== c.start_line ? `-${c.end_line}` : ""}` : null;
}

/** Two answers as one graph (what the explorer has expanded so far). */
export function merge(a: GraphView | null, b: GraphView): GraphView {
  if (!a) return b;
  const nodes = new Map(a.nodes.map((n) => [n.ref, n]));
  for (const n of b.nodes) nodes.set(n.ref, { ...nodes.get(n.ref), ...n });
  const key = (e: GraphEdge) => `${e.src}>${e.kind}>${e.dst}`;
  const edges = new Map(a.edges.map((e) => [key(e), e]));
  for (const e of b.edges) edges.set(key(e), e);
  return { ...b, nodes: [...nodes.values()], edges: [...edges.values()] };
}

const MAX_FLOW = 150; // nodes a diagram stays readable with

function mermaidId(ref: string): string {
  return `n${ref.replace(/[^A-Za-z0-9]/g, "_")}`;
}

function label(text: string): string {
  return text.replace(/["\\]/g, "'").replace(/[<>]/g, "").slice(0, 60);
}

/** A feature's flow as a Mermaid diagram: entry points on the left, SQL and tables on the right, coloured by where
 * each piece of code stands; low-confidence edges dashed. Cut at MAX_FLOW nodes, the closest to the entry first. */
export function flowDiagram(view: GraphView): { code: string; cut: number } {
  const nodes = [...view.nodes].sort((a, b) => (a.depth ?? 0) - (b.depth ?? 0)).slice(0, MAX_FLOW);
  const kept = new Set(nodes.map((n) => n.ref));
  const lines = ["flowchart LR"];
  for (const n of nodes) {
    const text = label(n.name);
    const shape =
      n.kind === "table" ? `[("${text}")]` : n.kind === "sql" ? `[/"${text}"/]` : n.kind === "endpoint" || n.entry ? `(["${text}"])` : `["${text}"]`;
    lines.push(`  ${mermaidId(n.ref)}${shape}:::${n.kind === "table" || n.kind === "sql" ? "data" : n.lifecycle ?? "legacy"}`);
  }
  for (const e of view.edges) {
    if (!kept.has(e.src) || !kept.has(e.dst)) continue;
    const arrow = e.confidence === "low" ? `-. ${e.kind} .->` : `-- ${e.kind} -->`;
    lines.push(`  ${mermaidId(e.src)} ${arrow} ${mermaidId(e.dst)}`);
  }
  for (const [key, { color }] of Object.entries(LIFECYCLE)) lines.push(`  classDef ${key} stroke:${color},stroke-width:2px`);
  lines.push("  classDef data stroke:#7c3aed,stroke-width:2px");
  return { code: lines.join("\n"), cut: view.nodes.length - nodes.length };
}
