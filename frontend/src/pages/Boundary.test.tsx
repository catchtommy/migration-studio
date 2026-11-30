import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { vi } from "vitest";
import { api, type Domain } from "../lib/api";
import { Boundary } from "./DomainPage";

vi.mock("../lib/hooks", async (orig) => ({ ...(await orig<object>()), useCan: () => true, useDomains: () => ({ data: [] }) }));

const domain = {
  key: "loan", name: "Loan", description: "", context: "", agent_inputs: {}, default_workflow: null,
  owned_tables: ["LOAN"], owned_packages: ["com.acme.loan"], direct_calls: [],
  owned_code: {
    classes: ["com.acme.all.LoanDao"], methods: ["com.acme.all.CommonService#loan1"], contested: ["com.acme.all.CommonService#check"],
    derived: { sha: "abc", clusters: ["c2"], items: ["com.acme.all.LoanDao", "com.acme.all.CommonService#loan1"] },
  },
  created_at: "", updated_at: "",
} as unknown as Domain;

function show() {
  vi.spyOn(api, "codeGraph").mockResolvedValue({ provider: "none", url: "", status: null, anchors: null });
  render(
    <MemoryRouter>
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <Boundary domain={domain} />
      </QueryClientProvider>
    </MemoryRouter>,
  );
}

afterEach(() => vi.restoreAllMocks());

test("shows the classes and methods the domain owns, found from its clusters, and what is contested", () => {
  show();
  expect(screen.getByDisplayValue("com.acme.all.LoanDao")).toBeInTheDocument();
  expect(screen.getByDisplayValue("com.acme.all.CommonService#loan1")).toBeInTheDocument();
  expect(screen.getByText(/2 classes and methods were found from code map clusters c2/)).toBeInTheDocument();
  expect(screen.getByRole("alert")).toHaveTextContent("com.acme.all.CommonService#check");
});

test("saves owned classes and methods with the rest of the boundary", async () => {
  const update = vi.spyOn(api, "updateDomain").mockResolvedValue(domain);
  show();
  fireEvent.change(screen.getByDisplayValue("com.acme.all.CommonService#loan1"), {
    target: { value: "com.acme.all.CommonService#loan1\ncom.acme.all.CommonService#check" },
  });
  fireEvent.click(screen.getByRole("button", { name: "Save boundary" }));
  await waitFor(() => expect(update).toHaveBeenCalled());
  expect(update.mock.calls[0][1]).toMatchObject({
    owned_classes: ["com.acme.all.LoanDao"],
    owned_methods: ["com.acme.all.CommonService#loan1", "com.acme.all.CommonService#check"],
  });
});
