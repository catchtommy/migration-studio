import { useEffect, useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, FEATURES_OP, getCurrentProject, type Agent, type AgentInputs, type Dependency, type Domain } from "../lib/api";
import { PatternChip } from "../components/Chips";
import { useAgents, useCan, useDomains, useProjectDefaultWorkflow, useWorkflows } from "../lib/hooks";
import { ArtifactViewer } from "../components/ArtifactViewer";
import { DownloadButton } from "../components/DownloadButton";
import { chosen, DocumentPicker, type DocumentChoice } from "../components/DocumentPicker";
import { Field, inputClass } from "../components/Field";
import { EMPTY_INPUTS, InputsEditor } from "../components/InputsEditor";
import { StatusBadge } from "../components/StatusBadge";
import { DomainAvatar } from "../components/DomainAvatar";
import { ModuleParity } from "../components/ModuleParity";
import { DomainClusters } from "../components/codegraph/DomainClusters";
import { DomainFeatures } from "./DomainFeatures";
import { Guarded } from "../components/Guarded";

type Tab = "features" | "docs" | "inputs" | "boundary" | "dependencies" | "module" | "details";
const TABS: { key: Tab; label: string }[] = [
  { key: "features", label: "Features" },
  { key: "docs", label: "Documentation" },
  { key: "inputs", label: "Agent inputs" },
  { key: "boundary", label: "Boundary" },
  { key: "dependencies", label: "Dependencies" },
  { key: "module", label: "Module & service" },
  { key: "details", label: "Details" },
];

const opLabel = (operation: string) => (operation === FEATURES_OP ? "Feature list" : operation);
const lines = (text: string) => text.split("\n").map((l) => l.trim()).filter(Boolean);

/** Tables and Java packages this domain owns: given to agents and enforced by the boundary check. */
export function Boundary({ domain }: { domain: Domain }) {
  const queryClient = useQueryClient();
  const [tables, setTables] = useState((domain.owned_tables ?? []).join("\n"));
  const [packages, setPackages] = useState((domain.owned_packages ?? []).join("\n"));
  const [classes, setClasses] = useState((domain.owned_code?.classes ?? []).join("\n"));
  const [methods, setMethods] = useState((domain.owned_code?.methods ?? []).join("\n"));
  const contested = domain.owned_code?.contested ?? [];
  const [direct, setDirect] = useState<string[]>(domain.direct_calls ?? []);
  const { data: domains } = useDomains();
  const others = (domains ?? []).filter((d) => d.key !== domain.key);
  const dirty =
    lines(tables).join() !== (domain.owned_tables ?? []).join() ||
    lines(packages).join() !== (domain.owned_packages ?? []).join() ||
    lines(classes).join() !== (domain.owned_code?.classes ?? []).join() ||
    lines(methods).join() !== (domain.owned_code?.methods ?? []).join() ||
    [...direct].sort().join() !== [...(domain.direct_calls ?? [])].sort().join();
  const save = useMutation({
    mutationFn: () =>
      api.updateDomain(domain.key, {
        owned_tables: lines(tables),
        owned_packages: lines(packages),
        owned_classes: lines(classes),
        owned_methods: lines(methods),
        direct_calls: direct,
      }),
    onSuccess: (d) => {
      queryClient.setQueryData(["domain", domain.key], d);
      queryClient.invalidateQueries({ queryKey: ["domains"] });
    },
  });
  return (
    <Guarded permission="domains.manage">
      <form
        className="max-w-3xl space-y-4"
        onSubmit={(e) => {
          e.preventDefault();
          save.mutate();
        }}
      >
        <p className="text-sm text-subtle">
          What belongs to {domain.name}. Agents use this to tell domains apart, and the boundary check fails another domain's microservice if it uses these
          packages or tables directly instead of going through a contract.
        </p>
        <div className="card grid gap-4 p-4 md:grid-cols-2">
          <Field label="Owned tables" hint="One per line, e.g. CUSTOMER, CUST_ADDRESS">
            <textarea rows={8} className={`${inputClass} font-mono text-xs`} value={tables} onChange={(e) => setTables(e.target.value)} />
          </Field>
          <Field label="Owned Java packages" hint="One per line, e.g. com.acme.customer">
            <textarea rows={8} className={`${inputClass} font-mono text-xs`} value={packages} onChange={(e) => setPackages(e.target.value)} />
          </Field>
          <Field label="Owned classes" hint="Code owned where its package isn't: one fully qualified class per line">
            <textarea rows={6} className={`${inputClass} font-mono text-xs`} value={classes} onChange={(e) => setClasses(e.target.value)} />
          </Field>
          <Field label="Owned methods" hint="Of a class split between domains: Class#method, one per line">
            <textarea rows={6} className={`${inputClass} font-mono text-xs`} value={methods} onChange={(e) => setMethods(e.target.value)} />
          </Field>
        </div>
        {domain.owned_code?.derived && (
          <p className="text-xs text-subtle">
            {domain.owned_code.derived.items.length} classes and methods were found from code map clusters {domain.owned_code.derived.clusters.join(", ")} when
            the bounded contexts were approved; what you add stays when they are found again. Whose code is whose: the most specific first (a method, its
            class, then the longest package).
          </p>
        )}
        {contested.length > 0 && (
          <div className="rounded-md border border-warn/40 bg-warn/5 p-3 text-xs" role="alert">
            <p className="font-medium text-warn">Contested: the code map put these in this domain's clusters and another's, so neither owns them yet ({contested.length})</p>
            <p className="mt-1 break-all font-mono">{contested.slice(0, 40).join(", ")}{contested.length > 40 ? ` and ${contested.length - 40} more` : ""}</p>
            <p className="mt-1 text-subtle">Add the ones this domain owns above (a class, or Class#method); leave the rest to the other domain.</p>
          </div>
        )}
        <fieldset className="card space-y-2 p-4">
          <legend className="px-1 text-sm font-medium">Direct calls</legend>
          <p className="text-xs text-subtle">
            Domains {domain.name} may call directly through their API, without an orchestrator, such as a subdomain or a utility API domain. Every other
            domain is reached through the orchestrator. The dependency step allocates functionalities as direct calls only to these, and the studio checks
            it.
          </p>
          {others.length === 0 ? (
            <p className="text-xs italic text-subtle">No other domains yet.</p>
          ) : (
            <div className="flex flex-wrap gap-x-4 gap-y-1">
              {others.map((d) => (
                <label key={d.key} className="flex items-center gap-1.5 text-sm">
                  <input
                    type="checkbox"
                    checked={direct.includes(d.key)}
                    onChange={(e) => setDirect((v) => (e.target.checked ? [...v, d.key] : v.filter((k) => k !== d.key)))}
                  />
                  {d.name}
                </label>
              ))}
            </div>
          )}
        </fieldset>
        <div className="flex items-center gap-3">
          <button type="submit" disabled={!dirty || save.isPending} className="rounded-md bg-accent px-4 py-1.5 text-sm font-medium text-white disabled:opacity-50">
            Save boundary
          </button>
          {dirty && <span className="text-sm text-warn">Unsaved changes</span>}
          {save.isSuccess && !dirty && <span className="text-sm text-ok">Saved</span>}
          {save.error && <span className="text-sm text-bad">{(save.error as Error).message}</span>}
        </div>
      </form>
      <div className="mt-4">
        <DomainClusters domain={domain.key} />
      </div>
    </Guarded>
  );
}

function DependencyTable({ title, rows, other, names }: { title: string; rows: Dependency[]; other: (d: Dependency) => string; names: Map<string, string> }) {
  return (
    <section className="card overflow-x-auto">
      <h3 className="border-b border-border px-4 py-3 font-semibold">{title}</h3>
      {rows.length === 0 ? (
        <p className="px-4 py-4 text-sm text-subtle">None recorded.</p>
      ) : (
        <table className="w-full min-w-[44rem] text-left text-sm">
          <thead className="text-xs uppercase tracking-wide text-subtle">
            <tr>
              <th className="px-4 py-2 font-medium">Domain</th>
              <th className="px-4 py-2 font-medium">Interaction</th>
              <th className="px-4 py-2 font-medium">Pattern</th>
              <th className="px-4 py-2 font-medium">Contract</th>
              <th className="px-4 py-2 font-medium">Operation</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((d) => (
              <tr key={d.id} className="border-t border-border align-top">
                <td className="px-4 py-2">
                  <Link to={`/domains/${other(d)}?tab=dependencies`} className="inline-flex items-center gap-1.5 hover:text-accent">
                    <DomainAvatar name={names.get(other(d)) ?? other(d)} domainKey={other(d)} size="h-5 w-5 text-[10px]" />
                    {names.get(other(d)) ?? other(d)}
                  </Link>
                </td>
                <td className="px-4 py-2">
                  {d.summary || d.interaction}
                  <span className="block text-xs text-subtle">
                    {d.kind}
                    {d.status !== "planned" && ` · ${d.status}`}
                  </span>
                </td>
                <td className="px-4 py-2">
                  <PatternChip pattern={d.pattern} />
                </td>
                <td className="px-4 py-2">{d.contract ? <code className="text-xs">{d.contract}</code> : <span className="text-subtle">–</span>}</td>
                <td className="px-4 py-2">
                  <Link to={`/runs/${d.run_id}`} className="text-accent hover:underline">
                    {d.operation ?? "run"}
                  </Link>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  );
}

function Dependencies({ domain }: { domain: Domain }) {
  const { data: rows, isLoading } = useQuery({ queryKey: ["dependencies", domain.key], queryFn: () => api.domainDependencies(domain.key) });
  const { data: domains = [] } = useDomains();
  const names = new Map(domains.map((d) => [d.key, d.name]));
  if (isLoading || !rows) return <p className="text-sm text-subtle">Loading…</p>;
  return (
    <div className="space-y-4">
      <p className="text-sm text-subtle">
        Cross-domain interactions from approved integration designs. Contracts are listed on the{" "}
        <Link to="/contracts" className="text-accent hover:underline">
          Contracts
        </Link>{" "}
        page.
      </p>
      <DependencyTable title={`${domain.name} depends on`} rows={rows.filter((d) => d.source === domain.key)} other={(d) => d.target} names={names} />
      <DependencyTable title={`Depends on ${domain.name}`} rows={rows.filter((d) => d.target === domain.key)} other={(d) => d.source} names={names} />
    </div>
  );
}

function Documentation({ domain }: { domain: Domain }) {
  const [params, setParams] = useSearchParams();
  const { data: docs, isLoading } = useQuery({ queryKey: ["domainDocs", domain.key], queryFn: () => api.domainDocs(domain.key) });
  const runId = params.get("op") ?? docs?.[0]?.run.id;
  const selected = docs?.find((d) => d.run.id === runId);
  const withDocs = (selected?.run.workflow_stages ?? []).filter((s) => selected?.artifacts.some((a) => a.stage === s.key));
  const [stage, setStage] = useState<string | null>(null);
  useEffect(() => setStage(null), [runId]);
  const shownStage = stage && withDocs.some((s) => s.key === stage) ? stage : withDocs[0]?.key;
  const stageDocs = (selected?.artifacts ?? []).filter((a) => a.stage === shownStage);
  const [doc, setDoc] = useState<DocumentChoice>("all");
  useEffect(() => setDoc("all"), [runId, shownStage]);
  // Documents waiting for approval can be edited here as on the run's page: the run waits at a gate that reviews the
  // step, and these are the step's latest documents (what this tab shows).
  const canEdit = useCan("runs.edit");
  const pendingStatus = selected && ["awaiting_approval", "changes_requested"].includes(selected.run.status);
  const { data: detail } = useQuery({ queryKey: ["run", runId], queryFn: () => api.run(runId!), enabled: !!pendingStatus && !!runId });
  const editable = canEdit && !!pendingStatus && !!shownStage && !!detail?.pending_gate?.reviews.includes(shownStage);

  if (isLoading || !docs) return <p className="text-sm text-subtle">Loading…</p>;
  if (docs.length === 0)
    return (
      <p className="text-sm text-subtle">
        No documents yet. List the domain's features on the Features tab, then migrate them; the documents of every run appear here.
      </p>
    );

  return (
    <div className="grid gap-6 lg:grid-cols-[16rem_1fr]">
      <nav className="space-y-0.5 lg:sticky lg:top-4 lg:self-start" aria-label="Operations">
        <div className="mb-2 px-2">
          <DownloadButton
            label="Download all (.zip)"
            title={`Every document of every feature of ${domain.name}, one folder per feature`}
            onDownload={() => api.downloadDomainDocuments(domain.key)}
          />
        </div>
        {docs.map(({ run }) => (
          <button
            key={run.id}
            onClick={() => setParams({ tab: "docs", op: run.id }, { replace: true })}
            className={`flex w-full items-center justify-between gap-2 rounded-md px-2 py-1.5 text-left text-sm hover:bg-muted ${run.id === runId ? "bg-muted font-medium" : ""}`}
          >
            <span className="truncate">{opLabel(run.operation)}</span>
            <StatusBadge status={run.status} />
          </button>
        ))}
      </nav>
      <main className="min-w-0 space-y-4">
        {selected && (
          <>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h2 className="text-lg font-semibold">{opLabel(selected.run.operation)}</h2>
              <div className="flex items-center gap-4">
                {selected.artifacts.length > 0 && (
                  <DownloadButton label="Download documents (.zip)" onDownload={() => api.downloadRunDocuments(selected.run.id)} />
                )}
                <Link to={`/runs/${selected.run.id}`} className="text-sm text-accent hover:underline">
                  Open run →
                </Link>
              </div>
            </div>
            {withDocs.length === 0 ? (
              <p className="text-sm text-subtle">No documents yet.</p>
            ) : (
              <>
                <nav className="flex flex-wrap gap-x-4 gap-y-1 border-b border-border text-sm">
                  {withDocs.map((s) => (
                    <button
                      key={s.key}
                      onClick={() => setStage(s.key)}
                      className={`-mb-px border-b-2 pb-2 ${shownStage === s.key ? "border-accent font-medium" : "border-transparent text-subtle hover:text-fg"}`}
                    >
                      {s.title}
                    </button>
                  ))}
                </nav>
                {stageDocs.length > 1 && <DocumentPicker docs={stageDocs} value={doc} onChange={setDoc} />}
                {chosen(stageDocs, doc).map((a) => (
                  <ArtifactViewer key={a.id} artifactId={a.id} editable={editable} />
                ))}
              </>
            )}
          </>
        )}
      </main>
    </div>
  );
}

export function AgentInputsForm({ domain, agents }: { domain: Domain; agents: Agent[] }) {
  const queryClient = useQueryClient();
  // The workflows this domain uses (its new runs', then its earlier runs'): their agents are the ones to configure, and
  // those whose step changes code need the domain's repository (mandatory).
  const domainWorkflows = domain.workflows ?? [];
  const used = [...new Set(domainWorkflows.flatMap((w) => w.agents))];
  const codeAgents = new Set(domainWorkflows.flatMap((w) => w.code_agents));
  // Skipped for domain-only features (the orchestrator): their repository is only needed for a cross-domain feature
  const whenNeeded = new Set(domainWorkflows.flatMap((w) => w.when_needed ?? []));
  // Always the project's monolith (its repository in Project settings): nothing to set for them
  const monolithAgents = new Set(domainWorkflows.flatMap((w) => w.monolith_agents ?? []));
  // Without a repository of its own, an agent works in another agent's (the lean workflow's merged step)
  const repositoryFrom: Record<string, string> = Object.assign({}, ...domainWorkflows.map((w) => w.repository_from ?? {}));
  // Which repository an agent works in, relative to the others (e.g. the modern service is not the lifted one)
  const hints: Record<string, string> = Object.assign({}, ...domainWorkflows.map((w) => w.hints ?? {}));
  const hasInputs = (key: string) => {
    const i = domain.agent_inputs[key];
    return !!i && (i.paths.length > 0 || !!i.notes || !!i.repository || !!i.base_branch);
  };
  const ordered = [...agents].sort((a, b) => (used.indexOf(a.key) + 1 || 1e9) - (used.indexOf(b.key) + 1 || 1e9));
  const own = domainWorkflows.length ? ordered.filter((a) => used.includes(a.key) || hasInputs(a.key)) : ordered;
  const others = ordered.filter((a) => !own.includes(a));
  // Which agents to show: this domain's workflows (the default), one migration workflow of the project, or all.
  const { data: allWorkflows = [] } = useWorkflows();
  const projectWorkflows = allWorkflows.filter((w) => w.scope === "operation");
  // A domain using one workflow: that workflow's option is its view; using several: a combined option first.
  const single = domainWorkflows.length === 1 ? domainWorkflows[0].key : null;
  const [filter, setFilter] = useState<string>(single ?? (domainWorkflows.length ? "domain" : "all"));
  const picked = projectWorkflows.find((w) => w.key === filter);
  const visible =
    filter === "all"
      ? [...own, ...others]
      : filter === "domain" || filter === single
        ? own // the domain's view: its workflows' agents, and any with saved inputs
        : picked
          ? picked.steps.filter((st) => st.kind === "agent").flatMap((st) => agents.filter((a) => a.key === st.key))
          : own;
  const usedBy = new Set(domainWorkflows.map((w) => w.key));
  const { data: project } = useQuery({ queryKey: ["project", getCurrentProject()], queryFn: () => api.project(getCurrentProject()!) });
  const monolith = (project?.settings.monolith_repo as string | undefined) ?? "";
  const initial = () => ({
    context: domain.context,
    inputs: Object.fromEntries(agents.map((s) => [s.key, domain.agent_inputs[s.key] ?? EMPTY_INPUTS])) as Record<string, AgentInputs>,
  });
  const [form, setForm] = useState(initial);
  const clean = (i: AgentInputs) => ({
    paths: i.paths.map((p) => p.trim()).filter(Boolean),
    notes: i.notes.trim(),
    ...(i.repository?.trim() ? { repository: i.repository.trim() } : {}),
    ...(i.base_branch?.trim() ? { base_branch: i.base_branch.trim() } : {}),
  });
  // Mandatory where the project has a monolith repository (a project without one works in a blank workspace).
  const inherited = (key: string) => {
    const from = repositoryFrom[key];
    const url = from ? form.inputs[from]?.repository?.trim() : "";
    return from && url ? { from, url, title: agents.find((a) => a.key === from)?.title ?? from } : null;
  };
  const missing = monolith
    ? agents.filter(
        (s) => codeAgents.has(s.key) && !whenNeeded.has(s.key) && !monolithAgents.has(s.key) && !form.inputs[s.key]?.repository?.trim() && !inherited(s.key),
      )
    : [];
  const payload = {
    context: form.context,
    agent_inputs: Object.fromEntries(
      // the monolith agents have no repository of their own: the project's monolith
      Object.entries(form.inputs).map(([k, v]) => [k, monolithAgents.has(k) ? { paths: clean(v).paths, notes: clean(v).notes } : clean(v)]),
    ),
  };
  const saved = {
    context: domain.context,
    agent_inputs: Object.fromEntries(
      agents.map((s) => {
        const c = clean(domain.agent_inputs[s.key] ?? EMPTY_INPUTS);
        return [s.key, monolithAgents.has(s.key) ? { paths: c.paths, notes: c.notes } : c];
      }),
    ),
  };
  const dirty = JSON.stringify(payload) !== JSON.stringify(saved);

  const save = useMutation({
    mutationFn: () => api.updateDomain(domain.key, payload),
    onSuccess: (d) => {
      queryClient.setQueryData(["domain", domain.key], d);
      queryClient.invalidateQueries({ queryKey: ["domains"] });
    },
  });

  return (
    <Guarded permission="domains.manage">
      <form
        className="space-y-6"
        onSubmit={(e) => {
          e.preventDefault();
          save.mutate();
        }}
      >
        <p className="text-sm text-subtle">
          Every run in this domain passes these to its agents (whichever workflow it uses). Operation-specific entry points can be added when starting a run. Agents can still ask you questions while
          they work.
        </p>
        <section className="card p-4">
          <Field label="Shared context (all agents)" hint="Module layout, naming conventions, schemas, known quirks: anything every stage should know.">
            <textarea rows={4} className={inputClass} value={form.context} onChange={(e) => setForm({ ...form, context: e.target.value })} />
          </Field>
        </section>
        <div className="flex flex-wrap items-center gap-2 text-sm">
          <label className="flex items-center gap-2">
            <span className="text-subtle">Show agents of</span>
            <select aria-label="Show agents of" value={filter} onChange={(e) => setFilter(e.target.value)} className="rounded-md border border-border bg-bg px-2 py-1.5">
              {domainWorkflows.length > 1 && <option value="domain">{domain.name}'s workflows ({domainWorkflows.map((w) => w.name).join(", ")})</option>}
              {projectWorkflows.map((w) => (
                <option key={w.key} value={w.key}>
                  {w.name}
                  {usedBy.has(w.key) ? ` (used by ${domain.name})` : ""}
                </option>
              ))}
              <option value="all">All agents</option>
            </select>
          </label>
          <span className="text-xs text-subtle">
            {visible.length} agent{visible.length === 1 ? "" : "s"}
            {(filter === "domain" || filter === single) && own.length > used.length ? " (including agents with saved inputs)" : ""}
          </span>
        </div>
        {visible.map((s, i) => (
          <section key={s.key} className="space-y-3 card p-4">
            <h3 className="font-semibold">
              <span className="mr-2 text-xs tabular-nums text-subtle">{i + 1}</span>
              {s.title}
            </h3>
            {codeAgents.has(s.key) && monolithAgents.has(s.key) && (
              <p className="text-sm text-subtle">
                Changes code in <strong className="text-fg">the project&apos;s monolith</strong>
                {monolith && <span className="ml-1 font-mono text-xs">({monolith})</span>}: in the run&apos;s own checkout of it, on the feature branch, never in
                the read-only copy analysis reads. Nothing to set here.
              </p>
            )}
            {codeAgents.has(s.key) && !monolithAgents.has(s.key) && (
              <div className="grid gap-2 sm:grid-cols-[1fr_12rem]">
                <Field
                  label={whenNeeded.has(s.key) ? "Repository (only needed for cross-domain features)" : "Repository"}
                  hint={
                    whenNeeded.has(s.key)
                      ? `${s.title} is skipped for features that only use ${domain.name}; a cross-domain feature asks for it when it gets here.`
                      : hints[s.key] ?? `Where ${s.title} changes code for ${domain.name}: any git URL or path, the monolith included.`
                  }
                >
                  <div className="flex gap-2">
                    <input
                      aria-label={`${s.title} repository`}
                      className={`${inputClass} font-mono text-xs`}
                      value={form.inputs[s.key]?.repository ?? ""}
                      placeholder={inherited(s.key) ? `Inherited from ${inherited(s.key)!.title}: ${inherited(s.key)!.url}` : "https://github.com/acme/…"}
                      onChange={(e) => setForm({ ...form, inputs: { ...form.inputs, [s.key]: { ...form.inputs[s.key], repository: e.target.value } } })}
                    />
                    {monolith && (
                      <button
                        type="button"
                        className="shrink-0 rounded-md border border-border px-2 text-xs hover:bg-muted"
                        onClick={() => setForm({ ...form, inputs: { ...form.inputs, [s.key]: { ...form.inputs[s.key], repository: monolith } } })}
                      >
                        Use the monolith
                      </button>
                    )}
                  </div>
                </Field>
                <Field label="Base branch" hint="Empty: the repository's default (the monolith: the project's base branch).">
                  <input
                    aria-label={`${s.title} base branch`}
                    className={`${inputClass} font-mono text-xs`}
                    value={form.inputs[s.key]?.base_branch ?? ""}
                    onChange={(e) => setForm({ ...form, inputs: { ...form.inputs, [s.key]: { ...form.inputs[s.key], base_branch: e.target.value } } })}
                  />
                </Field>
              </div>
            )}
            <InputsEditor
              value={form.inputs[s.key]}
              onChange={(v) => setForm({ ...form, inputs: { ...form.inputs, [s.key]: v } })}
              notesHint={`Anything the ${s.title} agent should know for this domain.`}
            />
          </section>
        ))}
        <div className="sticky bottom-0 flex items-center gap-3 border-t border-border bg-bg py-3">
          <button type="submit" disabled={!dirty || save.isPending || missing.length > 0} className="rounded-md bg-accent px-4 py-1.5 text-sm font-medium text-white disabled:opacity-50">
            Save inputs
          </button>
          {missing.length > 0 && <span className="text-sm text-bad">Set the repository of {missing.map((s) => s.title).join(", ")}</span>}
          {dirty && <span className="text-sm text-warn">Unsaved changes</span>}
          {save.isSuccess && !dirty && <span className="text-sm text-ok">Saved</span>}
          {save.error && <span className="text-sm text-bad">{(save.error as Error).message}</span>}
        </div>
      </form>
    </Guarded>
  );
}

function Details({ domain }: { domain: Domain }) {
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const { data: domains } = useDomains();
  const runs = domains?.find((d) => d.key === domain.key)?.runs ?? 0;
  const { data: workflows = [] } = useWorkflows();
  const projectDefault = useProjectDefaultWorkflow();
  const projectDefaultName = workflows.find((w) => w.key === projectDefault)?.name ?? "Standard migration";
  const [name, setName] = useState(domain.name);
  const [description, setDescription] = useState(domain.description);
  const [defaultWorkflow, setDefaultWorkflow] = useState(domain.default_workflow ?? "");
  const save = useMutation({
    mutationFn: () => api.updateDomain(domain.key, { name: name.trim(), description, default_workflow: defaultWorkflow }),
    onSuccess: (d) => {
      queryClient.setQueryData(["domain", domain.key], d);
      queryClient.invalidateQueries({ queryKey: ["domains"] });
    },
  });
  const remove = useMutation({
    mutationFn: () => api.deleteDomain(domain.key, true),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["domains"] });
      queryClient.invalidateQueries({ queryKey: ["runs"] });
      queryClient.invalidateQueries({ queryKey: ["discovery"] });
      navigate("/domains");
    },
  });

  return (
    <Guarded permission="domains.manage">
      <div className="max-w-2xl space-y-8">
        <form
          className="space-y-4"
          onSubmit={(e) => {
            e.preventDefault();
            save.mutate();
          }}
        >
          <Field label="Name">
            <input className={inputClass} value={name} onChange={(e) => setName(e.target.value)} />
          </Field>
          <Field label="Description" hint="Also given to the agents.">
            <textarea rows={3} className={inputClass} value={description} onChange={(e) => setDescription(e.target.value)} />
          </Field>
          <Field
            label="Default workflow"
            hint="Preselected when starting a migration in this domain. Leave it on the project's default (Project settings) unless this domain needs another one: a domain default comes first."
          >
            <select className={inputClass} value={defaultWorkflow} onChange={(e) => setDefaultWorkflow(e.target.value)}>
              <option value="">Project default ({projectDefaultName})</option>
              {workflows
                .filter((w) => w.scope === "operation")
                .map((w) => (
                  <option key={w.key} value={w.key}>
                    {w.name}
                  </option>
                ))}
            </select>
          </Field>
          <div className="flex items-center gap-3">
            <button type="submit" disabled={!name.trim() || save.isPending} className="rounded-md bg-accent px-4 py-1.5 text-sm font-medium text-white disabled:opacity-50">
              Save details
            </button>
            {save.isSuccess && <span className="text-sm text-ok">Saved</span>}
            {save.error && <span className="text-sm text-bad">{(save.error as Error).message}</span>}
          </div>
        </form>
        <section className="space-y-2 border-t border-border pt-6">
          <h3 className="font-semibold">Delete domain</h3>
          <p className="text-sm text-subtle">
            Deletes the domain with everything recorded for it: its migration and feature-listing runs (documents, approvals, workspaces), its feature list, its
            cross-domain dependencies and the contracts it provides. This can't be undone.
            {runs > 0 && ` It has ${runs} migration run${runs === 1 ? "" : "s"}.`}
          </p>
          <button
            className="rounded-md border border-bad/50 px-3 py-1.5 text-sm font-medium text-bad hover:bg-bad/10 disabled:opacity-50"
            disabled={remove.isPending}
            onClick={() => {
              const typed = window.prompt(`Type ${domain.key} to delete the ${domain.name} domain and all its runs.`);
              if (typed?.trim() === domain.key) remove.mutate();
            }}
          >
            Delete {domain.name} and its runs
          </button>
          {remove.error && <p className="text-sm text-bad">{(remove.error as Error).message}</p>}
        </section>
      </div>
    </Guarded>
  );
}

/** The agents are loaded for this tab only: the other tabs don't wait for every agent's instructions. */
function AgentInputsTab({ domain }: { domain: Domain }) {
  const { data: agents } = useAgents();
  if (!agents) return <p className="text-subtle">Loading…</p>;
  return <AgentInputsForm domain={domain} agents={agents} />;
}

export function DomainPage() {
  const { domainKey = "" } = useParams();
  const [params, setParams] = useSearchParams();
  const tab = (params.get("tab") as Tab) || "features";
  const { data: domain, error } = useQuery({ queryKey: ["domain", domainKey], queryFn: () => api.domain(domainKey) });

  if (error) return <p className="text-bad">{(error as Error).message}</p>;
  if (!domain) return <p className="text-subtle">Loading…</p>;

  return (
    <div className="space-y-6">
      <div>
        <Link to="/domains" className="text-sm text-subtle hover:text-fg">
          ← All domains
        </Link>
        <div className="mt-3 flex items-center gap-3">
          <DomainAvatar name={domain.name} domainKey={domain.key} size="h-11 w-11 text-lg" />
          <div>
            <div className="flex flex-wrap items-baseline gap-3">
              <h1 className="text-2xl font-semibold tracking-tight">{domain.name}</h1>
              <code className="text-xs text-subtle">{domain.key}</code>
            </div>
            {domain.description && <p className="mt-0.5 max-w-3xl text-sm text-subtle">{domain.description}</p>}
          </div>
        </div>
      </div>
      <nav className="flex gap-4 border-b border-border text-sm">
        {TABS.map((t) => (
          <button
            key={t.key}
            onClick={() => setParams({ tab: t.key }, { replace: true })}
            className={`-mb-px border-b-2 pb-2 ${tab === t.key ? "border-accent font-medium" : "border-transparent text-subtle hover:text-fg"}`}
          >
            {t.label}
          </button>
        ))}
      </nav>
      {tab === "features" && <DomainFeatures domain={domain} />}
      {tab === "docs" && <Documentation domain={domain} />}
      {tab === "inputs" && <AgentInputsTab domain={domain} />}
      {tab === "boundary" && <Boundary key={domain.key} domain={domain} />}
      {tab === "dependencies" && <Dependencies domain={domain} />}
      {tab === "module" && <ModuleParity domain={domain.key} />}
      {tab === "details" && <Details domain={domain} />}
    </div>
  );
}
