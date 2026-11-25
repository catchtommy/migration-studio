import { useEffect, useRef } from "react";
import type { Core, ElementDefinition } from "cytoscape";
import { LIFECYCLE } from "../../lib/codeGraph";

export interface CanvasNode {
  id: string;
  label: string;
  kind?: string;
  lifecycle?: string | null;
  size?: number;
  highlight?: boolean;
}

export interface CanvasEdge {
  id: string;
  source: string;
  target: string;
  label?: string;
  dashed?: boolean;
  width?: number;
  highlight?: boolean;
}

/**
 * A pannable, zoomable graph (cytoscape.js, bundled: nothing is fetched from the internet). Click a node to select
 * it; double-click to expand it. Nodes are coloured by where their code stands; low-confidence edges are dashed.
 */
export function GraphCanvas({
  nodes,
  edges,
  selected,
  onSelect,
  onExpand,
  layout = "cose",
  height = 520,
}: {
  nodes: CanvasNode[];
  edges: CanvasEdge[];
  selected?: string | null;
  onSelect?: (id: string) => void;
  onExpand?: (id: string) => void;
  layout?: "cose" | "breadthfirst" | "circle";
  height?: number;
}) {
  const box = useRef<HTMLDivElement>(null);
  const cy = useRef<Core | null>(null);
  const handlers = useRef({ onSelect, onExpand });
  handlers.current = { onSelect, onExpand };

  useEffect(() => {
    let disposed = false;
    import("cytoscape").then(({ default: cytoscape }) => {
      if (disposed || !box.current) return;
      const dark = window.matchMedia?.("(prefers-color-scheme: dark)").matches;
      const elements: ElementDefinition[] = [
        ...nodes.map((n) => ({
          data: { id: n.id, label: n.label, color: LIFECYCLE[n.lifecycle ?? ""]?.color ?? (n.kind === "table" || n.kind === "sql" ? "#7c3aed" : "#94a3b8"), size: n.size ?? 28 },
          classes: [n.kind ?? "", n.highlight ? "hl" : ""].join(" "),
        })),
        ...edges.map((e) => ({
          data: { id: e.id, source: e.source, target: e.target, label: e.label ?? "", width: e.width ?? 1.5 },
          classes: [e.dashed ? "dashed" : "", e.highlight ? "hl" : ""].join(" "),
        })),
      ];
      cy.current?.destroy();
      const fg = dark ? "#e2e8f0" : "#1e293b";
      cy.current = cytoscape({
        container: box.current,
        elements,
        wheelSensitivity: 0.3,
        style: [
          { selector: "node", style: { "background-color": "data(color)", label: "data(label)", color: fg, "font-size": 10, "text-valign": "bottom", "text-margin-y": 4, width: "data(size)", height: "data(size)", "text-wrap": "ellipsis", "text-max-width": "160px" } },
          { selector: "node.table, node.sql", style: { shape: "round-rectangle" } },
          { selector: "node.endpoint, node.view", style: { shape: "diamond" } },
          { selector: "node:selected", style: { "border-width": 3, "border-color": "#f59e0b" } },
          { selector: "node.hl", style: { "border-width": 3, "border-color": "#ef4444" } },
          { selector: "edge", style: { width: "data(width)", "line-color": dark ? "#475569" : "#cbd5e1", "target-arrow-color": dark ? "#475569" : "#cbd5e1", "target-arrow-shape": "triangle", "curve-style": "bezier", label: "data(label)", "font-size": 8, color: dark ? "#94a3b8" : "#64748b", "text-rotation": "autorotate" } },
          { selector: "edge.dashed", style: { "line-style": "dashed" } },
          { selector: "edge.hl", style: { "line-color": "#ef4444", "target-arrow-color": "#ef4444", width: 3 } },
        ],
        layout: layout === "breadthfirst" ? { name: "breadthfirst", directed: true, spacingFactor: 1.1 } : { name: layout, animate: false },
      });
      cy.current.on("tap", "node", (ev) => handlers.current.onSelect?.(ev.target.id()));
      cy.current.on("dbltap", "node", (ev) => handlers.current.onExpand?.(ev.target.id()));
      if (selected) cy.current.getElementById(selected).select();
    });
    return () => {
      disposed = true;
    };
    // the graph is redrawn when what it shows changes; the selection alone just moves the highlight (below)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [JSON.stringify(nodes), JSON.stringify(edges), layout]);

  useEffect(() => {
    if (!cy.current) return;
    cy.current.$("node:selected").unselect();
    if (selected) cy.current.getElementById(selected).select();
  }, [selected]);

  useEffect(() => () => cy.current?.destroy(), []);

  return <div ref={box} role="img" aria-label="Code graph" className="w-full rounded-lg border border-border bg-surface" style={{ height }} />;
}
