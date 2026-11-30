import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { DomainClustersBody } from "./DomainClusters";
import type { CodeCluster, DomainClusters } from "../../lib/api";

const cluster: CodeCluster = {
  id: "c4", hint: ["order", "oms"], classes: 32, cohesion: 0.88, entry_points: 25, entry_samples: ["GET /order/list"], central: [],
  packages: [], writes: ["OMS_ORDER"], writes_total: 1, reads: [], reads_total: 0, depends_on: [],
};
const found: DomainClusters = {
  available: true, message: "", domain: "order", ids: ["c4", "c8"], sha: "dcaa93b3150352e5", current_sha: "dcaa93b3150352e5", stale: false,
  clusters: [cluster], missing: ["c8"],
};

function show(f: DomainClusters) {
  render(
    <MemoryRouter>
      <DomainClustersBody found={f} />
    </MemoryRouter>,
  );
}

test("shows the clusters the domain was found from, with a link to that code map", () => {
  show(found);
  expect(screen.getByText(/Found from code map clusters c4, c8 at dcaa93b315/)).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Open in Code map" })).toHaveAttribute("href", "/code-graph?tab=codemap&sha=dcaa93b3150352e5#c4");
  expect(screen.getByText("c4: order, oms")).toBeInTheDocument();
  expect(screen.getByText("Not in that code map: c8")).toBeInTheDocument();
  expect(screen.queryByText(/synced since/)).not.toBeInTheDocument();
});

test("says when the monolith moved on, and when there are no clusters", () => {
  show({ ...found, stale: true, current_sha: "1234567890abcdef", missing: [] });
  expect(screen.getByText(/The monolith has been synced since \(1234567890\)/)).toBeInTheDocument();
});

test("a domain made by hand has none", () => {
  show({ ...found, ids: [], clusters: [], available: false, message: "No clusters: this domain wasn't found from the code map" });
  expect(screen.getByText(/No clusters: this domain wasn't found/)).toBeInTheDocument();
});
