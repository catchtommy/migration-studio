import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ParityView } from "./ModuleParity";
import type { ModuleParity } from "../lib/api";

const cite = (path: string) => [{ repo: "monolith", sha: "abc", path, start_line: 12, end_line: 20 }];
const parity: ModuleParity = {
  available: true,
  message: "",
  domain: "loan",
  pairs: [
    {
      route: "GET /api/loans/{}",
      module: { kind: "endpoint", name: "GET /api/loans/{id}", citations: cite("loanmod/LoanApi.java") },
      service: { kind: "endpoint", name: "GET /api/loans/{loanId}" },
    },
  ],
  module_only: [{ kind: "endpoint", name: "GET /api/loans/{id}/history" }],
  service_only: [],
  module_state: "active",
};

describe("ParityView", () => {
  it("pairs the module's endpoints with the service's and lists what only one side has", () => {
    render(<ParityView parity={parity} canManage={false} busy={false} onState={() => {}} />);
    expect(screen.getByText("Endpoints in both (1)")).toBeInTheDocument();
    expect(screen.getByText("GET /api/loans/{}")).toBeInTheDocument();
    expect(screen.getByText("loanmod/LoanApi.java:12")).toBeInTheDocument();
    expect(screen.getByText("Only in the module (1)")).toBeInTheDocument();
    expect(screen.queryByText(/Only in the service/)).not.toBeInTheDocument();
    expect(screen.queryByRole("button")).not.toBeInTheDocument(); // only people who manage domains
  });

  it("deprecates the module after confirming, and makes it active again", () => {
    const onState = vi.fn();
    vi.spyOn(window, "confirm").mockReturnValue(true);
    const { rerender } = render(<ParityView parity={parity} canManage busy={false} onState={onState} />);
    fireEvent.click(screen.getByRole("button", { name: "Deprecate the module" }));
    expect(onState).toHaveBeenCalledWith("deprecated");
    rerender(<ParityView parity={{ ...parity, module_state: "deprecated" }} canManage busy={false} onState={onState} />);
    expect(screen.getByText("deprecated")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Make the module active again" }));
    expect(onState).toHaveBeenCalledWith("active");
  });
});
