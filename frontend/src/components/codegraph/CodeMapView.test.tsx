import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { CodeMapBody } from "./CodeMapView";
import type { CodeMap } from "../../lib/api";

const map: CodeMap = {
  available: true, message: "", graph_sha: "dcaa93b3150352e5", repo_id: "mall", classes: 527, shared_total: 2, leftovers: 0,
  shared: [{ name: "CommonResult", fqn: "com.macro.mall.common.api.CommonResult", used_by: 210 }],
  contested_tables: [{ table: "PMS_SKU_STOCK", clusters: ["c1", "c2"] }],
  clusters: [
    {
      id: "c1", hint: ["order", "oms"], classes: 40, cohesion: 0.76, entry_points: 25, entry_samples: ["GET /order/list"],
      central: [{ name: "OmsOrderServiceImpl", fqn: "com.macro.mall.service.impl.OmsOrderServiceImpl", citations: [{ path: "mall-admin/OmsOrderServiceImpl.java", start_line: 1 }] }],
      packages: [{ package: "com.macro.mall.service.impl", classes: 4, of: 40, whole: false }],
      writes: ["OMS_ORDER"], writes_total: 6, reads: ["UMS_MEMBER"], reads_total: 1, depends_on: [{ cluster: "c2", calls: 22 }],
    },
  ],
};

test("shows each cluster's evidence, the shared code and the tables several clusters write", () => {
  render(
    <MemoryRouter>
      <CodeMapBody map={map} />
    </MemoryRouter>,
  );
  expect(screen.getByText("c1: order, oms")).toBeInTheDocument();
  expect(screen.getByText(/40 classes · 25 entry points · cohesion 0.76/)).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "OmsOrderServiceImpl" })).toHaveAttribute("href", "/code-graph?tab=explorer&q=OmsOrderServiceImpl");
  expect(screen.getByText("OMS_ORDER")).toBeInTheDocument();
  expect(screen.getByText(/and 5 more/)).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "c2" })).toHaveAttribute("href", "#c2");
  expect(screen.getByText("CommonResult (210)")).toBeInTheDocument();
  expect(screen.getByText("PMS_SKU_STOCK")).toBeInTheDocument();
});

test("says why there is no map", () => {
  render(<CodeMapBody map={{ ...map, available: false, message: "The monolith isn't indexed yet" }} />);
  expect(screen.getByText("The monolith isn't indexed yet")).toBeInTheDocument();
});

test("shows the split classes, the hubs, and when the code clusters weakly", () => {
  render(
    <MemoryRouter>
      <CodeMapBody
        map={{
          ...map,
          stats: { largest_share: 0.41, modularity: 0.22 },
          hubs: [{ name: "BaseAction", fqn: "com.acme.web.BaseAction", uses: 120 }],
          god_classes: [{ name: "CommonService", fqn: "com.acme.CommonService", methods: 140, clusters: [{ cluster: "c1", methods: 60 }, { cluster: "c3", methods: 45 }] }],
        }}
      />
    </MemoryRouter>,
  );
  expect(screen.getByText(/Largest cluster 41% of the classes · modularity 0.22 · this code clusters weakly/)).toBeInTheDocument();
  expect(screen.getByText(/\(140 methods\): 60 in c1, 45 in c3/)).toBeInTheDocument();
  expect(screen.getByText("BaseAction (120)")).toBeInTheDocument();
});
