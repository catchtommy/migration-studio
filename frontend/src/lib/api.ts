export type RunStatus = "pending" | "running" | "awaiting_input" | "awaiting_approval" | "changes_requested" | "awaiting_branches" | "awaiting_commit" | "completed" | "failed";

export interface StageDef {
  key: string;
  title: string;
  kind: "agent" | "gate";
  description: string;
  reviews: string[];
  uses?: string[] | null;
  include_content?: boolean;
  code?: StepCode | null;
  checklist?: string[]; // gates: items the approver ticks before approving
}

export type Scope = "operation" | "domain" | "monolith";
export const SCOPE_LABELS: Record<Scope, string> = {
  operation: "Migration of one feature",
  domain: "Feature listing of one domain",
  monolith: "Bounded contexts of the whole monolith",
};

/** Reserved names of discovery runs (see backend app/discovery_store.py). */
export const MONOLITH = "_monolith";
export const FEATURES_OP = "_features";

export interface Run {
  id: string;
  domain: string;
  operation: string;
  scope: Scope; // operation: a migration of one feature; domain / monolith: discovery
  workflow: string | null;
  workflow_stages: StageDef[];
  status: RunStatus;
  current_stage: string | null;
  branch: string | null; // the feature branch
  base_branch: string | null; // the branch it was cut from (null: the repository's default branch)
  repository: string | null; // the monolith's, at the workspace root
  repositories: { key: string; name: string; url: string; kind?: string | null; base_branch: string | null; path: string; base_sha?: string | null }[] | null; // the others (base_sha: checked out)
  legacy: { url: string; branch: string; sha: string; subject?: string } | null; // the shared read-only monolith it reads
  delivery: Delivery | null;
  error: string | null;
  created_at: string;
  updated_at: string;
}

/** A run as the runs list gives it (polled by the dashboard): without its repositories, delivery and error. */
export type RunSummary = Pick<Run, "id" | "domain" | "operation" | "scope" | "workflow" | "workflow_stages" | "status" | "current_stage" | "created_at" | "updated_at">;

/** Committing a run's code: whether it will be reviewed and committed, then what was committed to each repository. */
export interface Delivery {
  commit?: boolean;
  repos?: Record<string, RepoDelivery>;
  docs?: { sha: string; branch: string; repository: string; published: string[]; by: string; at: string }; // AS-IS docs published to the monolith
}

export interface RepoDelivery {
  name?: string;
  repository?: string;
  status?: "pushed" | "skipped";
  sha?: string;
  branch?: string;
  base_branch?: string;
  files?: string[];
  message?: string;
  by?: string;
  at?: string;
  compare_url?: string | null;
  history?: { sha: string; branch: string; at: string; by: string }[];
  pull_request?: PullRequest; // the draft merge/pull request opened after the push (GitLab, Azure DevOps)
  pull_request_error?: string; // why it couldn't be opened
}

export interface PullRequest {
  platform: "gitlab" | "azure_devops";
  id: number;
  url: string;
  state: "open" | "merged" | "closed";
  draft: boolean;
  source_branch: string;
  target_branch: string;
  title: string;
  merge_sha: string | null;
  checked_at?: string;
}

export interface PullRequestCheck {
  name: string;
  state: "pending" | "running" | "passed" | "failed" | "cancelled" | "skipped";
  url: string | null;
  description: string;
}

/** A run's pull request in one repository, with its pipelines' checks as the platform reports them now. */
export interface RunPullRequest {
  repo: string;
  name: string;
  pull_request: PullRequest | null;
  checks: PullRequestCheck[];
  summary: "none" | "running" | "passed" | "failed";
  error: string | null;
}

/** A step about to change code in a repository for the first time in the run: its branches to confirm. */
export interface PendingBranches {
  stage: string;
  stage_title: string;
  feature_branch: string;
  // base_behind: commits of the base branch (as last fetched) the run's checkout doesn't have yet; null when unknown
  repository: { key: string; name: string; url: string; base_branch: string | null; checked_out: boolean; default_branch: string | null; base_behind?: number | null };
  existing_branch?: { in_run: boolean; message: string } | null; // the feature branch already exists there
}

/** Where a new migration works, for the New migration form: the feature branch, cut in each repository. */
export interface GitPlan {
  commit: boolean;
  feature_branch: string;
  repositories: PlanRepository[];
}

export interface PlanRepository {
  key: string; // "monolith" for the project's monolith
  name: string;
  url: string;
  root: boolean;
  base_branch: string;
  steps: string[]; // the steps that change code in it
  default_branch: string | null;
  feature_branch_exists: boolean | null;
  base_branch_exists: boolean | null;
}

/** One of a finished run's repositories, for the review. */
export interface RunRepository {
  key: string;
  name: string;
  url: string;
  base_branch: string | null;
  root: boolean;
  changed: boolean;
  pending: boolean; // code changes not committed yet
  delivery: RepoDelivery | null;
}

export type ConflictKind = "content" | "deleted_here" | "deleted_there" | "binary";

export interface ChangedFile {
  path: string;
  status: "A" | "M" | "D" | string;
  document: boolean;
  binary: boolean;
  upstream_changed: boolean;
  conflict: ConflictKind | null;
  additions: number | null;
  deletions: number | null;
  same_in_git?: boolean; // already on the feature branch in git exactly so: nothing new to commit
  undo?: boolean; // code pushed before a fresh re-run (or a redo) that the run no longer has: committing it undoes it in git
}

export interface RunChanges {
  key: string;
  name: string;
  repository: string;
  base_branch: string;
  feature_branch: string;
  base_sha: string;
  head_sha: string;
  latest_sha: string;
  behind: number;
  remote_branch: string | null;
  previous: RepoDelivery | null;
  warning: string | null;
  message: string;
  files: ChangedFile[]; // only files that differ from the feature branch in git
  unchanged_in_git?: number; // files the run changed that are already in git as they are (feature or base branch): not listed
  conflicts: number;
}

export interface ChangedFileDetail extends ChangedFile {
  too_large: boolean;
  original: string | null; // where the run started
  ours: string | null; // the run's version
  theirs: string | null; // the latest base branch's, when it changed the file too
  merged: string | null; // the merge of the two, with conflict markers when they conflict
  in_git: boolean; // the run has pushed its feature branch: what this commit changes is relative to it
  pushed: string | null; // the file on the feature branch in git (null: not there yet)
}

export type Resolution = { content: string } | { use: "ours" | "theirs" } | { delete: true };

export interface AccountGit {
  name: string;
  email: string;
  default_name: string;
  credentials: { id: number; host: string; username: string; updated_at: string }[];
}

/** How a rejected step re-runs: "amend" makes only the requested change, in place, keeping the rest (and the steps
 * after it, up to the gate); "redo" starts the step over from where it began. */
export type RerunScope = "amend" | "redo";

export interface StageExecution {
  id: number;
  stage: string;
  attempt: number;
  status: "running" | "completed" | "failed" | "awaiting_approval" | "approved" | "rejected";
  start_sha: string | null;
  end_sha: string | null;
  feedback: string | null;
  error: string | null;
  rerun?: boolean | null; // re-ran a completed step in place ("Re-run from here")
  checklist?: ChecklistTick[] | null; // gates: the checklist items ticked at this attempt
  usage?: StepUsage | null; // the AI tokens the attempt used (null: no model call)
  inputs?: StepInput[] | null; // the earlier documents it was given (only with runs.inspect; null: not recorded)
  started_at: string;
  finished_at: string | null;
}

/** An earlier document a step attempt was given, and which attempt of which step wrote it. */
export interface StepInput {
  path: string;
  stage: string;
  stage_title: string;
  attempt: number;
  artifact_id: number | null;
  newer_attempt: number | null; // that step has a newer completed attempt than the one used
  changed: boolean; // changed since this step's previous attempt
}

/** The full prompt a step attempt's agent was given, as recorded when it started. */
export interface StepPrompt {
  system: string; // instructions, with shared texts filled in, and the Guardrails section
  brief: string; // the task message: documents, domain guidance, notes, answers
  tools: string[];
  mode: string | null;
  provider: string | null;
}

/** One file's share of a step's tokens: the output tokens of the responses that wrote it. */
export interface FileUsage {
  output_tokens: number;
  writes: number;
  size_tokens?: number; // the document's size, about four characters a token
}

/** The AI tokens of one step attempt, as the provider reported them. */
export interface StepUsage {
  calls: number;
  input_tokens: number;
  output_tokens: number;
  cache_read_tokens: number;
  cache_write_tokens: number;
  models: string[];
  documents: Record<string, FileUsage>;
  code: Record<string, FileUsage>;
}

export interface ChecklistTick {
  item: string;
  by: string;
  at: string;
}

/** An item of the checklist of the gate a run waits at. */
export interface ChecklistItem {
  item: string;
  done: boolean;
  by: string | null;
  at: string | null;
}

export interface Approval {
  id: number;
  gate: string;
  decision: "approve" | "reject";
  target_stage: string | null;
  comments: string | null;
  reviewer: string;
  created_at: string;
}

export interface AgentInputs {
  paths: string[];
  notes: string;
  repository?: string; // a domain's input for an agent whose step changes code: where (the monolith included)
  base_branch?: string; // and from which branch ("" the repository's default)
}

export interface WaitingOn {
  reason: string;
  files: string[];
  runs: { id: string; domain: string; operation: string; status: string }[];
  since: string;
  retry_at: string;
}

/** A monolith file a run holds until its change is merged. */
export interface Reservation {
  path: string; // a file, or a folder ending in "/"
  reason: string;
  repository: string;
  since: string;
}

export interface RunQueueState {
  status: "queued" | "claimed";
  position: number | null;
  worker: string | null;
  attempts: number;
  workers?: number; // agent workers running now (0: none is, so nothing will take the run)
  since?: string;
}

export interface RunDetail extends Run {
  workspace: string | null;
  inputs: (AgentInputs & { from_scratch?: boolean }) | null; // from_scratch: a feature listing ignoring the current list
  stages: StageExecution[];
  approvals: Approval[];
  pending_gate: { gate: string; reviews: string[]; checklist?: ChecklistItem[] } | null;
  pending_branches: PendingBranches | null; // awaiting_branches: confirm before a step changes code
  pending_commit: { stage: string; stage_title: string; repository: { key: string; name: string; url: string }; warnings?: string[] } | null; // awaiting_commit right after a step
  pending_rerun: { gate: string; target_stage: string; comments: string | null; scope?: RerunScope } | null; // rejection held for amendments
  base_sha: string | null; // the monolith commit the run started from
  monolith_behind: number | null; // commits the base branch has gained since (as last fetched), docs folder aside
  workflow_update: WorkflowUpdate | null; // the run's workflow changed since it started: what updating it would do
  stopping?: boolean; // an admin asked the working run to stop: its agent ends at its next step
  // Where it executes (STUDIO_RUN_MODE=db): "api", "queued" (waiting for an agent worker) or "worker:<id>"
  executor?: string | null;
  // Its job for the agent workers while one is open: position 1 = next to be taken
  queue?: RunQueueState | null;
  // What its next step that changes code waits for: monolith files another run holds, a code graph behind main
  waiting_on?: WaitingOn | null;
  rerun_blocked?: Record<string, string>; // top down: steps that can't be re-run yet, with the reason (an earlier step failed)
  functional_coverage?: FunctionalCoverage | null; // at a gate and once done: the functional specification's coverage
  // a change to an approved step asked for while the run works: applied when the working step stops
  pending_change?: { stage: string; notes: string; follow: string[]; by: string; at: string } | null;
  changeable?: Record<string, string>; // the steps "Change this step" applies to (key -> title)
  last_event_id?: number; // the newest audit event this state includes: refreshed only for later ones
}

/** The functional specification's coverage (app/functional_spec.py report): a report, never a block. */
export type FunctionalCoverage =
  | { available: false; message: string }
  | {
      available: true;
      ids: {
        id: string;
        kind: "FR" | "BR" | "MSG";
        owner: string | null; // domain | orchestrator | other domain | ui unchanged (Modulith design's allocation)
        scenarios: string[];
        // superseded_by: the service its code was lifted into reports the evidence now (this row is the earlier step's)
        covered_by: { step: string; title: string; by: string; outside_owner: boolean; counts?: boolean; superseded_by?: string }[];
        not_covered: { step: string; title: string; by: string; reason: string }[];
        gap: boolean; // not covered for its owner (a requirement: by its owner's acceptance suite), though one has reported
        counted: boolean; // covered by a step that counts for its owner
        proven_by_owner_suite: boolean; // a requirement proven by its owner's black-box acceptance suite
      }[];
      summary: Record<"FR" | "BR" | "MSG", { total: number; covered: number }>;
      reported_by: { step: string; title: string }[];
      gaps: string[];
      without_scenario: string[];
      analysis_problems: string[]; // Analysis's required checks, on the documents as they are now
      allocation_problems: string[];
      wording: string[]; // technical words in the business users' document (a heuristic)
    };

/** What bringing a waiting run up to date with its workflow would change (step titles), or why it can't. */
export interface WorkflowUpdate {
  added?: string[];
  removed?: string[];
  changed?: string[];
  missed?: string[]; // new steps before the point the run has reached: this run won't run them
  reordered?: boolean;
  blocked?: string; // the upcoming steps can't follow the workflow (a re-run still can)
  agents_changed?: string[]; // completed steps whose agent (or a shared text it uses) changed since they ran
  rerun?: { from: string; title: string; reasons: string[] }; // a re-run that brings the run up to date
}

/** The server's copy of a project's monolith repository, shared by its runs. */
export interface RepositoryStatus {
  url: string;
  branch: string;
  cloned: boolean;
  fetching: boolean;
  fetched_at: string | null;
  default_branch: string | null;
  head: { sha: string; subject: string; author: string; date: string } | null;
  error: string | null;
  legacy: { sha: string; branch: string; subject: string; at: string } | null; // the shared read-only copy new runs read
}

export interface ArtifactSummary {
  id: number;
  stage: string;
  attempt: number;
  name: string;
  path: string;
  kind: string;
  created_at: string;
  updated_at: string;
  /** What the document is, for listing a design's documents under headings (backend app/document_groups.py). */
  group?: DocumentGroup | null;
}

export type DocumentGroup = "documents" | "audit" | "domain-api" | "orchestrated-api" | "events" | "other-domains" | "commands" | "contracts";

/** A text several agents' instructions include as a placeholder, `{{key}}`, filled in when a step starts. */
export interface SharedText {
  key: string;
  title: string;
  description: string;
  text: string;
  builtin: boolean; // shipped with the studio: it has a default to reset to
  customised: boolean; // differs from that default
  used_by: string[]; // titles of the agents whose instructions include it
  updated_by: string | null;
  updated_at: string | null;
}

/** Placeholders of shared texts, as the backend reads them (app/shared_texts.py PLACEHOLDER). */
const PLACEHOLDER = /\{\{\s*([a-z][a-z0-9_]*)\s*\}\}/g;

/** The shared-text keys the instructions include, each once, in order of first use. */
export function placeholders(instructions: string): string[] {
  return [...new Set([...instructions.matchAll(PLACEHOLDER)].map((m) => m[1]))];
}

/** The instructions with every known placeholder filled in (unknown ones are left as they are), as the agent gets them. */
export function expandPlaceholders(instructions: string, texts: Record<string, string>): string {
  return instructions.replace(PLACEHOLDER, (whole, key: string) => texts[key] ?? whole);
}

/** A run that keeps a workflow or agent from being deleted. */
export interface UsingRun {
  id: string;
  project: string;
  domain: string;
  operation: string;
  status: string;
}

/** What deleting a workflow would affect; `blocked` says why it can't be deleted yet. */
export interface WorkflowUsage {
  name: string;
  steps: number;
  runs: UsingRun[];
  copies: string[]; // projects with their own copy (deleted with a shared workflow)
  defaults: string[]; // domains defaulting to it
  blocked: string | null;
}

/** What deleting an agent would affect; `blocked` says why it can't be deleted yet. */
export interface AgentUsage {
  title: string;
  workflows: { name: string; library: string }[]; // library: "shared" or the project's key
  runs: UsingRun[];
  copies: string[];
  blocked: string | null;
}

export interface Artifact extends ArtifactSummary {
  content: string;
}

export interface AuditEvent {
  id: number;
  stage: string | null;
  kind: "log" | "status" | "artifact" | "approval" | "error" | "question" | "answer";
  message: string;
  created_at: string;
}

export interface Question {
  id: number;
  stage: string;
  attempt: number;
  question: string;
  options: string[] | null;
  status: "open" | "answered" | "cancelled";
  answer: string | null;
  answered_by: string | null;
  created_at: string;
  answered_at: string | null;
}

export interface AgentInput {
  title: string;
  description: string;
  mode: "stub" | "llm";
  model: string;
  effort: string;
  jdk: "legacy" | "modern";
  instructions: string;
  tools: string[];
  outputs: string[];
  max_turns: number;
  checks: string[]; // e.g. "boundary"
  guardrails: string; // this agent's own, in plain words
}

export type Library = "shared" | "project"; // the library every project uses, or this project's own/copy

export interface Agent extends AgentInput {
  key: string;
  builtin: boolean;
  scope: Library;
  customised: boolean; // this project's copy of a shared agent
  release_status?: ReleaseStatus | null; // built-in agents against this release's default
  created_at: string;
  updated_at: string;
}

/** A built-in agent against this release's default (app/agent_store.py release_status). */
export type ReleaseStatus = "current" | "older-default" | "edited";

/** A built-in agent against this release's default, field by field (lists one item per line). */
export interface AgentComparison {
  key: string;
  title: string;
  status: ReleaseStatus;
  scope: Library;
  updated_at: string;
  fields: { field: string; stored: string; default: string; same: boolean }[];
}

/** Fields read from agent.md text; only those the text sets are present. */
export type ParsedAgentFile = Partial<AgentInput> & { instructions: string; warnings: string[] };

/** True when text starts with agent.md frontmatter (a pasted agent.md file). */
export const looksLikeAgentMd = (text: string) => /^\s*---[ \t]*\n[\s\S]*?\n---[ \t]*(\n|$)/.test(text);

export interface WorkflowStep {
  kind: "agent" | "gate";
  key: string;
  title?: string;
  description?: string;
  reviews?: string[];
  checklist?: string[]; // gates: items the approver ticks before approving
  uses?: string[] | null; // agents: earlier agent steps whose output they get; null = all of them
  include_content?: boolean;
  code?: StepCode | null; // agents: the step changes code, in this repository; null = documents only
}

/** Where an agent step changes code: the project's monolith (repository ""), or another repository whose URL can
 * contain {domain} (e.g. each domain's microservice), from its base branch. */
export interface StepCode {
  changes_code: boolean; // the repository and its base branch are each domain's (Agent inputs)
}

export interface Workflow {
  key: string;
  name: string;
  description: string;
  scope: Scope;
  steps: WorkflowStep[];
  stages: StageDef[];
  runs: number;
  library: Library;
  customised: boolean; // this project's copy of a shared workflow
  owner?: string | null; // browsing workflows beyond this project: the project it belongs to (null: shared)
  git: WorkflowGit;
  created_at: string;
  updated_at: string;
}

/** A workflow's code changes: review and commit them at the end; where; the feature branch's name. */
export interface WorkflowGit {
  commit: boolean;
  branch_pattern: string; // {domain} {feature} {run} {date}; it names {feature} or {run}: each feature on its own branch
}

export interface AgentCatalog {
  provider: "copilot" | "claude";
  models: string[];
  efforts: string[];
  tools: { name: string; description: string }[];
}

export interface Domain {
  key: string;
  name: string;
  description: string;
  context: string;
  agent_inputs: Record<string, AgentInputs>;
  default_workflow: string | null;
  owned_tables: string[] | null;
  owned_packages: string[] | null;
  // classes and "Class#method" of classes split between domains, found from the code map's clusters (editable)
  owned_code?: { classes?: string[]; methods?: string[]; contested?: string[]; derived?: { sha: string; clusters: string[]; items: string[] } } | null;
  direct_calls?: string[] | null;
  migration_order?: number | null; // 1 first; null: not placed in the migration order yet (listed after)
  workflows?: { key: string; name: string; agents: string[]; code_agents: string[]; when_needed?: string[]; monolith_agents?: string[]; repository_from?: Record<string, string>; hints?: Record<string, string> }[]; // the workflows this domain uses; when_needed: code agents skipped for domain-only features; hints: which repository an agent's is
  /** Names earlier features gave the domain's modules or services after themselves: renamed to the domain's on that
   * feature's branch (its step re-run) before it is merged. */
  created_at: string;
  updated_at: string;
}

export interface DomainSummary extends Domain {
  runs: number; // migration runs
  completed: number;
  features: number;
}

export interface RunBrief {
  id: string;
  status: RunStatus;
  current_stage: string | null;
  created_at: string;
}

export interface FeatureInput {
  name?: string;
  description?: string;
  entry_points?: string[];
  tables?: string[];
  calls?: string[];
}

export interface Feature {
  key: string;
  domain: string;
  name: string;
  description: string;
  entry_points: string[];
  tables: string[];
  calls: string[]; // other domains it reaches into
  used_by?: { domain: string; entry_point: string }[]; // entry points outside the domain that use it ("external" too)
  run_id: string | null; // discovery run that listed it; null when added by hand
  missing_from_latest: boolean; // kept because it is being migrated or was moved here, though the latest list dropped it
  moved_from?: string[]; // domains it was moved out of
  migration: RunBrief | null; // latest migration run
  created_at: string;
  updated_at: string;
}

/** A move of features to another domain, as far as the user has adjusted it. `tables`/`packages` undefined: the suggestion. */
export interface MoveRequest {
  features: string[];
  unticked: string[];
  target?: string;
  new_domain?: { key: string; name: string; description: string };
  tables?: string[];
  packages?: string[];
  skipped_references: string[];
}

export interface MoveReview {
  source: string;
  target: string;
  new_domain: boolean;
  blockers: string[]; // nothing can move until these clear
  features: (Pick<Feature, "key" | "name" | "description" | "entry_points" | "tables" | "calls" | "used_by"> & {
    ticked: boolean;
    blocked: string | null; // why it can't move
    migration: { id: string; status: string } | null;
  })[];
  tables: {
    table: string;
    owners: string[];
    moving_features: string[];
    remaining_features: string[];
    other_features: string[];
    selected: boolean;
    locked: boolean;
    note: string;
    group: "used" | "other"; // other: no moving feature uses it
  }[];
  packages: { package: string; selected: boolean }[];
  references: { id: string; description: string; selected: boolean }[];
  warnings: string[];
  check_by_hand: {
    calling_features: { domain: string; feature: string }[];
    dependencies: { source: string; interaction: string; contract: string | null; status: string }[];
    contracts: { key: string; status: string; consumers: string[]; matches_moved_feature: boolean }[];
    listing_paths: string[];
  };
  copied: { context: string; default_workflow: string | null; agent_inputs: Record<string, { paths: string[]; notes: string }> } | null;
  summary: { features: number; tables: string[]; staying_tables: string[] };
  fingerprint: string;
}

export interface DiscoveryOverview {
  bounded_contexts: RunBrief | null;
  contexts_inputs: AgentInputs | null; // paths and notes the latest bounded-contexts run was given
  contexts_approved: boolean;
  domains: { key: string; name: string; features: number; run: RunBrief | null }[];
  not_found: string[]; // domains the latest approved bounded contexts did not include
}

/** What a run covers, for headings: the whole monolith, a domain's feature list, or one feature. */
export function runSubject(run: Pick<Run, "domain" | "operation">): string {
  if (run.domain === MONOLITH) return "Whole monolith · bounded contexts";
  if (run.operation === FEATURES_OP) return `${run.domain} · feature list`;
  return `${run.domain} / ${run.operation}`;
}

export interface DomainUpdate {
  name?: string;
  description?: string;
  context?: string;
  agent_inputs?: Record<string, AgentInputs>;
  default_workflow?: string;
  owned_tables?: string[];
  owned_packages?: string[];
  owned_classes?: string[];
  owned_methods?: string[];
  direct_calls?: string[];
}

export type ContractStatus = "proposed" | "approved" | "provided-by-monolith" | "provided-by-service" | "deprecated";
export const CONTRACT_STATUSES: ContractStatus[] = ["proposed", "approved", "provided-by-monolith", "provided-by-service", "deprecated"];

export interface Contract {
  key: string;
  provider: string;
  kind: "api" | "event" | "command";
  name: string;
  version: string;
  description: string;
  spec: string | null;
  spec_path: string | null;
  consumers: string[];
  status: ContractStatus;
  run_id: string | null;
  created_at: string;
  updated_at: string;
}

export interface Dependency {
  id: number;
  run_id: string;
  interaction: string;
  source: string; // calls / consumes
  target: string; // provides
  kind: string;
  pattern: string;
  contract: string | null;
  status: string;
  summary: string;
  code_refs: string[];
  created_at: string;
  operation: string | null;
}

export interface DependencyMap {
  domains: string[];
  edges: { source: string; target: string; count: number; patterns: Record<string, number> }[];
  order: { domain: string; reason: string }[];
}

export interface OperationDocs {
  run: Run;
  artifacts: ArtifactSummary[];
}

export type Settings = Record<string, unknown>;

export interface CopilotStatus {
  available: boolean; // the Copilot runtime started
  signed_in: boolean;
  login: string | null;
  host: string | null;
  auth_type: string | null;
  message: string | null;
}

export interface LoginStep {
  kind: "awaiting" | "completed" | "error" | "input-required" | "needs-interaction" | "open-url";
  url: string | null;
  prompt: string | null;
  message: string | null;
  result: { status: "completed" | "declined" | "needs-plaintext-consent"; host: string | null; login: string | null } | null;
}

/** Where the studio keeps its files on the server. `source` "env": set by STUDIO_DATA_DIR, so it can't be changed here. */
export interface DataFolder {
  path: string;
  source: "env" | "settings" | "default";
}

export type DatabaseDialect = "postgresql" | "oracle" | "sqlite";

/** The studio's own database connection. `database` is the PostgreSQL database name, the Oracle service name or the
 * SQLite file. The password is never sent back; `has_password` says whether one is saved. */
export interface DatabaseConfig {
  dialect: DatabaseDialect;
  host: string;
  port: number | null;
  database: string;
  username: string;
  password?: string;
  options: Record<string, string>;
  oracle_client?: string; // Oracle Instant Client folder: thick mode; empty: thin mode
  has_password?: boolean;
}

export interface DatabaseStatus {
  configured: boolean;
  source: "env" | "file" | "default" | null; // env: STUDIO_DATABASE_URL; default: the existing data/studio.db
  dialect: DatabaseDialect | null;
  config: DatabaseConfig | null;
  version: string | null;
  copied_rows?: number | null;
}

export interface Project {
  key: string;
  name: string;
  description: string;
  runs: number;
  members: number;
  my_role: string | null; // null: not a member (global project admins see every project)
  member: boolean; // only members can open a project and its runs
  permissions: Permission[]; // what the signed-in user may do in it
  created_at: string;
  updated_at: string;
}

export type ProjectSettings = Record<string, string | number | boolean | Record<string, string>>; // git_platforms: host -> platform

/** The project's code graph (app/code_graph.py): its provider, each repository's synced commit, and what the last
 * registration of the domains and features said (what matched no code). */
export type CodeGraphRepo = { repo_id: string; role: string; domain?: string | null; synced_sha: string | null; status: string; message?: string };
/** The monolith's code clustered into candidate bounded contexts (the code graph's code map). */
export type CodeCluster = {
  id: string; hint: string[]; classes: number; cohesion: number | null; entry_points: number; entry_samples: string[];
  central: { name: string; fqn: string; citations: { path: string; start_line: number }[] }[];
  packages: { package: string; classes: number; of: number; whole: boolean }[];
  writes: string[]; writes_total: number; reads: string[]; reads_total: number;
  depends_on: { cluster: string; calls: number }[];
};
export type CodeMap = {
  available: boolean; message: string; graph_sha: string | null; repo_id: string; classes: number;
  clusters: CodeCluster[]; shared: { name: string; fqn: string; used_by: number }[]; shared_total: number;
  leftovers: number; contested_tables: { table: string; clusters: string[] }[];
  hubs?: { name: string; fqn: string; uses: number }[];
  god_classes?: { name: string; fqn: string; methods: number; clusters: { cluster: string; methods: number }[] }[];
  core_tables?: string[];
  stats?: { largest_share?: number | null; modularity?: number | null; hubs?: number; god_classes?: number; split_classes?: number };
};
/** Where the latest synced code no longer fits the approved domains and features (reviewed items aside). */
export type DriftItem = { key: string };
export type CodeDrift = {
  available: boolean; message: string; graph_sha: string | null; open?: number; known?: number;
  unowned_packages: (DriftItem & { package: string; classes: number })[];
  unowned_tables: (DriftItem & { table: string; written_by: string[] })[];
  broken_entry_points: (DriftItem & { domain: string; feature: string; value: string })[];
  uncovered_entry_points: (DriftItem & { domain: string; name: string; handler: string; handler_class: string; citations: { path: string }[] })[];
  foreign_writes: (DriftItem & { table: string; owner: string; written_by: string })[];
  /** A contract its provider is said to provide whose operation nothing answers there (code graph 1.9). */
  unserved_operations?: (DriftItem & { contract: string; provider: string; operation: string; expected_in: "service" | "monolith" })[];
  /** A call between domains no contract covers, or an internal API call nothing answers (endpoint null). */
  undeclared_calls?: (DriftItem & { caller: string; from_domain: string | null; to_domain: string | null; call: string; endpoint: string | null; citations: { path: string }[] })[];
};
/** The code map clusters a domain was found from (at the commit of that code map). */
export type DomainClusters = {
  available: boolean; message: string; domain: string; ids: string[]; sha: string | null; current_sha: string | null;
  stale: boolean; clusters: CodeCluster[]; missing: string[];
};
/** Testing the connection to the project's code graph. */
export type CodeGraphCheck = { url: string; reachable: boolean; token_accepted: boolean | null; contract_version: string | null; milliseconds: number | null; message: string };
/** How well the graph covers a repository at its synced commit (numbers only). */
export type CodeGraphCoverage = {
  available: boolean; message: string; repo_id: string; sha: string | null;
  metrics: { key: string; label: string; value: string }[];
  not_read_yet: { what: string; files: number }[];
};
export type UnresolvedAnchor = { feature: { domain: string; key: string } | null; domain: string | null; value: string; reason: string };
/** A fact of the code graph, citing the file and lines (repo, path, lines at a commit) it comes from. */
export interface GraphFact {
  kind: string;
  name: string;
  summary?: string;
  confidence?: "high" | "low";
  lifecycle?: "legacy" | "module" | "service" | "deprecated" | null;
  citations?: { repo: string; sha: string; path: string; start_line: number; end_line: number }[];
}

/** A domain's module endpoints (in the monolith) paired with its service's: what parity tests compare. */
export interface ModuleParity {
  available: boolean;
  message: string;
  domain: string;
  pairs: { route: string; module: GraphFact; service: GraphFact }[];
  module_only: GraphFact[];
  service_only: GraphFact[];
  module_state: "active" | "deprecated" | null;
}

/** A node of the code graph as the view shows it: `ref` names it ("<repo>:<id>") at the answer's commit. */
export interface GraphNode extends GraphFact {
  ref: string;
  fqn: string;
  repo: string;
  domain?: string | null;
  depth?: number | null;
  entry?: boolean;
}

export interface GraphEdge {
  src: string;
  dst: string;
  kind: string; // calls_http: a call to another repository's endpoint
  confidence: "high" | "low";
  contract?: string | null; // the contract a calls_http edge is under
}

export interface GraphView {
  available: boolean;
  message: string;
  graph_sha: string | null;
  nodes: GraphNode[];
  edges: GraphEdge[];
}

export interface GraphDiffFile {
  path: string;
  types: string[];
  lifecycle: string | null;
}

export interface GraphDiff {
  available: boolean;
  message: string;
  repo: string;
  sha_a: string;
  sha_b: string;
  added: GraphDiffFile[];
  removed: GraphDiffFile[];
  changed: GraphDiffFile[];
}

export interface DomainMap {
  available: boolean;
  message: string;
  graph_sha: string | null;
  domains: { key: string; classes: Partial<Record<"legacy" | "module" | "deprecated" | "service", number>> }[];
  links: { from: string; to: string; calls: number; http_calls?: number }[];
  tables: { table: string; domains: string[] }[];
}

export interface GraphSource {
  available: boolean;
  message: string;
  repo: string;
  path: string;
  start_line: number;
  lines: string[];
  truncated: boolean;
}

export interface TraceEntry {
  name: string;
  nodes: GraphNode[] | null; // null: not resolved (no code graph)
  resolved: boolean;
  pending?: boolean; // this run's own code, not merged yet: the graph has merged code only
}

/** One requirement, rule or message of a feature followed from the legacy code to the tests. */
export interface TraceItem {
  id: string;
  kind: "FR" | "BR" | "MSG" | string;
  text: string;
  enforced_in: "ui" | "server" | null;
  scenarios: string[];
  legacy: TraceEntry[];
  module: TraceEntry[];
  service: TraceEntry[];
  tests: TraceEntry[];
  integration: TraceEntry[];
  gaps: string[];
}

export interface FeatureTrace {
  available: boolean;
  message: string;
  run_id?: string;
  graph_sha?: string | null;
  ran?: string[];
  items: TraceItem[];
  pending?: number; // names of this run's code that aren't merged yet
  merged?: { monolith: boolean; service: boolean };
}

export type CodeGraphState = {
  provider: string;
  url: string;
  status: { available: boolean; message: string; repos: CodeGraphRepo[]; ui_url: string | null; contract_version?: string | null } | null;
  anchors: {
    report: { registered: number; unresolved: UnresolvedAnchor[]; graph_sha: string | null } | null;
    error: string | null;
    updated_at: string;
  } | null;
};

/** A built-in guardrail check and what it enforces (read-only: it lives in code). */
export type BuiltinGuardrail = { key: string; title: string; description: string; checks: string[] }; // checks: the agent checks it serves
export type Guardrails = { builtin: BuiltinGuardrail[] };

export interface ProjectDetail extends Project {
  settings: ProjectSettings;
  languages: Record<string, string>;
}

export interface Member {
  user_id: number;
  username: string;
  display_name: string;
  active: boolean;
  role: string;
  created_at: string;
}

export type Permission =
  | "agents.manage"
  | "workflows.manage"
  | "domains.manage"
  | "runs.start"
  | "runs.approve"
  | "runs.edit"
  | "runs.inspect"
  | "project.manage"
  | "settings.manage"
  | "users.manage"
  | "projects.manage";

/** Permissions that only come from a user's own roles (not a project role): checked globally. */
export const GLOBAL_PERMISSIONS: Permission[] = ["settings.manage", "users.manage", "projects.manage"];

export interface Me {
  id: number;
  username: string;
  display_name: string;
  roles: string[];
  permissions: Permission[];
}

export interface AuthState {
  user: Me | null;
  needs_bootstrap: boolean; // no users yet: the first visitor creates the admin
}

export interface User {
  id: number;
  username: string;
  display_name: string;
  active: boolean;
  roles: string[];
  created_at: string;
  last_login_at: string | null;
  projects: { project: string; name: string; role: string }[]; // the projects they can open, with their role there
}

export interface Role {
  key: string;
  name: string;
  description: string;
  permissions: Permission[];
  locked: boolean; // Admin: always every permission
  users: number;
}

export interface PermissionInfo {
  key: Permission;
  label: string;
  description: string;
}

/** Fired when the backend says the session is gone, so the app shows the sign-in page. */
export const SIGNED_OUT_EVENT = "studio:signed-out";

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

let currentProject: string | null = null;

/** The project every request is about (sent as X-Project); set by the project switcher. */
export function setCurrentProject(key: string | null) {
  currentProject = key;
}

export function getCurrentProject(): string | null {
  return currentProject;
}

/** For URLs the browser fetches itself (EventSource, downloads), which can't carry the header. */
export function withProject(url: string): string {
  return currentProject ? `${url}${url.includes("?") ? "&" : "?"}project=${encodeURIComponent(currentProject)}` : url;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`/api${path}`, {
    ...init,
    headers: { "Content-Type": "application/json", ...(currentProject ? { "X-Project": currentProject } : {}), ...init?.headers },
  });
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const body = await res.json();
      detail = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail);
    } catch {
      /* non-JSON error body */
    }
    if (res.status === 401 && !path.startsWith("/auth/")) window.dispatchEvent(new Event(SIGNED_OUT_EVENT));
    throw new ApiError(res.status, detail);
  }
  if (res.status === 204) return undefined as T;
  return res.json() as Promise<T>;
}

const json = (method: string, body: unknown): RequestInit => ({ method, body: JSON.stringify(body) });

/** Save a blob as a file in the browser's downloads. */
export function saveFile(blob: Blob, fileName: string) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = fileName;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

/** Download a file the API serves (with the project header, so a plain link won't do), under the name it gives. */
async function download(path: string, fallbackName: string): Promise<void> {
  const res = await fetch(`/api${path}`, { headers: currentProject ? { "X-Project": currentProject } : {} });
  if (!res.ok) {
    if (res.status === 401) window.dispatchEvent(new Event(SIGNED_OUT_EVENT));
    throw new ApiError(res.status, res.statusText);
  }
  const name = /filename="([^"]+)"/.exec(res.headers.get("Content-Disposition") ?? "")?.[1] ?? fallbackName;
  saveFile(await res.blob(), name);
}

export const api = {
  runs: () => request<RunSummary[]>("/runs"),
  run: (id: string, signal?: AbortSignal) => request<RunDetail>(`/runs/${id}`, { signal }),
  reservations: (id: string, signal?: AbortSignal) => request<Reservation[]>(`/runs/${id}/reservations`, { signal }),
  releaseReservations: (id: string) => request<{ released: number }>(`/runs/${id}/reservations/release`, { method: "POST" }),
  pullRequests: (id: string, signal?: AbortSignal) => request<RunPullRequest[]>(`/runs/${id}/pull-requests`, { signal }),
  openPullRequest: (id: string, repo: string) =>
    request<PullRequest>(`/runs/${id}/pull-requests/${encodeURIComponent(repo)}`, { method: "POST" }),
  createRun: (body: { domain: string; operation: string; workflow?: string; inputs?: AgentInputs; base_branches?: Record<string, string>; feature_branch?: string }) =>
    request<Run>("/runs", json("POST", body)),
  gitPlan: (domain: string, feature: string, workflow?: string) =>
    request<GitPlan>(`/runs-git-plan?${new URLSearchParams({ domain, feature, ...(workflow ? { workflow } : {}) })}`),
  runRepositories: (runId: string) => request<RunRepository[]>(`/runs/${runId}/repositories`),
  runChanges: (runId: string, repo: string) => request<RunChanges>(`/runs/${runId}/changes?${new URLSearchParams({ repo })}`),
  runChangeFile: (runId: string, repo: string, path: string, latest: string) =>
    request<ChangedFileDetail>(`/runs/${runId}/changes/file?${new URLSearchParams({ repo, path, latest })}`),
  commitRun: (runId: string, body: { repo: string; message: string; branch: string; files: string[]; resolutions: Record<string, Resolution>; latest_sha: string; head_sha: string }) =>
    request<RepoDelivery>(`/runs/${runId}/commit`, json("POST", body)),
  confirmBranches: (runId: string, body: { feature_branch: string; base_branch?: string; update_base?: boolean }) => request<Run>(`/runs/${runId}/branches`, json("POST", body)),
  finishRun: (runId: string) => request<void>(`/runs/${runId}/finish`, { method: "POST" }),
  accountGit: () => request<AccountGit>("/account/git"),
  setGitIdentity: (body: { name: string; email: string }) => request<AccountGit>("/account/git", json("PUT", body)),
  setGitCredential: (body: { host: string; username: string; token: string }) => request<AccountGit>("/account/git/credentials", json("PUT", body)),
  removeGitCredential: (id: number) => request<AccountGit>(`/account/git/credentials/${id}`, { method: "DELETE" }),
  testGit: (project: string) => request<{ ok: boolean; repository: string; with_token: boolean; error: string | null }>("/account/git/test", json("POST", { project })),
  decide: (id: string, body: { decision: "approve" | "reject"; comments?: string; target_stage?: string; rerun?: "now" | "later"; scope?: RerunScope; replace?: boolean }) =>
    request<Approval>(`/runs/${id}/decision`, json("POST", body)),
  tickChecklist: (id: string, body: { item: string; done: boolean }) => request<ChecklistItem[]>(`/runs/${id}/checklist`, json("POST", body)),
  rerun: (id: string, body: { comments?: string; target_stage?: string; scope?: RerunScope }) => request<Run>(`/runs/${id}/rerun`, json("POST", body)),
  backToReview: (id: string) => request<Run>(`/runs/${id}/back-to-review`, { method: "POST" }),
  updateRunInputs: (id: string, inputs: AgentInputs) => request<RunDetail>(`/runs/${id}/inputs`, json("PUT", inputs)),
  startOver: (id: string, workflow: string) => request<Run>(`/runs/${id}/start-over`, json("POST", { workflow })),
  /** Leave an unfinished discovery run without recording anything: it is stopped and deleted. */
  discardRun: (id: string) => request<void>(`/runs/${id}/discard`, { method: "POST" }),
  retry: (id: string, fresh = false, notes?: string) => request<Run>(`/runs/${id}/retry`, json("POST", { fresh, notes })),
  stopRun: (id: string) => request<{ stopping: boolean }>(`/runs/${id}/stop`, { method: "POST" }),
  changeStep: (id: string, stage: string, notes: string, follow: string[]) =>
    request<Run>(`/runs/${id}/change`, json("POST", { stage, notes, follow })),
  /** upcoming: the steps not reached yet take the workflow's current ones; rerun: re-run from the earliest step a change
   * affects; keep: keep what the steps produced although their agents changed (the next steps use the current agents). */
  updateRunWorkflow: (id: string, mode: "upcoming" | "rerun" | "keep" = "upcoming") =>
    request<Run>(`/runs/${id}/update-workflow`, json("POST", { rerun: mode === "rerun", keep_agents: mode === "keep" })),
  /** newBranch (fresh only, per-feature branching): cut this new feature branch from the latest base branch for the re-run. */
  restart: (id: string, stage: string, notes?: string, fresh = false, newBranch?: string) =>
    request<Run>(`/runs/${id}/restart`, json("POST", { stage, notes, fresh, new_branch: newBranch })),
  artifacts: (runId: string, signal?: AbortSignal) => request<ArtifactSummary[]>(`/runs/${runId}/artifacts`, { signal }),
  artifact: (id: number) => request<Artifact>(`/artifacts/${id}`),
  setAllAgentsMode: (mode: "stub" | "llm") => request<{ changed: number; mode: string }>("/agents/mode", json("POST", { mode })),
  resetFeature: (domain: string, feature: string) =>
    request<{ deleted: number }>(`/domains/${domain}/features/${encodeURIComponent(feature)}/reset`, { method: "POST" }),
  sharedTexts: () => request<SharedText[]>("/shared-texts"),
  updateSharedText: (key: string, text: string) => request<SharedText>(`/shared-texts/${key}`, json("PUT", { text })),
  resetSharedText: (key: string) => request<SharedText>(`/shared-texts/${key}/reset`, { method: "POST" }),
  downloadRunDocuments: (runId: string) => download(`/runs/${runId}/documents.zip`, "documents.zip"),
  downloadDomainDocuments: (key: string) => download(`/domains/${key}/documents.zip`, `${key}-documents.zip`),
  updateArtifact: (id: number, content: string) => request<Artifact>(`/artifacts/${id}`, json("PUT", { content })),
  stagePrompt: (runId: string, executionId: number) => request<StepPrompt>(`/runs/${runId}/stages/${executionId}/prompt`),
  diff: (runId: string, executionId: number) => request<{ diff: string }>(`/runs/${runId}/stages/${executionId}/diff`),
  questions: (runId: string, signal?: AbortSignal) => request<Question[]>(`/runs/${runId}/questions`, { signal }),
  answer: (questionId: number, answer: string) => request<Question>(`/questions/${questionId}/answer`, json("POST", { answer })),
  copilotStatus: () => request<CopilotStatus>("/copilot/status"),
  copilotLogin: (kind: "github" | "entra") => request<{ flow_id: string; step: LoginStep }>("/copilot/login", json("POST", { kind })),
  copilotLoginAdvance: (flowId: string, input?: string) => request<LoginStep>(`/copilot/login/${flowId}/advance`, json("POST", { input })),
  copilotLoginCancel: (flowId: string) => request<void>(`/copilot/login/${flowId}`, { method: "DELETE" }),
  copilotToken: (token: string, host: string) => request<CopilotStatus>("/copilot/token", json("POST", { token, host })),
  copilotLogout: () => request<CopilotStatus>("/copilot/logout", { method: "POST" }),
  settings: () => request<Settings>("/settings"),
  updateSettings: (values: Settings) => request<Settings>("/settings", json("PUT", values)),
  agents: () => request<Agent[]>("/agents"),
  agentCatalog: () => request<AgentCatalog>("/agents/catalog"),
  createAgent: (body: { key: string; title: string; description: string }, scope: Library = "shared") =>
    request<Agent>(`/agents?scope=${scope}`, json("POST", body)),
  updateAgent: (key: string, config: AgentInput, scope: Library = "shared") => request<Agent>(`/agents/${key}?scope=${scope}`, json("PUT", config)),
  resetAgent: (key: string) => request<Agent>(`/agents/${key}/reset`, { method: "POST" }),
  compareAgent: (key: string) => request<AgentComparison>(`/agents/${key}/compare`),
  revertAgent: (key: string) => request<Agent>(`/agents/${key}/revert`, { method: "POST" }),
  agentUsage: (key: string, scope: Library = "shared") => request<AgentUsage>(`/agents/${key}/usage?scope=${scope}`),
  deleteAgent: (key: string, scope: Library = "shared") => request<void>(`/agents/${key}?scope=${scope}`, { method: "DELETE" }),
  parseAgentMd: (content: string) => request<ParsedAgentFile>("/agents/parse-agent-md", json("POST", { content })),
  agentMdUrl: (key: string) => withProject(`/api/agents/${key}/agent.md`),
  renderAgentMd: (fields: AgentInput) => request<{ content: string }>("/agents/render-agent-md", json("POST", fields)),
  saveAgentMd: (key: string, content: string, scope: Library = "shared") =>
    request<{ agent: Agent; warnings: string[] }>(`/agents/${key}/agent-md?scope=${scope}`, json("PUT", { content })),
  workflows: () => request<Workflow[]>("/workflows"),
  createWorkflow: (body: { key: string; name: string; description: string; scope?: Scope; copy_from?: string; steps?: WorkflowStep[] }, library: Library = "project") =>
    request<Workflow>(`/workflows?library=${library}`, json("POST", body)),
  updateWorkflow: (key: string, body: { name?: string; description?: string; steps?: WorkflowStep[]; git?: WorkflowGit }, library: Library = "project") =>
    request<Workflow>(`/workflows/${key}?library=${library}`, json("PUT", body)),
  revertWorkflow: (key: string) => request<Workflow>(`/workflows/${key}/revert`, { method: "POST" }),
  browseWorkflows: (of: string) => request<Workflow[]>(`/workflows/browse?of=${encodeURIComponent(of)}`),
  workflowUsage: (key: string, library: Library = "project") => request<WorkflowUsage>(`/workflows/${key}/usage?library=${library}`),
  deleteWorkflow: (key: string, library: Library = "project") => request<void>(`/workflows/${key}?library=${library}`, { method: "DELETE" }),
  domains: () => request<DomainSummary[]>("/domains"),
  /** Set the order domains are migrated in (first first); those left out follow. Returns the domains in that order. */
  reorderDomains: (keys: string[]) => request<DomainSummary[]>("/domains/reorder", json("POST", { keys })),
  domain: (key: string) => request<Domain>(`/domains/${key}`),
  createDomain: (body: { key: string; name: string; description: string }) => request<Domain>("/domains", json("POST", body)),
  updateDomain: (key: string, body: DomainUpdate) => request<Domain>(`/domains/${key}`, json("PUT", body)),
  deleteDomain: (key: string, withRuns = false) => request<void>(`/domains/${key}${withRuns ? "?with_runs=true" : ""}`, { method: "DELETE" }),
  domainDocs: (key: string) => request<OperationDocs[]>(`/domains/${key}/docs`),
  domainDependencies: (key: string) => request<Dependency[]>(`/domains/${key}/dependencies`),
  dependencyMap: () => request<DependencyMap>("/domains/dependency-map"),
  features: (domain: string) => request<Feature[]>(`/domains/${domain}/features`),
  addFeature: (domain: string, body: FeatureInput & { key: string; name: string }) =>
    request<Feature>(`/domains/${domain}/features`, json("POST", body)),
  updateFeature: (domain: string, key: string, body: FeatureInput) =>
    request<Feature>(`/domains/${domain}/features/${encodeURIComponent(key)}`, json("PUT", body)),
  deleteFeature: (domain: string, key: string) =>
    request<void>(`/domains/${domain}/features/${encodeURIComponent(key)}`, { method: "DELETE" }),
  previewMove: (domain: string, body: MoveRequest) => request<MoveReview>(`/domains/${domain}/features/move/preview`, json("POST", body)),
  moveFeatures: (domain: string, body: MoveRequest & { fingerprint: string; acknowledged_calls: boolean }) =>
    request<{ target: string; new_domain: boolean; moved: string[] }>(`/domains/${domain}/features/move`, json("POST", body)),
  discovery: () => request<DiscoveryOverview>("/discovery"),
  discoverBoundedContexts: (inputs?: AgentInputs) => request<Run>("/discovery/bounded-contexts", json("POST", { inputs })),
  /** fromScratch: list without the domain's current list (features being migrated keep their keys). */
  discoverFeatures: (domain: string, fromScratch = false) =>
    request<Run>(`/domains/${domain}/discover-features`, fromScratch ? json("POST", { from_scratch: true }) : { method: "POST" }),
  discoverAllFeatures: () => request<Run[]>("/discovery/features", { method: "POST" }),
  contracts: (domain?: string) => request<Contract[]>(`/contracts${domain ? `?domain=${encodeURIComponent(domain)}` : ""}`),
  updateContract: (key: string, status: ContractStatus) => request<Contract>(`/contracts/${encodeURIComponent(key)}`, json("PUT", { status })),
  me: () => request<AuthState>("/auth/me"),
  projects: () => request<Project[]>("/projects"),
  project: (key: string) => request<ProjectDetail>(`/projects/${key}`),
  createProject: (body: { key: string; name: string; description: string; settings: ProjectSettings }) =>
    request<ProjectDetail>("/projects", json("POST", body)),
  updateProject: (key: string, body: { name?: string; description?: string }) => request<ProjectDetail>(`/projects/${key}`, json("PUT", body)),
  deleteProject: (key: string) => request<void>(`/projects/${key}`, { method: "DELETE" }),
  updateProjectSettings: (key: string, values: ProjectSettings) => request<ProjectSettings>(`/projects/${key}/settings`, json("PUT", values)),
  codeGraph: () => request<CodeGraphState>("/code-graph"),
  connectCodeGraph: () => request<CodeGraphState>("/code-graph/connect", { method: "POST" }),
  checkCodeGraph: () => request<CodeGraphCheck>("/code-graph/check"),
  graphCodeMap: (sha?: string | null) => request<CodeMap>(`/code-graph/view/code-map${sha ? `?sha=${encodeURIComponent(sha)}` : ""}`),
  domainClusters: (domain: string) => request<DomainClusters>(`/code-graph/domains/${encodeURIComponent(domain)}/clusters`),
  codeDrift: () => request<CodeDrift>("/code-graph/drift"),
  markDriftKnown: (keys: string[], known = true) => request<CodeDrift>("/code-graph/drift/known", json("POST", { keys, known })),
  syncCodeGraphRepo: (repoId: string) => request<{ accepted: boolean }>(`/code-graph/repos/${encodeURIComponent(repoId)}/sync`, { method: "POST" }),
  codeGraphCoverage: (repoId: string) => request<CodeGraphCoverage>(`/code-graph/repos/${encodeURIComponent(repoId)}/coverage`),
  graphSearch: (q: string, kinds?: string[]) =>
    request<GraphView>(`/code-graph/view/search?${new URLSearchParams({ q, ...(kinds?.length ? { kinds: kinds.join(",") } : {}) })}`),
  graphNeighbors: (ref: string, direction: "in" | "out" | "both", hops: number, kinds?: string[]) =>
    request<GraphView>(
      `/code-graph/view/neighbors?${new URLSearchParams({ ref, direction, hops: String(hops), ...(kinds?.length ? { kinds: kinds.join(",") } : {}) })}`,
    ),
  graphPath: (src: string, dst: string, undirected: boolean) =>
    request<GraphView>(`/code-graph/view/path?${new URLSearchParams({ src, dst, undirected: String(undirected) })}`),
  graphFlow: (domain: string, feature: string) =>
    request<GraphView>(`/code-graph/view/features/${encodeURIComponent(domain)}/${encodeURIComponent(feature)}/flow`),
  graphTrace: (domain: string, feature: string) =>
    request<FeatureTrace>(`/code-graph/view/features/${encodeURIComponent(domain)}/${encodeURIComponent(feature)}/trace`),
  graphDiff: (repo: string, shaA: string, shaB: string) =>
    request<GraphDiff>(`/code-graph/view/diff?${new URLSearchParams({ repo, sha_a: shaA, sha_b: shaB })}`),
  graphDomainMap: () => request<DomainMap>("/code-graph/view/domain-map"),
  graphSource: (ref: string) => request<GraphSource>(`/code-graph/view/source?${new URLSearchParams({ ref })}`),
  moduleParity: (domain: string) => request<ModuleParity>(`/code-graph/domains/${encodeURIComponent(domain)}/parity`),
  setModuleState: (domain: string, state: "active" | "deprecated") =>
    request<{ module_state: string }>(`/code-graph/domains/${encodeURIComponent(domain)}/module-state`, json("PUT", { state })),
  guardrails: () => request<Guardrails>("/guardrails"),
  repository: (key: string) => request<RepositoryStatus>(`/projects/${key}/repository`),
  fetchRepository: (key: string) => request<RepositoryStatus>(`/projects/${key}/repository/fetch`, { method: "POST" }),
  members: (key: string) => request<Member[]>(`/projects/${key}/members`),
  candidates: (key: string) => request<{ id: number; username: string; display_name: string }[]>(`/projects/${key}/candidates`),
  setMember: (key: string, userId: number, role: string) => request<Member[]>(`/projects/${key}/members/${userId}`, json("PUT", { role })),
  removeMember: (key: string, userId: number) => request<void>(`/projects/${key}/members/${userId}`, { method: "DELETE" }),
  login: (username: string, password: string) => request<{ user: Me }>("/auth/login", json("POST", { username, password })),
  logout: () => request<void>("/auth/logout", { method: "POST" }),
  bootstrap: (body: { username: string; display_name: string; password: string }) => request<{ user: Me }>("/auth/bootstrap", json("POST", body)),
  changePassword: (current_password: string, new_password: string) => request<void>("/auth/password", json("PUT", { current_password, new_password })),
  users: () => request<User[]>("/users"),
  createUser: (body: { username: string; display_name: string; password: string; roles: string[] }) => request<User>("/users", json("POST", body)),
  updateUser: (id: number, body: { display_name?: string; active?: boolean; roles?: string[] }) => request<User>(`/users/${id}`, json("PUT", body)),
  resetPassword: (id: number, password: string) => request<void>(`/users/${id}/password`, json("PUT", { password })),
  deleteUser: (id: number) => request<void>(`/users/${id}`, { method: "DELETE" }),
  roles: () => request<Role[]>("/roles"),
  createRole: (body: { key: string; name: string; description: string; permissions: Permission[] }) => request<Role>("/roles", json("POST", body)),
  updateRole: (key: string, body: { name: string; description: string; permissions: Permission[] }) => request<Role>(`/roles/${key}`, json("PUT", body)),
  deleteRole: (key: string) => request<void>(`/roles/${key}`, { method: "DELETE" }),
  permissions: () => request<PermissionInfo[]>("/permissions"),
  dataFolder: () => request<DataFolder>("/data-folder"),
  changeDataFolder: (body: { path: string; copy_data: boolean }) => request<DataFolder>("/data-folder", json("PUT", body)),
  databaseStatus: () => request<DatabaseStatus>("/database"),
  testDatabase: (config: DatabaseConfig) => request<{ ok: boolean; version: string }>("/database/test", json("POST", config)),
  configureDatabase: (body: { config: DatabaseConfig; copy_data: boolean; replace: boolean }) =>
    request<DatabaseStatus>("/database", json("POST", body)),
};
