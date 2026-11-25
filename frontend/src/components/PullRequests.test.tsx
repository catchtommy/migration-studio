import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { PullRequestRow } from "./PullRequests";
import { parsePlatforms } from "../pages/ProjectSettingsPage";
import type { RunPullRequest } from "../lib/api";

const merged: RunPullRequest = {
  repo: "monolith",
  name: "iprompt",
  pull_request: {
    platform: "gitlab",
    id: 5,
    url: "https://gitlab.bank.local/bank/iprompt/-/merge_requests/5",
    state: "open",
    draft: true,
    source_branch: "migration/loan/approve",
    target_branch: "main",
    title: "Draft: Migrate",
    merge_sha: null,
  },
  checks: [
    { name: "build: build", state: "passed", url: "https://ci/1", description: "" },
    { name: "test: archunit", state: "failed", url: null, description: "2 violations" },
  ],
  summary: "failed",
  error: null,
};

describe("PullRequestRow", () => {
  it("links the merge request and lists its checks", () => {
    render(<PullRequestRow pr={merged} canOpen opening={false} onOpen={() => {}} />);
    expect(screen.getByRole("link", { name: "Merge request !5" })).toHaveAttribute("href", merged.pull_request!.url);
    expect(screen.getByText(/migration\/loan\/approve → main · draft/)).toBeInTheDocument();
    expect(screen.getByText("Checks failed")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "build: build" })).toHaveAttribute("href", "https://ci/1");
    expect(screen.getByText("(2 violations)")).toBeInTheDocument();
  });

  it("shows a merge on Azure DevOps", () => {
    const pr: RunPullRequest = {
      ...merged,
      pull_request: { ...merged.pull_request!, platform: "azure_devops", id: 17, state: "merged", merge_sha: "beefbeefbeef12" },
      checks: [],
      summary: "none",
    };
    render(<PullRequestRow pr={pr} canOpen opening={false} onOpen={() => {}} />);
    expect(screen.getByRole("link", { name: "Pull request #17" })).toBeInTheDocument();
    expect(screen.getByText(/merged as beefbeefbe/)).toBeInTheDocument();
  });

  it("says why one couldn't be opened and opens it on request", () => {
    const onOpen = vi.fn();
    const pr: RunPullRequest = { ...merged, pull_request: null, checks: [], summary: "none", error: "Couldn't open the pull request: add an access token" };
    render(<PullRequestRow pr={pr} canOpen opening={false} onOpen={onOpen} />);
    expect(screen.getByText(/add an access token/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Open it now" }));
    expect(onOpen).toHaveBeenCalled();
  });
});

describe("parsePlatforms", () => {
  it("reads host = platform lines and reports the others", () => {
    expect(parsePlatforms("git.bank.local = gitlab\n\nTFS.bank.local:8080: azure_devops\nnonsense\nx = github")).toEqual({
      value: { "git.bank.local": "gitlab", "tfs.bank.local:8080": "azure_devops" },
      invalid: ["nonsense", "x = github"],
    });
  });
});
