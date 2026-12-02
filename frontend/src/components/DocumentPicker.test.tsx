import { fireEvent, render, screen } from "@testing-library/react";
import { useState } from "react";
import type { ArtifactSummary } from "../lib/api";
import { chosen, DocumentPicker, shortPath, type DocumentChoice } from "./DocumentPicker";

const doc = (id: number, path: string, kind = "yaml"): ArtifactSummary => ({
  id, stage: "integration_design", attempt: 1, name: path.split("/").pop()!, path, kind, created_at: "", updated_at: "",
});
const DOCS = [
  doc(1, ".migration/loan/approve/integration-design.md", "markdown"),
  doc(2, ".migration/loan/approve/integration-decisions.yaml"),
  doc(3, ".migration/loan/approve/contracts/loan.approved.yaml"),
];

function Harness({ onChoice }: { onChoice?: (c: DocumentChoice) => void }) {
  const [value, setValue] = useState<DocumentChoice>("all");
  return (
    <>
      <DocumentPicker docs={DOCS} value={value} onChange={(c) => (setValue(c), onChoice?.(c))} />
      <ul aria-label="shown">{chosen(DOCS, value).map((d) => <li key={d.id}>{d.path}</li>)}</ul>
    </>
  );
}

test("shortPath drops the run's documents folder", () => {
  expect(shortPath(".migration/loan/approve/contracts/a.yaml")).toBe("contracts/a.yaml");
  expect(shortPath("README.md")).toBe("README.md");
});

test("shows all documents until one is picked", () => {
  render(<Harness />);
  expect(screen.getByRole("button", { name: "Choose a document" })).toHaveTextContent("All documents (3)");
  expect(screen.getByLabelText("shown").children).toHaveLength(3);
});

test("search filters and a click picks one document", () => {
  render(<Harness />);
  fireEvent.click(screen.getByRole("button", { name: "Choose a document" }));
  fireEvent.change(screen.getByRole("combobox", { name: "Search documents" }), { target: { value: "contracts" } });
  const options = screen.getAllByRole("option");
  expect(options).toHaveLength(1);
  fireEvent.click(options[0]);
  expect(screen.getByLabelText("shown").children).toHaveLength(1);
  expect(screen.getByLabelText("shown")).toHaveTextContent("contracts/loan.approved.yaml");
  expect(screen.queryByRole("listbox")).toBeNull();
});

test("keyboard: arrows move, Enter picks, no match says so", () => {
  const picked: DocumentChoice[] = [];
  render(<Harness onChoice={(c) => picked.push(c)} />);
  fireEvent.click(screen.getByRole("button", { name: "Choose a document" }));
  const search = screen.getByRole("combobox", { name: "Search documents" });
  fireEvent.keyDown(search, { key: "ArrowDown" }); // past "All documents" to the first document
  fireEvent.keyDown(search, { key: "Enter" });
  expect(picked).toEqual([1]);
  fireEvent.click(screen.getByRole("button", { name: "Choose a document" }));
  fireEvent.change(screen.getByRole("combobox", { name: "Search documents" }), { target: { value: "nothing-like-this" } });
  expect(screen.getByText(/No document matches/)).toBeInTheDocument();
});

test("each document says what it is, under its name and as a tooltip", () => {
  const docs = [doc(1, ".migration/client/x/functional-allocation.yaml"), doc(2, ".migration/client/x/notes.txt", "text")];
  render(<DocumentPicker docs={docs} value="all" onChange={() => {}} />);
  fireEvent.click(screen.getByRole("button", { name: "Choose a document" }));
  const option = screen.getByRole("option", { name: /functional-allocation\.yaml/ });
  expect(option).toHaveTextContent("Where each functionality goes once migrated");
  expect(option.getAttribute("title")).toMatch(/Used: Approved \(and changed if needed/);
  expect(screen.getByRole("option", { name: /notes\.txt/ }).getAttribute("title")).toBeNull(); // nothing to say
});

test("a design's documents are listed under headings, in heading order", () => {
  const g = (id: number, path: string, group: ArtifactSummary["group"]) => ({ ...doc(id, `.migration/loan/approve/${path}`), group });
  const docs = [
    g(1, "contracts/events/loan.approved.yaml", "events"),
    g(2, "domain-design.md", "documents"),
    g(3, "orchestrator-openapi.yaml", "orchestrated-api"),
    g(4, "contracts/other-domains/customer.get-kyc.yaml", "other-domains"),
    g(5, "openapi.yaml", "domain-api"),
  ];
  render(<DocumentPicker docs={docs} value="all" onChange={() => {}} />);
  fireEvent.click(screen.getByRole("button", { name: "Choose a document" }));
  const items = screen.getByRole("listbox").querySelectorAll("li");
  const label = (li: Element) => (li.getAttribute("role") === "option" ? li.querySelector("span span")?.textContent : li.textContent);
  expect([...items].map(label)).toEqual([
    "All documents (5)",
    "Design documents", "domain-design.md",
    "Domain API", "openapi.yaml",
    "Orchestrated API", "orchestrator-openapi.yaml",
    "Events", "loan.approved.yaml",
    "Other-domain APIs (temporary in the monolith)", "customer.get-kyc.yaml",
  ]);
  expect(screen.getAllByRole("option")).toHaveLength(6); // headings aren't options
});

test("no headings when every document is in one group", () => {
  render(<DocumentPicker docs={DOCS} value="all" onChange={() => {}} />);
  fireEvent.click(screen.getByRole("button", { name: "Choose a document" }));
  expect(screen.queryByText("Design documents")).toBeNull();
});
