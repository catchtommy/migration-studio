import { describe, expect, it } from "vitest";
import { citation, flowDiagram, merge } from "./codeGraph";
import type { GraphNode, GraphView } from "./api";

const node = (ref: string, name: string, extra: Partial<GraphNode> = {}): GraphNode => ({ ref, name, kind: "method", fqn: name, repo: "monolith", ...extra });
const view = (nodes: GraphNode[], edges: GraphView["edges"] = []): GraphView => ({ available: true, message: "", graph_sha: "abc", nodes, edges });

describe("merge", () => {
  it("adds what a walk found to what the explorer shows, without duplicates", () => {
    const a = view([node("m:1", "A.a")], [{ src: "m:1", dst: "m:2", kind: "calls", confidence: "high" }]);
    const b = view([node("m:2", "B.b"), node("m:1", "A.a", { lifecycle: "module" })], [{ src: "m:1", dst: "m:2", kind: "calls", confidence: "high" }]);
    const both = merge(a, b);
    expect(both.nodes.map((n) => n.ref)).toEqual(["m:1", "m:2"]);
    expect(both.nodes[0].lifecycle).toBe("module");
    expect(both.edges).toHaveLength(1);
    expect(merge(null, b)).toBe(b);
  });
});

describe("flowDiagram", () => {
  it("draws entry points, code, SQL and tables, low-confidence edges dashed", () => {
    const { code, cut } = flowDiagram(
      view(
        [node("m:1", "POST /loan/create.do", { kind: "endpoint", entry: true, depth: 0 }), node("m:2", 'Loan"Service.create', { depth: 1, lifecycle: "module" }), node("m:3", "LOAN", { kind: "table", depth: 2 })],
        [
          { src: "m:1", dst: "m:2", kind: "routes_to", confidence: "high" },
          { src: "m:2", dst: "m:3", kind: "writes", confidence: "low" },
        ],
      ),
    );
    expect(code).toContain('nm_1(["POST /loan/create.do"]):::legacy');
    expect(code).toContain(`nm_2["Loan'Service.create"]:::module`);
    expect(code).toContain('nm_3[("LOAN")]:::data');
    expect(code).toContain("nm_1 -- routes_to --> nm_2");
    expect(code).toContain("nm_2 -. writes .-> nm_3");
    expect(cut).toBe(0);
  });

  it("keeps the nodes closest to the entry when there are too many", () => {
    const many = Array.from({ length: 160 }, (_, i) => node(`m:${i}`, `N${i}`, { depth: i }));
    const { code, cut } = flowDiagram(view(many));
    expect(cut).toBe(10);
    expect(code).toContain("nm_0[");
    expect(code).not.toContain("nm_159[");
  });
});

describe("citation", () => {
  it("names the file and lines", () => {
    expect(citation(node("m:1", "A", { citations: [{ repo: "m", sha: "s", path: "src/A.java", start_line: 3, end_line: 9 }] }))).toBe("src/A.java:3-9");
    expect(citation(node("m:1", "A"))).toBeNull();
  });
});
