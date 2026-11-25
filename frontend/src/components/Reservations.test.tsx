import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it } from "vitest";
import { WaitingNote } from "./Reservations";

describe("WaitingNote", () => {
  it("says nothing when the run waits for nothing", () => {
    const { container } = render(<WaitingNote waiting={null} />);
    expect(container).toBeEmptyDOMElement();
  });

  it("names the run holding the files, with a link, and the files", () => {
    render(
      <MemoryRouter>
        <WaitingNote
          waiting={{
            reason: "2 file(s) it will change are held by loan/approve until its change is merged",
            files: ["src/Batch.java", "src/Loan.java"],
            runs: [{ id: "r1", domain: "loan", operation: "approve", status: "awaiting_approval" }],
            since: "2026-11-25T10:00:00Z",
            retry_at: "2026-11-25T10:01:00Z",
          }}
        />
      </MemoryRouter>,
    );
    expect(screen.getByText(/held by loan\/approve until its change is merged\./)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "loan/approve" })).toHaveAttribute("href", "/runs/r1");
    expect(screen.getByText(/src\/Batch.java, src\/Loan.java/)).toBeInTheDocument();
  });

  it("shows a code graph behind main", () => {
    render(<WaitingNote waiting={{ reason: "The code graph is 3 commit(s) behind main (a → b); it was asked to sync", files: [], runs: [], since: "", retry_at: "" }} />);
    expect(screen.getByText(/3 commit\(s\) behind main/)).toBeInTheDocument();
  });
});
