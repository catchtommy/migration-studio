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
