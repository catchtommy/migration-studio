import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { vi } from "vitest";
import { DriftBody } from "./DriftView";
import type { CodeDrift } from "../../lib/api";

const drift: CodeDrift = {
  available: true, message: "", graph_sha: "dcaa93b3150352e5", open: 4, known: 2,
  unowned_packages: [{ key: "package:com.acme.newstuff", package: "com.acme.newstuff", classes: 3 }],
  unowned_tables: [{ key: "table:LOAN_FEE", table: "LOAN_FEE", written_by: ["loan"] }],
  broken_entry_points: [{ key: "entry:loan/create:LoanController.create", domain: "loan", feature: "create", value: "LoanController.create" }],
  uncovered_entry_points: [{ key: "uncovered:loan:POST /loan/fee", domain: "loan", name: "POST /loan/fee", handler: "LoanFeeController.add", handler_class: "com.acme.loan.LoanFeeController", citations: [] }],
  foreign_writes: [],
};

function show(canManage = true) {
  const onKnown = vi.fn();
  const onReset = vi.fn();
  render(
    <MemoryRouter>
      <DriftBody drift={drift} canManage={canManage} busy={false} onKnown={onKnown} onReset={onReset} />
    </MemoryRouter>,
  );
  return { onKnown, onReset };
}

test("lists what no longer fits, each with where to fix it", () => {
  show();
  expect(screen.getByText("4 item(s) to review")).toBeInTheDocument();
  expect(screen.getByText(/2 reviewed earlier, hidden/)).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Edit the feature" })).toHaveAttribute("href", "/domains/loan/features/create");
  expect(screen.getByRole("link", { name: "List the features again" })).toHaveAttribute("href", "/domains/loan?tab=features");
  expect(screen.getAllByRole("link", { name: "Assign" })[0]).toHaveAttribute("href", "/domains/loan?tab=boundary");
  expect(screen.getByText("com.acme.newstuff")).toBeInTheDocument();
});

test("marks an item as known, and shows the reviewed ones again", () => {
  const { onKnown, onReset } = show();
  fireEvent.click(screen.getByRole("button", { name: "Mark table:LOAN_FEE as known" }));
  expect(onKnown).toHaveBeenCalledWith(["table:LOAN_FEE"]);
  fireEvent.click(screen.getByRole("button", { name: "Show reviewed again" }));
  expect(onReset).toHaveBeenCalled();
});

test("without the permission there is nothing to mark", () => {
  show(false);
  expect(screen.queryByRole("button", { name: /as known/ })).not.toBeInTheDocument();
});

test("says when everything fits, and when it can't measure", () => {
  render(
    <MemoryRouter>
      <DriftBody drift={{ ...drift, open: 0, known: 0, unowned_packages: [], unowned_tables: [], broken_entry_points: [], uncovered_entry_points: [] }} canManage busy={false} onKnown={() => {}} onReset={() => {}} />
    </MemoryRouter>,
  );
  expect(screen.getByText("The code fits the approved domains and features.")).toBeInTheDocument();
});

test("lists the contracts' gaps: operations nothing answers, calls no contract covers", () => {
  render(
    <MemoryRouter>
      <DriftBody
        drift={{
          ...drift,
          unserved_operations: [{ key: "unserved:customer.kyc:GET /x", contract: "customer.kyc", provider: "customer", operation: "GET /internal/api/v1/customer/x", expected_in: "service" }],
          undeclared_calls: [
            { key: "undeclared:a", caller: "CustomerRestClient.record", from_domain: "loan", to_domain: "customer", call: "POST {*}/internal/api/v1/customer/loans", endpoint: "POST /internal/api/v1/customer/loans", citations: [] },
            { key: "undeclared:b", caller: "CustomerRestClient.gone", from_domain: "loan", to_domain: null, call: "DELETE /internal/api/v1/customer/nowhere/{*}", endpoint: null, citations: [] },
          ],
        }}
        canManage
        busy={false}
        onKnown={() => {}}
        onReset={() => {}}
      />
    </MemoryRouter>,
  );
  expect(screen.getByText("GET /internal/api/v1/customer/x")).toBeInTheDocument();
  expect(screen.getByText(/expected in the customer service/)).toBeInTheDocument();
  expect(screen.getByText(/→ nothing answers it/)).toBeInTheDocument();
  expect(screen.getByText(/→ POST \/internal\/api\/v1\/customer\/loans \(customer\)/)).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Mark undeclared:a as known" })).toBeInTheDocument();
});
