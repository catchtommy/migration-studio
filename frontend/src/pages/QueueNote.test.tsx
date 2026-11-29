import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { QueueNote } from "./RunPage";

describe("QueueNote", () => {
  it("says nothing when the run has no job for the workers", () => {
    const { container } = render(<QueueNote queue={null} />);
    expect(container).toBeEmptyDOMElement();
  });

  it("shows the run's place in the queue", () => {
    render(<QueueNote queue={{ status: "queued", position: 2, worker: null, attempts: 0 }} />);
    expect(screen.getByText("Waiting for an agent worker (2nd in the queue)")).toBeInTheDocument();
  });

  it("says a run given back is continued from its last finished step", () => {
    render(<QueueNote queue={{ status: "queued", position: 1, worker: null, attempts: 1 }} />);
    expect(screen.getByText(/continuing from the last finished step/)).toBeInTheDocument();
  });

  it("says when no worker is running at all", () => {
    render(<QueueNote queue={{ status: "queued", position: 1, worker: null, attempts: 0, workers: 0 }} />);
    expect(screen.getByRole("alert")).toHaveTextContent("none is running: start one with python -m app.worker");
  });

  it("names the worker executing it", () => {
    render(<QueueNote queue={{ status: "claimed", position: null, worker: "vm1-4242", attempts: 1 }} />);
    expect(screen.getByText("On agent worker vm1-4242")).toBeInTheDocument();
  });
});
