import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { vi } from "vitest";
import { api, type CodeGraphState } from "../lib/api";
import { CodeGraphStatus } from "./ProjectSettingsPage";

vi.mock("../lib/hooks", () => ({ useCan: () => true }));

const state: CodeGraphState = {
  provider: "http",
  url: "http://codebrain:8080",
  status: { available: true, message: "", ui_url: null, repos: [{ repo_id: "monolith", role: "monolith", synced_sha: "3143a43b494db149", status: "synced" }] },
  anchors: {
    report: {
      registered: 4,
      graph_sha: "3143a43b49",
      unresolved: [{ feature: { domain: "loan", key: "create-loan" }, domain: "loan", value: "Gone.go", reason: "no such entry point in the code" }],
    },
    error: null,
    updated_at: "2026-11-25T10:00:00",
  },
};

function renderStatus() {
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <CodeGraphStatus />
    </QueryClientProvider>,
  );
}

test("shows each repository's synced commit and what matched no code", async () => {
  vi.spyOn(api, "codeGraph").mockResolvedValue(state);
  renderStatus();
  expect(await screen.findByText("3143a43b49")).toBeInTheDocument();
  expect(screen.getByText(/4 domain and feature anchor\(s\) registered; 1 matched no code/)).toBeInTheDocument();
  expect(screen.getByText("Gone.go")).toBeInTheDocument();
  expect(screen.getByText(/loan \/ create-loan/)).toBeInTheDocument();
});

test("registers the domains and features on request and shows a failed registration", async () => {
  vi.spyOn(api, "codeGraph").mockResolvedValue({ ...state, anchors: null });
  const connect = vi.spyOn(api, "connectCodeGraph").mockResolvedValue({
    ...state,
    anchors: { ...state.anchors!, report: { ...state.anchors!.report!, unresolved: [] }, error: "The code graph didn't answer (HTTP 500)" },
  });
  renderStatus();
  expect(await screen.findByText(/haven't been registered with the code graph yet/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Register domains and features now" }));
  await waitFor(() => expect(connect).toHaveBeenCalled());
  expect(await screen.findByText(/all matched the code/)).toBeInTheDocument();
  expect(screen.getByText(/Last registration failed: The code graph didn't answer \(HTTP 500\)/)).toBeInTheDocument();
});

test("says when the code graph doesn't answer", async () => {
  vi.spyOn(api, "codeGraph").mockResolvedValue({ ...state, status: { available: false, message: "HTTP 401", repos: [], ui_url: null } });
  renderStatus();
  expect(await screen.findByText(/The code graph didn't answer: HTTP 401/)).toBeInTheDocument();
});

test("tests the connection and says what it found", async () => {
  vi.spyOn(api, "codeGraph").mockResolvedValue(state);
  const check = vi.spyOn(api, "checkCodeGraph").mockResolvedValueOnce({ url: "http://codebrain:8080", reachable: true, token_accepted: true, contract_version: "1.3.0", milliseconds: 12, message: "" })
    .mockResolvedValueOnce({ url: "http://codebrain:8080", reachable: true, token_accepted: false, contract_version: null, milliseconds: 9, message: "The token wasn't accepted (HTTP 401)" });
  renderStatus();
  fireEvent.click(await screen.findByRole("button", { name: "Test connection" }));
  expect(await screen.findByText("Reachable in 12 ms · token accepted · contract 1.3.0")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Test connection" }));
  expect(await screen.findByText(/The token wasn't accepted \(HTTP 401\)/)).toBeInTheDocument();
  expect(check).toHaveBeenCalledTimes(2);
});

test("syncs a repository now, shows why a sync failed, and its coverage figures", async () => {
  const failed = { ...state, status: { ...state.status!, repos: [...state.status!.repos, { repo_id: "loan-service", role: "service", domain: "loan", synced_sha: null, status: "failed", message: "Couldn't clone: auth" }] } };
  vi.spyOn(api, "codeGraph").mockResolvedValue(failed);
  const sync = vi.spyOn(api, "syncCodeGraphRepo").mockResolvedValue({ accepted: true });
  const coverage = vi.spyOn(api, "codeGraphCoverage").mockResolvedValue({
    available: true, message: "", repo_id: "monolith", sha: "3143a43b494db149",
    metrics: [{ key: "calls", label: "Calls into the application's own code resolved", value: "93.4% of 5120" }],
    not_read_yet: [{ what: "Tiles definitions", files: 3 }],
  });
  renderStatus();
  expect(await screen.findByText("Couldn't clone: auth")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Coverage of loan-service" })).toBeDisabled(); // nothing indexed yet
  fireEvent.click(screen.getByRole("button", { name: "Sync loan-service now" }));
  await waitFor(() => expect(sync).toHaveBeenCalledWith("loan-service"));
  fireEvent.click(screen.getByRole("button", { name: "Coverage of monolith" }));
  expect(await screen.findByText("93.4% of 5120")).toBeInTheDocument();
  expect(screen.getByText("Tiles definitions: 3 file(s)")).toBeInTheDocument();
  expect(coverage).toHaveBeenCalledWith("monolith");
});
