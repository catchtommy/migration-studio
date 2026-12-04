import { useEffect, useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { useSearchParams } from "react-router-dom";
import { api, type GraphNode, type GraphView } from "../../lib/api";
import { citation, EDGE_KINDS, LIFECYCLE, merge } from "../../lib/codeGraph";
import { GraphCanvas } from "./GraphCanvas";

function useDebounced<T>(value: T, ms = 300): T {
  const [v, setV] = useState(value);
  useEffect(() => {
    const t = setTimeout(() => setV(value), ms);
    return () => clearTimeout(t);
  }, [value, ms]);
  return v;
}

export function LifecycleBadge({ lifecycle }: { lifecycle?: string | null }) {
  const l = LIFECYCLE[lifecycle ?? ""];
  if (!l) return null;
  return (
    <span className="rounded-full px-2 py-0.5 text-xs font-medium text-white" style={{ background: l.color }}>
      {l.label}
    </span>
  );
}

/**
 * Browse and trace the whole indexed graph: search any node, then walk forward (what it calls, the SQL, the tables)
 * or back (who calls it, the URLs and pages that reach it), a hop or several at a time, filtered by edge kind; find
 * the shortest path between two nodes. The URL keeps the node and the path, so a reviewer can link a trace.
 */
export function Explorer() {
  const [params, setParams] = useSearchParams();
  const [q, setQ] = useState(params.get("q") ?? "");
  const query = useDebounced(q);
  const [kinds, setKinds] = useState<string[]>([]);
  const [hops, setHops] = useState(1);
  const [view, setView] = useState<GraphView | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [pathEnds, setPathEnds] = useState<{ from?: GraphNode; to?: GraphNode }>({});
  const [undirected, setUndirected] = useState(false);
  const [highlight, setHighlight] = useState<Set<string>>(new Set());
  const selectedRef = params.get("node");

  const results = useQuery({ queryKey: ["graphSearch", query], queryFn: () => api.graphSearch(query), enabled: query.trim().length >= 2 });
  const selected = useMemo(() => view?.nodes.find((n) => n.ref === selectedRef) ?? null, [view, selectedRef]);
  const source = useQuery({ queryKey: ["graphSource", selectedRef], queryFn: () => api.graphSource(selectedRef!), enabled: !!selected && selected.kind !== "table" });

  const set = (changes: Record<string, string | null>) => {
    const next = new URLSearchParams(params);
    for (const [k, v] of Object.entries(changes)) {
      if (v) next.set(k, v);
      else next.delete(k);
    }
    setParams(next, { replace: true });
  };

  async function walk(ref: string, direction: "in" | "out" | "both", reset = false, n = hops) {
    setBusy(true);
    setError(null);
    try {
      const answer = await api.graphNeighbors(ref, direction, n, kinds);
      if (!answer.available) setError(answer.message);
      setView((v) => (reset ? answer : merge(v, answer)));
      set({ node: ref });
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function findPath() {
    if (!pathEnds.from || !pathEnds.to) return;
    setBusy(true);
    setError(null);
    try {
      const answer = await api.graphPath(pathEnds.from.ref, pathEnds.to.ref, undirected);
      if (!answer.available) {
        setError(answer.message);
        return;
      }
      setView((v) => merge(v, answer));
      setHighlight(new Set([...answer.nodes.map((n) => n.ref), ...answer.edges.map((e) => `${e.src}>${e.kind}>${e.dst}`)]));
      set({ from: pathEnds.from.ref, to: pathEnds.to.ref });
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  // A shared link opens on its node.
  useEffect(() => {
    if (selectedRef && !view) void walk(selectedRef, "both", true);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const nodes = (view?.nodes ?? []).map((n) => ({ id: n.ref, label: n.name, kind: n.kind, lifecycle: n.lifecycle, highlight: highlight.has(n.ref) }));
  const edges = (view?.edges ?? []).map((e) => {
    const id = `${e.src}>${e.kind}>${e.dst}`;
    const label = e.kind === "calls_http" ? `calls over HTTP${e.contract ? ` (${e.contract})` : ""}` : e.kind.replace("_", " ");
    return { id, source: e.src, target: e.dst, label, dashed: e.confidence === "low", highlight: highlight.has(id) };
  });

  return (
    <div className="grid gap-4 lg:grid-cols-[18rem_1fr_20rem]">
      <aside className="space-y-3">
        <input
          aria-label="Search the code graph"
          className="w-full rounded-md border border-border bg-surface px-2 py-1.5 text-sm"
          placeholder="Class, method, /url.do, SQL id, TABLE…"
          value={q}
          onChange={(e) => {
            setQ(e.target.value);
            set({ q: e.target.value || null });
          }}
        />
        {results.data && !results.data.available && <p className="text-xs text-subtle">{results.data.message}</p>}
        <ul className="max-h-[28rem] space-y-1 overflow-y-auto text-sm">
          {results.data?.nodes.map((n) => (
            <li key={n.ref}>
              <button type="button" className="w-full rounded px-1 py-0.5 text-left hover:bg-muted" onClick={() => walk(n.ref, "both", true)}>
                <span className="font-mono text-xs">{n.name}</span>
                <span className="block text-xs text-subtle">
                  {n.kind} · {n.repo}
                  {n.lifecycle && n.lifecycle !== "legacy" ? ` · ${n.lifecycle}` : ""}
                </span>
              </button>
            </li>
          ))}
        </ul>
        <fieldset className="space-y-1 text-xs">
          <legend className="font-medium">Follow only</legend>
          <div className="flex flex-wrap gap-x-3 gap-y-1">
            {EDGE_KINDS.map((k) => (
              <label key={k.key} className="inline-flex items-center gap-1">
                <input type="checkbox" checked={kinds.includes(k.key)} onChange={(e) => setKinds(e.target.checked ? [...kinds, k.key] : kinds.filter((x) => x !== k.key))} />
                {k.label}
              </label>
            ))}
          </div>
          <p className="text-subtle">None ticked: every kind.</p>
        </fieldset>
        <label className="flex items-center gap-2 text-xs">
          Hops at a time
          <select className="rounded border border-border bg-surface px-1" value={hops} onChange={(e) => setHops(Number(e.target.value))}>
            {[1, 2, 3, 4, 6].map((h) => (
              <option key={h}>{h}</option>
            ))}
          </select>
        </label>
      </aside>

      <section className="min-w-0 space-y-2">
        {error && <p className="text-sm text-bad">{error}</p>}
        {view && view.message && <p className="text-xs text-subtle">{view.message}</p>}
        {view ? (
          <GraphCanvas nodes={nodes} edges={edges} selected={selectedRef} onSelect={(ref) => set({ node: ref })} onExpand={(ref) => walk(ref, "both")} />
        ) : (
          <p className="rounded-lg border border-dashed border-border p-8 text-center text-sm text-subtle">Search for a class, method, URL, SQL statement or table to start.</p>
        )}
        <div className="flex flex-wrap gap-3 text-xs text-subtle">
          {Object.entries(LIFECYCLE).map(([k, l]) => (
            <span key={k} className="inline-flex items-center gap-1">
              <span className="h-2.5 w-2.5 rounded-full" style={{ background: l.color }} />
              {l.label}
            </span>
          ))}
          <span>· dashed: low confidence · double-click: expand</span>
          {view && (
            <button type="button" className="ml-auto text-accent hover:underline" onClick={() => { setView(null); setHighlight(new Set()); set({ node: null, from: null, to: null }); }}>
              Clear
            </button>
          )}
        </div>
      </section>

      <aside className="space-y-3 text-sm">
        {selected ? (
          <NodePanel
            node={selected}
            source={source.data}
            busy={busy}
            onWalk={(direction, n) => walk(selected.ref, direction, false, n)}
            onPathEnd={(end) => setPathEnds((p) => ({ ...p, [end]: selected }))}
          />
        ) : (
          <p className="text-subtle">Select a node to see where it is, its source and where it leads.</p>
        )}
        <section className="space-y-2 rounded-lg border border-border bg-surface p-3">
          <h3 className="font-semibold">Path finder</h3>
          <p className="text-xs">From: {pathEnds.from ? <code>{pathEnds.from.name}</code> : <span className="text-subtle">select a node, “Path from here”</span>}</p>
          <p className="text-xs">To: {pathEnds.to ? <code>{pathEnds.to.name}</code> : <span className="text-subtle">select a node, “Path to here”</span>}</p>
          <label className="flex items-center gap-1 text-xs">
            <input type="checkbox" checked={undirected} onChange={(e) => setUndirected(e.target.checked)} /> Either direction (how they are connected at all)
          </label>
          <button type="button" disabled={!pathEnds.from || !pathEnds.to || busy} onClick={findPath} className="rounded-md border border-border px-2 py-1 text-xs hover:bg-muted disabled:opacity-50">
            Find the shortest path
          </button>
        </section>
      </aside>
    </div>
  );
}

export function NodePanel({
  node,
  source,
  busy,
  onWalk,
  onPathEnd,
}: {
  node: GraphNode;
  source?: { available: boolean; path: string; start_line: number; lines: string[]; truncated: boolean; message: string };
  busy: boolean;
  onWalk: (direction: "in" | "out", hops: number) => void;
  onPathEnd: (end: "from" | "to") => void;
}) {
  const at = citation(node);
  const button = "rounded-md border border-border px-2 py-1 text-xs hover:bg-muted disabled:opacity-50";
  return (
    <section className="space-y-2 rounded-lg border border-border bg-surface p-3">
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-xs uppercase text-subtle">{node.kind}</span>
        <LifecycleBadge lifecycle={node.lifecycle} />
      </div>
      <p className="break-all font-mono text-sm">{node.name}</p>
      {node.fqn && node.fqn !== node.name && <p className="break-all text-xs text-subtle">{node.fqn}</p>}
      <p className="text-xs text-subtle">
        {node.repo}
        {node.domain ? ` · domain ${node.domain}` : ""}
        {at ? ` · ${at}` : ""}
      </p>
      <div className="flex flex-wrap gap-1">
        <button type="button" className={button} disabled={busy} onClick={() => onWalk("out", 1)}>
          Forward
        </button>
        <button type="button" className={button} disabled={busy} onClick={() => onWalk("in", 1)}>
          Back
        </button>
        <button type="button" className={button} disabled={busy} onClick={() => onWalk("out", 3)}>
          Trace forward 3
        </button>
        <button type="button" className={button} disabled={busy} onClick={() => onWalk("in", 3)}>
          Trace back 3
        </button>
        <button type="button" className={button} onClick={() => onPathEnd("from")}>
          Path from here
        </button>
        <button type="button" className={button} onClick={() => onPathEnd("to")}>
          Path to here
        </button>
      </div>
      {source?.available && source.lines.length > 0 && (
        <pre className="max-h-72 overflow-auto rounded bg-muted p-2 text-[11px] leading-snug">
          {source.lines.map((l, i) => `${String(source.start_line + i).padStart(4)}  ${l}`).join("\n")}
          {source.truncated ? "\n  …" : ""}
        </pre>
      )}
    </section>
  );
}
