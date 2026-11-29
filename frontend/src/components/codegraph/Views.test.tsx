import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { DiffBody, DomainMapBody, TraceTable } from "./Views";
import { NodePanel } from "./Explorer";
import type { FeatureTrace } from "../../lib/api";

vi.mock("./GraphCanvas", () => ({ GraphCanvas: ({ nodes }: { nodes: { id: string }[] }) => <div data-testid="canvas">{nodes.map((n) => n.id).join(",")}</div> }));

const cite = [{ repo: "monolith", sha: "s", path: "src/LoanServiceImpl.java", start_line: 120, end_line: 140 }];

describe("TraceTable", () => {
  const trace: FeatureTrace = {
    available: true,
    message: "",
    run_id: "r1",
    items: [
      {
        id: "BR-001",
        kind: "BR",
        text: "A loan over 50,000 needs a second approver",
        enforced_in: "server",
        scenarios: ["TS-001"],
        legacy: [{ name: "LoanServiceImpl.approve", resolved: true, nodes: [{ ref: "monolith:7", name: "LoanServiceImpl.approve", kind: "method", fqn: "", repo: "monolith", citations: cite }] }],
        module: [{ name: "LoanApprovalService.approve", resolved: false, nodes: [] }],
        service: [],
        tests: [],
        integration: [],
        gaps: ["`LoanApprovalService.approve` isn't in the code graph"],
      },
    ],
  };

  it("links resolved code to the explorer and shows gaps", () => {
    render(
      <MemoryRouter>
        <TraceTable trace={trace} />
      </MemoryRouter>,
    );
    expect(screen.getByText("1 with gaps")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "LoanServiceImpl.approve" })).toHaveAttribute("href", "/code-graph?tab=explorer&node=monolith%3A7");
    expect(screen.getByText("LoanApprovalService.approve")).toHaveClass("text-bad");
    expect(screen.getByText(/isn't in the code graph/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "its latest run" })).toHaveAttribute("href", "/runs/r1");
  });

  it("shows the integration column once monolith integration has run", () => {
    const withIntegration: FeatureTrace = {
      ...trace,
      ran: ["module", "integration"],
      items: [{ ...trace.items[0], integration: [{ name: "LoanClient.approve", resolved: false, nodes: [] }] }],
    };
    const { rerender } = render(
      <MemoryRouter>
        <TraceTable trace={trace} />
      </MemoryRouter>,
    );
    expect(screen.queryByText("Integration")).not.toBeInTheDocument();
    rerender(
      <MemoryRouter>
        <TraceTable trace={withIntegration} />
      </MemoryRouter>,
    );
    expect(screen.getByText("Integration")).toBeInTheDocument();
    expect(screen.getByText("LoanClient.approve")).toBeInTheDocument();
  });

  it("shows the run's unmerged code as not merged yet, not as missing", () => {
    const pendingTrace: FeatureTrace = {
      ...trace,
      pending: 1,
      items: [{ ...trace.items[0], module: [{ name: "LoanApprovalService.approve", resolved: false, nodes: [], pending: true }], gaps: [] }],
    };
    render(
      <MemoryRouter>
        <TraceTable trace={pendingTrace} />
      </MemoryRouter>,
    );
    expect(screen.getByText("no gaps")).toBeInTheDocument();
    expect(screen.getByText("(not merged yet)")).toBeInTheDocument();
    expect(screen.getByText("LoanApprovalService.approve", { exact: false })).not.toHaveClass("text-bad");
    expect(screen.getByText(/1 names of this run's code not merged yet/)).toBeInTheDocument();
  });

  it("says why there is no trace", () => {
    render(<TraceTable trace={{ available: false, message: "loan/approve has no migration run yet", items: [] }} />);
    expect(screen.getByText("loan/approve has no migration run yet")).toBeInTheDocument();
  });
});

describe("DiffBody", () => {
  it("lists what was added, changed and removed", () => {
    render(
      <DiffBody
        diff={{
          available: true,
          message: "",
          repo: "monolith",
          sha_a: "aaaaaaaaaaaa",
          sha_b: "bbbbbbbbbbbb",
          added: [{ path: "loanmod/Rates.java", types: ["com.acme.loanmod.Rates"], lifecycle: "module" }],
          changed: [],
          removed: [{ path: "loan/LoanForm.java", types: [], lifecycle: null }],
        }}
      />,
    );
    expect(screen.getByText("Added (1)")).toBeInTheDocument();
    expect(screen.getByText("Domain module (canary)")).toBeInTheDocument();
    expect(screen.getByText("Removed (1)")).toBeInTheDocument();
    expect(screen.queryByText(/Changed/)).not.toBeInTheDocument();
  });
});

describe("DomainMapBody", () => {
  it("draws the domains and lists their classes and shared tables", () => {
    render(
      <MemoryRouter>
        <DomainMapBody
          map={{
            available: true,
            message: "",
            graph_sha: "s",
            domains: [
              { key: "loan", classes: { legacy: 4, module: 3, service: 2 } },
              { key: "customer", classes: { legacy: 9 } },
            ],
            links: [{ from: "loan", to: "customer", calls: 5 }],
            tables: [{ table: "CUSTOMER", domains: ["customer", "loan"] }],
          }}
        />
      </MemoryRouter>,
    );
    expect(screen.getByTestId("canvas")).toHaveTextContent("loan,customer");
    expect(screen.getByRole("link", { name: "loan" })).toHaveAttribute("href", "/domains/loan?tab=module");
    expect(screen.getByText("CUSTOMER")).toBeInTheDocument();
  });
});

describe("NodePanel", () => {
  it("shows where the node is and its source", () => {
    const onWalk = vi.fn();
    render(
      <NodePanel
        node={{ ref: "monolith:7", name: "LoanServiceImpl.approve", kind: "method", fqn: "com.acme.LoanServiceImpl.approve", repo: "monolith", lifecycle: "module", domain: "loan", citations: cite }}
        source={{ available: true, message: "", path: "src/LoanServiceImpl.java", start_line: 120, lines: ["public void approve() {", "}"], truncated: false }}
        busy={false}
        onWalk={onWalk}
        onPathEnd={() => {}}
      />,
    );
    expect(screen.getByText(/domain loan · src\/LoanServiceImpl.java:120-140/)).toBeInTheDocument();
    expect(screen.getByText(/120 public void approve/)).toBeInTheDocument();
    screen.getByRole("button", { name: "Trace back 3" }).click();
    expect(onWalk).toHaveBeenCalledWith("in", 3);
  });
});
