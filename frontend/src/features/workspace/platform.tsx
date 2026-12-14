"use client";
import { Modal } from "@/components/modal";
/* eslint-disable @next/next/no-img-element */
import Link from "next/link";
import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useForm } from "react-hook-form";
import { zodResolver } from "@hookform/resolvers/zod";
import { z } from "zod";
import { Home, FolderOpen, Settings, Search, LogOut, Plus } from "lucide-react";
import { api } from "@/lib/api";
import { uploadAsset } from "@/lib/assets";
import { getWorkspaces } from "@/lib/api/client";
import type { Workspace, Project, Asset, Job } from "@/lib/types";
import { JobScreen } from "@/features/jobs/job-screen";
import { QualityReviewPanel } from "@/features/review/quality-review";

export function ErrorNotice({ error }: { error: unknown }) {
  return error ? (
    <div className="error-notice" role="alert">
      {error instanceof Error ? error.message : String(error)}
    </div>
  ) : null;
}
export function Status({ state }: { state: string }) {
  return (
    <span className={"status " + state}>{state.replaceAll("_", " ")}</span>
  );
}
export function WorkspaceEntry() {
  const router = useRouter();
  const client = useQueryClient();
  const { data, error, isPending } = useQuery({
    queryKey: ["workspaces"],
    queryFn: getWorkspaces,
  });
  const [name, setName] = useState(""),
    [slug, setSlug] = useState(""),
    [busy, setBusy] = useState(false),
    [failure, setFailure] = useState("");
  useEffect(() => {
    if (data?.items.length) router.replace("/w/" + data.items[0].slug);
  }, [data, router]);
  async function create(event: React.FormEvent) {
    event.preventDefault();
    setBusy(true);
    try {
      const workspace = await api<Workspace>("/workspaces", "POST", {
        name,
        slug,
      });
      await client.invalidateQueries({ queryKey: ["workspaces"] });
      router.push("/w/" + workspace.slug);
    } catch (e) {
      setFailure((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <main className="auth-page">
      <Link className="brand" href="/">
        FABLIS<span>Image dataset studio</span>
      </Link>
      <section className="panel form-stack">
        <h1>{isPending ? "Opening workspace…" : "Create a workspace"}</h1>
        <ErrorNotice error={error ?? failure} />
        {!isPending && !data?.items.length && (
          <form className="form-stack" onSubmit={create}>
            <label>
              Workspace name
              <input
                required
                maxLength={100}
                value={name}
                onChange={(e) => {
                  setName(e.target.value);
                  setSlug(
                    e.target.value
                      .toLowerCase()
                      .replace(/[^a-z0-9]+/g, "-")
                      .replace(/^-|-$/g, ""),
                  );
                }}
              />
            </label>
            <label>
              Workspace address
              <input
                required
                pattern="[a-z0-9]+(-[a-z0-9]+)*"
                minLength={2}
                value={slug}
                onChange={(e) => setSlug(e.target.value)}
              />
            </label>
            <button disabled={busy}>
              {busy ? "Creating…" : "Create workspace"}
            </button>
          </form>
        )}
      </section>
    </main>
  );
}
export function Platform({
  slug,
  segments,
}: {
  slug: string;
  segments: string[];
}) {
  const client = useQueryClient(),
    router = useRouter();
  const [command, setCommand] = useState(false),
    [search, setSearch] = useState("");
  const { data: workspaces } = useQuery({
    queryKey: ["workspaces"],
    queryFn: getWorkspaces,
  });
  const ws = workspaces?.items.find((w) => w.slug === slug);
  const { data: projects } = useQuery({
    queryKey: ["projects", ws?.id],
    enabled: !!ws,
    queryFn: () =>
      api<{ items: Project[] }>("/workspaces/" + ws!.id + "/projects"),
  });
  const { data: jobs } = useQuery({
    queryKey: ["jobs", ws?.id],
    enabled: !!ws,
    queryFn: () => api<{ items: Job[] }>("/workspaces/" + ws!.id + "/jobs"),
    refetchInterval: 5000,
  });
  const { data: credits } = useQuery({
    queryKey: ["credits", ws?.id],
    enabled: !!ws,
    queryFn: () =>
      api<{ available: string; held: string }>(
        "/workspaces/" + ws!.id + "/credits",
      ),
    refetchInterval: 5000,
  });
  useEffect(() => {
    function handle(e: KeyboardEvent) {
      if ((e.ctrlKey || e.metaKey) && e.key === "k") {
        e.preventDefault();
        setCommand((value) => !value);
      }
      if (e.key === "Escape") setCommand(false);
    }
    window.addEventListener("keydown", handle);
    return () => window.removeEventListener("keydown", handle);
  }, []);
  useEffect(() => {
    if (!ws) return;
    const source = new EventSource("/api/v1/workspaces/" + ws.id + "/events");
    source.addEventListener(
      "job.state_changed",
      () => void client.invalidateQueries({ queryKey: ["jobs", ws.id] }),
    );
    return () => source.close();
  }, [ws, client]);
  async function logout() {
    await api("/auth/logout", "POST");
    client.clear();
    router.push("/login");
  }
  if (!ws)
    return (
      <main className="content">
        <p>
          {workspaces
            ? "Workspace not found or access denied."
            : "Opening workspace…"}
        </p>
        <Link href="/">Choose workspace</Link>
      </main>
    );
  const base = "/w/" + slug,
    section = segments[0] ?? "dashboard";
  return (
    <div className="workspace">
      <aside className="rail">
        <Link className="brand" href={base}>
          FABLIS<span>Image dataset studio</span>
        </Link>
        <nav className="rail-navigation">
          <Link className="nav-link" href={base}>
            <Home size={17} />
            Dashboard
          </Link>
          <Link className="nav-link" href={base + "/projects"}>
            <FolderOpen size={17} />
            Projects
          </Link>
          <Link className="nav-link" href={base + "/settings/general"}>
            <Settings size={17} />
            Settings
          </Link>
        </nav>
        <div className="rail-note">
          <p>Your role · {ws.role}</p>
          <button className="secondary" onClick={() => void logout()}>
            <LogOut size={15} />
            Sign out
          </button>
        </div>
      </aside>
      <div className="workspace-body">
        <header className="topbar">
          <select
            aria-label="Workspace"
            value={slug}
            onChange={(e) => router.push("/w/" + e.target.value)}
          >
            {workspaces?.items.map((w) => (
              <option key={w.id} value={w.slug}>
                {w.name}
              </option>
            ))}
          </select>
          <div className="topbar-actions">
            <button className="secondary" onClick={() => setCommand(true)}>
              <Search size={15} />
              Search · Ctrl K
            </button>
            <Link href={base + "/settings/usage"}>
              {Number(credits?.available ?? 0).toLocaleString()} credits ·{" "}
              {Number(credits?.held ?? 0)} held
            </Link>
          </div>
        </header>
        <main className="content">
          {(section === "dashboard" || section === "projects") &&
            !segments[1] && (
              <Dashboard
                ws={ws}
                projects={projects?.items ?? []}
                jobs={jobs?.items ?? []}
              />
            )}
          {section === "projects" && segments[1] && segments[2] === "new" && (
            <Composer ws={ws} projectId={segments[1]} />
          )}
          {section === "projects" && segments[1] && !segments[2] && (
            <ProjectView ws={ws} projectId={segments[1]} />
          )}
          {section === "jobs" && segments[1] && (
            <JobScreen
              key={segments[1]}
              ws={ws}
              jobId={segments[1]}
              tab={segments[2] ?? "plan"}
            />
          )}
          {section === "settings" && (
            <SettingsScreen
              key={segments[1] ?? "general"}
              ws={ws}
              tab={segments[1] ?? "general"}
            />
          )}
        </main>
      </div>
      {command && (
        <div className="dialog-backdrop">
          <Modal onClose={() => setCommand(false)} label="Search workspace"
            className="panel command-palette"
          >
            <div className="section-heading">
              <h2>Search workspace</h2>
              <button className="secondary" onClick={() => setCommand(false)}>
                Close
              </button>
            </div>
            <input
              autoFocus
              aria-label="Search"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="Project or dataset name"
            />
            <div className="command-results">
              {projects?.items
                .filter((p) =>
                  p.name.toLowerCase().includes(search.toLowerCase()),
                )
                .map((p) => (
                  <Link
                    key={p.id}
                    href={base + "/projects/" + p.id}
                    onClick={() => setCommand(false)}
                  >
                    {p.name}
                  </Link>
                ))}
              {jobs?.items
                .filter((j) =>
                  j.title.toLowerCase().includes(search.toLowerCase()),
                )
                .map((j) => (
                  <Link
                    key={j.id}
                    href={base + "/jobs/" + j.id + "/plan"}
                    onClick={() => setCommand(false)}
                  >
                    {j.title}
                  </Link>
                ))}
            </div>
          </Modal>
        </div>
      )}
    </div>
  );
}
function jobTab(job: Job) {
  return job.state === "completed"
    ? "report"
    : job.state.startsWith("preview")
      ? "preview"
      : [
            "running",
            "queued",
            "awaiting_checkpoint",
            "paused_budget",
            "finalizing",
            "failed",
          ].includes(job.state)
        ? "run"
        : "plan";
}
function Dashboard({
  ws,
  projects,
  jobs,
}: {
  ws: Workspace;
  projects: Project[];
  jobs: Job[];
}) {
  const client = useQueryClient(),
    base = "/w/" + ws.slug;
  const [name, setName] = useState(""),
    [busy, setBusy] = useState(false),
    [error, setError] = useState("");
  const attention = jobs.filter((j) =>
    [
      "needs_input",
      "plan_ready",
      "preview_ready",
      "awaiting_checkpoint",
      "paused_budget",
      "failed",
    ].includes(j.state),
  );
  async function create(event: React.FormEvent) {
    event.preventDefault();
    setBusy(true);
    try {
      await api("/workspaces/" + ws.id + "/projects", "POST", {
        name,
        description: "",
      });
      setName("");
      await client.invalidateQueries({ queryKey: ["projects", ws.id] });
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  function list(rows: Job[]) {
    return (
      <div className="job-list">
        {rows.map((j) => (
          <Link key={j.id} href={base + "/jobs/" + j.id + "/" + jobTab(j)}>
            <strong>{j.title}</strong>
            <Status state={j.state} />
          </Link>
        ))}
      </div>
    );
  }
  return (
    <>
      <div className="page-heading">
        <div>
          <h1>Your workspace</h1>
          <p>Plan your datasets. Inspect every result.</p>
        </div>
        {projects[0] && ws.role !== "viewer" && (
          <Link
            className="button"
            href={base + "/projects/" + projects[0].id + "/new"}
          >
            <Plus size={16} />
            New dataset
          </Link>
        )}
      </div>
      <ErrorNotice error={error} />
      <section className="panel">
        <h2>Needs you ({attention.length})</h2>
        {attention.length ? (
          list(attention)
        ) : (
          <p className="muted">No datasets need your attention.</p>
        )}
      </section>
      <section className="panel">
        <h2>Projects</h2>
        {ws.role !== "viewer" && (
          <form className="inline-form" onSubmit={create}>
            <input
              aria-label="Project name"
              placeholder="New project name"
              maxLength={150}
              required
              value={name}
              onChange={(e) => setName(e.target.value)}
            />
            <button disabled={busy}>Create project</button>
          </form>
        )}
        <div className="project-list">
          {projects.map((p) => (
            <div key={p.id}>
              <Link href={base + "/projects/" + p.id}>
                <strong>{p.name}</strong>
              </Link>
              {ws.role !== "viewer" && (
                <Link
                  className="button secondary"
                  href={base + "/projects/" + p.id + "/new"}
                >
                  New dataset →
                </Link>
              )}
            </div>
          ))}
        </div>
        {!projects.length && (
          <p className="empty">
            Create a project to add references and request your first dataset.
          </p>
        )}
      </section>
      <section className="panel">
        <h2>All datasets</h2>
        {jobs.length ? (
          list(jobs)
        ) : (
          <p className="empty">
            Describe what you need and attach reference photos.
          </p>
        )}
      </section>
    </>
  );
}
function ProjectView({ ws, projectId }: { ws: Workspace; projectId: string }) {
  const { data: p } = useQuery({
    queryKey: ["project", projectId],
    queryFn: () => api<Project>("/projects/" + projectId),
  });
  const { data: jobs } = useQuery({
    queryKey: ["project-jobs", projectId],
    queryFn: () => api<{ items: Job[] }>("/projects/" + projectId + "/jobs"),
  });
  const { data: assets } = useQuery({
    queryKey: ["assets", projectId],
    queryFn: () =>
      api<{ items: Asset[] }>("/projects/" + projectId + "/assets"),
  });
  const base = "/w/" + ws.slug;
  return (
    <>
      <div className="page-heading">
        <h1>{p?.name ?? "Project"}</h1>
        <Link
          className="button"
          href={base + "/projects/" + projectId + "/new"}
        >
          New dataset
        </Link>
      </div>
      <section className="panel">
        <h2>Dataset requests</h2>
        <div className="job-list">
          {jobs?.items.map((j) => (
            <Link key={j.id} href={base + "/jobs/" + j.id + "/" + jobTab(j)}>
              <strong>{j.title}</strong>
              <Status state={j.state} />
            </Link>
          ))}
        </div>
      </section>
      <section className="panel">
        <h2>Reference library</h2>
        <div className="asset-grid">
          {assets?.items.map((a) => (
            <div className="asset" key={a.id}>
              <img src={a.thumb_url ?? a.url} alt={a.original_filename} />
              <span>{a.original_filename}</span>
              <Status state={a.status} />
            </div>
          ))}
        </div>
      </section>
    </>
  );
}
const composerSchema = z.object({
  prompt: z.string().min(5).max(12000),
  target: z.string(),
  label: z.enum(["", "classification", "bbox", "mask"]),
  quality: z.enum(["fast", "balanced", "strict"]),
});
function Composer({ ws, projectId }: { ws: Workspace; projectId: string }) {
  const router = useRouter(),
    client = useQueryClient();
  const [selected, setSelected] = useState<string[]>([]),
    [busy, setBusy] = useState(false),
    [error, setError] = useState("");
  const [uploading, setUploading] = useState(""),
    [rights, setRights] = useState(false);
  const { data: library } = useQuery({
    queryKey: ["assets", projectId],
    queryFn: () =>
      api<{ items: Asset[] }>("/projects/" + projectId + "/assets"),
  });
  const form = useForm<z.infer<typeof composerSchema>>({
    resolver: zodResolver(composerSchema),
    defaultValues: { prompt: "", target: "", label: "", quality: "balanced" },
  });
  useEffect(() => {
    const draft = localStorage.getItem("draft:" + projectId);
    if (draft) {
      try {
        form.reset(JSON.parse(draft));
      } catch {}
    }
    return form.subscribe({
      formState: { values: true },
      callback: ({ values }) =>
        localStorage.setItem("draft:" + projectId, JSON.stringify(values)),
    });
  }, [projectId, form]);
  async function upload(files: FileList | null) {
    if (!files) return;
    setBusy(true);
    setError("");
    try {
      for (const file of Array.from(files)) {
        if (
          !["image/jpeg", "image/png", "image/webp"].includes(file.type) ||
          file.size > 25 * 1024 * 1024
        )
          throw new Error("Use JPEG, PNG, or WebP up to 25 MB.");
        setUploading("Uploading " + file.name);
        const asset = await uploadAsset(projectId,file);
        setSelected((ids) => [...ids, asset.id]);
        await client.invalidateQueries({ queryKey: ["assets", projectId] });
      }
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
      setUploading("");
    }
  }
  async function submit(values: z.infer<typeof composerSchema>) {
    setBusy(true);
    setError("");
    try {
      const overrides: Record<string, unknown> = {
        quality_level: values.quality,
      };
      if (values.target) {
        const count = Number(values.target);
        if (!Number.isInteger(count) || count < 1 || count > 50000)
          throw new Error("Target must be 1–50,000.");
        overrides.target_count = count;
      }
      if (values.label) overrides.label_type = values.label;
      const job = await api<Job>("/projects/" + projectId + "/jobs", "POST", {
        prompt: values.prompt,
        reference_asset_ids: selected,
        overrides,
      });
      localStorage.removeItem("draft:" + projectId);
      router.push("/w/" + ws.slug + "/jobs/" + job.id + "/plan");
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <>
      <h1>Describe your dataset</h1>
      <p className="muted">
        The planner reads your request and reference photos before proposing
        work.
      </p>
      <ErrorNotice error={error} />
      <form onSubmit={form.handleSubmit(submit)} className="composer">
        <section className="panel form-stack">
          <label>
            What do you need?
            <textarea
              {...form.register("prompt")}
              placeholder="Add a dent, a crack and dust to four sides of 400 cars."
            />
          </label>
          {form.formState.errors.prompt && (
            <p role="alert">{form.formState.errors.prompt.message}</p>
          )}
          <details>
            <summary>Options</summary>
            <div className="form-row">
              <label>
                Target count
                <input
                  type="number"
                  min={1}
                  max={50000}
                  {...form.register("target")}
                />
              </label>
              <label>
                Label type
                <select {...form.register("label")}>
                  <option value="">Let the planner choose</option>
                  <option value="classification">Classification</option>
                  <option value="bbox">Bounding boxes</option>
                  <option value="mask">Segmentation masks</option>
                </select>
              </label>
              <label>
                Quality
                <select {...form.register("quality")}>
                  <option value="fast">Fast</option>
                  <option value="balanced">Balanced</option>
                  <option value="strict">Strict</option>
                </select>
              </label>
            </div>
          </details>
        </section>
        <section className="panel form-stack">
          <h2>Reference images (optional for new images)</h2>
          <p className="muted">Create new images from your description, or add references.
            Editing and source-based variations require an input image.</p>
          <label className="upload-zone">
            Add reference photos
            <input
              type="file"
              multiple
              accept="image/jpeg,image/png,image/webp"
              disabled={busy}
              onChange={(e) => {
                void upload(e.target.files);
                e.target.value = "";
              }}
            />
            <small>JPEG, PNG, WebP · 25 MB each · 8,000 px maximum side</small>
          </label>
          <p role="status">{uploading}</p>
          <div className="asset-grid">
            {library?.items
              .filter((a) => a.status === "ready")
              .map((a) => (
                <label
                  key={a.id}
                  className={
                    "asset " + (selected.includes(a.id) ? "selected" : "")
                  }
                >
                  <img src={a.thumb_url ?? a.url} alt={a.original_filename} />
                  <span>
                    <input
                      type="checkbox"
                      checked={selected.includes(a.id)}
                      onChange={(e) =>
                        setSelected((ids) =>
                          e.target.checked
                            ? [...ids, a.id]
                            : ids.filter((i) => i !== a.id),
                        )
                      }
                    />
                    {a.original_filename}
                  </span>
                </label>
              ))}
          </div>
          <label className="checkbox-label">
            <input
              type="checkbox"
              checked={rights}
              onChange={(e) => setRights(e.target.checked)}
            />
            I have the rights to use these images.
          </label>
        </section>
        <div className="actionbar">
          <span>{selected.length} references selected</span>
          <button disabled={busy || (selected.length > 0 && !rights)}>
            {busy ? "Creating…" : "Create plan"}
          </button>
        </div>
      </form>
    </>
  );
}
function SettingsScreen({ ws, tab }: { ws: Workspace; tab: string }) {
  const client = useQueryClient();
  const [name, setName] = useState(""),
    [url, setUrl] = useState(""),
    [secret, setSecret] = useState("");
  const [failure, setFailure] = useState(""),
    [busy, setBusy] = useState(false);
  const [inviteEmail,setInviteEmail] = useState("");
  const [inviteRole,setInviteRole] = useState("viewer");
  const admin = ["admin", "owner"].includes(ws.role);
  const endpoint =
    tab === "usage"
      ? "credits/ledger"
      : tab === "members"
        ? "members"
        : tab === "adapters"
          ? "adapters"
          : ["api-keys", "webhooks", "gpu-workers"].includes(tab)
            ? tab
            : null;
  const { data, error, dataUpdatedAt } = useQuery({
    queryKey: ["settings", ws.id, tab],
    enabled: !!endpoint && (!["api-keys", "webhooks"].includes(tab) || admin),
    queryFn: () =>
      api<{
        items: Record<string, unknown>[];
        enabled?: boolean;
        allowed_models?: string[];
      }>("/workspaces/" + ws.id + "/" + endpoint),
    refetchInterval: tab === "gpu-workers" ? 10000 : false,
  });
  async function save(path: string, body: unknown, method = "POST") {
    setBusy(true);
    setFailure("");
    try {
      const result = await api<{ secret?: string; token?: string } | undefined>(
        "/workspaces/" + ws.id + path,
        method,
        body,
      );
      if (result?.secret || result?.token)
        setSecret(result.secret ?? result.token ?? "");
      await client.invalidateQueries({ queryKey: ["settings", ws.id, tab] });
      await client.invalidateQueries({ queryKey: ["workspaces"] });
    } catch (e) {
      setFailure((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <>
      <h1>Workspace settings</h1>
      <nav className="tabs">
        {[
          "general",
          "members",
          "api-keys",
          "webhooks",
          "adapters",
          "gpu-workers",
          "usage",
        ].map((name) => (
          <Link
            key={name}
            className={name === tab ? "active" : ""}
            href={"/w/" + ws.slug + "/settings/" + name}
          >
            {name.replaceAll("-", " ")}
          </Link>
        ))}
      </nav>
      <ErrorNotice error={error ?? failure} />
      {tab === "members" && admin && <form className="inline-form" onSubmit={e => {
        e.preventDefault(); void save("/invitations",{email:inviteEmail,role:inviteRole});
      }}>
        <label>Invite email<input type="email" required value={inviteEmail} onChange={e => setInviteEmail(e.target.value)} /></label>
        <label>Role<select value={inviteRole} onChange={e => setInviteRole(e.target.value)}>
          {["viewer","editor","admin"].map(role => <option key={role}>{role}</option>)}
        </select></label><button disabled={busy}>Send invitation</button>
        <p className="muted">The invitation expires in seven days. The recipient must verify this email before joining.</p>
      </form>}
      <section className="panel form-stack">
        <h2>{tab.replaceAll("-", " ")}</h2>
        {tab === "gpu-workers" && (
          <>
            <p>
              Connect a development GPU session. Workers poll for generation
              tasks and use renewable leases.
            </p>
            {!data?.enabled && (
              <p className="notice">
                Set FABLIS_GPU_ENABLED=true on the backend and restart the app
                services to enable development workers.
              </p>
            )}
            {admin && (
              <form
                className="form-stack"
                onSubmit={(e) => {
                  e.preventDefault();
                  void save("/gpu-workers", {
                    name,
                    models: data?.allowed_models?.slice(0, 1) ?? [],
                    ttl_hours: 12,
                  });
                }}
              >
                <label>
                  Worker name
                  <input
                    required
                    value={name}
                    maxLength={100}
                    placeholder="Kaggle session"
                    onChange={(e) => setName(e.target.value)}
                  />
                </label>
                <p className="muted">
                  Model: {data?.allowed_models?.[0] ?? "Loading"}. Credentials
                  expire after 12 hours.
                </p>
                <button disabled={busy || !data?.enabled}>
                  Create worker credentials
                </button>
              </form>
            )}
          </>
        )}
        {tab === "general" && (
          <>
            <p>{ws.name}</p>
            <p>Workspace address · {ws.slug}</p>
            <p>Your role · {ws.role}</p>
            {admin && (
              <form
                className="inline-form"
                onSubmit={(e) => {
                  e.preventDefault();
                  void save("", { name: name || ws.name }, "PATCH");
                }}
              >
                <label>
                  Workspace name
                  <input
                    value={name}
                    placeholder={ws.name}
                    maxLength={100}
                    onChange={(e) => setName(e.target.value)}
                  />
                </label>
                <button disabled={busy}>Save workspace</button>
              </form>
            )}
          </>
        )}
        {admin && tab === "api-keys" && (
          <form
            className="form-stack"
            onSubmit={(e) => {
              e.preventDefault();
              void save("/api-keys", {
                name,
                scopes: ["jobs:read", "jobs:write", "exports:read"],
              });
            }}
          >
            <label>
              API key name
              <input
                required
                value={name}
                maxLength={100}
                onChange={(e) => setName(e.target.value)}
              />
            </label>
            <p className="muted">
              Scopes · jobs:read, jobs:write, exports:read
            </p>
            <button disabled={busy}>Create API key</button>
          </form>
        )}
        {admin && tab === "webhooks" && (
          <form
            className="form-stack"
            onSubmit={(e) => {
              e.preventDefault();
              void save("/webhooks", {
                url,
                events: ["job.completed", "job.failed", "export.ready"],
              });
            }}
          >
            <label>
              Webhook URL
              <input
                required
                type="url"
                value={url}
                onChange={(e) => setUrl(e.target.value)}
                placeholder="https://example.com/webhook"
              />
            </label>
            <button disabled={busy}>Create webhook</button>
          </form>
        )}
        {secret && (
          <div className="notice" role="status">
            <p>Copy this secret now. It is shown once.</p>
            <code style={{ overflowWrap: "anywhere" }}>{secret}</code>
            <button className="secondary" onClick={() => setSecret("")}>
              Dismiss secret
            </button>
          </div>
        )}
        {data?.items.map((row, index) => (
          <details key={index}>
            <summary>
              {String(
                row.name ?? row.email ?? row.description ?? row.id ?? "Record",
              )}
            </summary>
            <pre>{JSON.stringify(row, null, 2)}</pre>
            {tab === "gpu-workers" && (
              <p>
                {row.revoked_at
                  ? "Revoked"
                  : new Date(String(row.expires_at)).getTime() < dataUpdatedAt
                    ? "Expired"
                    : row.last_seen_at &&
                        dataUpdatedAt -
                          new Date(String(row.last_seen_at)).getTime() <
                          120000
                      ? "Online"
                      : "Offline"}
              </p>
            )}
            {admin && ["api-keys", "webhooks", "gpu-workers"].includes(tab) && (
              <button
                disabled={busy}
                className="secondary"
                onClick={() =>
                  void save("/" + tab + "/" + row.id, undefined, "DELETE")
                }
              >
                {tab === "api-keys"
                  ? "Revoke key"
                  : tab === "gpu-workers"
                    ? "Revoke worker"
                    : "Disable webhook"}
              </button>
            )}
            {admin && tab === "members" && (
              <label>
                Role
                <select
                  value={String(row.role)}
                  onChange={(e) =>
                    void save(
                      "/members/" + row.id,
                      { role: e.target.value },
                      "PATCH",
                    )
                  }
                >
                  {["viewer", "editor", "admin", "owner"].map((role) => (
                    <option key={role}>{role}</option>
                  ))}
                </select>
              </label>
            )}
            {admin && tab === "adapters" && (
              <button
                disabled={busy || !row.enabled}
                onClick={() =>
                  void save(
                    "/adapters/" + row.id,
                    {
                      enabled: !row.workspace_enabled,
                      config: row.config ?? {},
                    },
                    "PATCH",
                  )
                }
              >
                {row.workspace_enabled ? "Disable adapter" : "Enable adapter"}
              </button>
            )}
          </details>
        ))}
        {!admin && ["api-keys", "webhooks"].includes(tab) && (
          <p>An administrator manages these settings.</p>
        )}
        {admin && tab === "adapters" && <QualityReviewPanel workspaceId={ws.id}
          adapters={data?.items.map(row => ({id:String(row.id),name:String(row.name),kind:String(row.kind)})) || []} />}
      </section>
    </>
  );
}
