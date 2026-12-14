"use client";
import { Modal } from "@/components/modal";
/* eslint-disable @next/next/no-img-element */
import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { useRouter } from "next/navigation";

type Project = { id: string; name: string };
type Asset = { id: string; filename: string; class_name: string };
type Spec = {
  title: string;
  prompt: string;
  target_count: number;
  classes: string[];
  reference_asset_ids: string[];
  label_type: "classification";
  quality_level: "balanced";
};
type Report = {
  generated: number;
  accepted: number;
  rejected: number;
  review: number;
  target: number;
  classes: Record<string, number>;
  gaps: string[];
  notice: string;
};
type Job = {
  id: string;
  title: string;
  state: string;
  version: number;
  spec: Spec;
  generated: number;
  error: string | null;
  report: Report | null;
  plans: { version: number; spec: Spec; created_at: string }[];
  events: { to_state: string; reason: string; created_at: string }[];
};
type Output = {
  id: string;
  class_name: string;
  status: string;
  score: number;
  checks: Record<string, unknown>;
  provenance: Record<string, unknown>;
};

async function api<T>(
  path: string,
  method = "GET",
  body?: unknown,
): Promise<T> {
  const response = await fetch("/api/v1" + path, {
    method,
    cache: "no-store",
    headers:
      body instanceof FormData ? {} : { "Content-Type": "application/json" },
    body:
      body instanceof FormData ? body : body ? JSON.stringify(body) : undefined,
  });
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    throw new Error(
      typeof data.detail === "string"
        ? data.detail
        : "Check the form and try again.",
    );
  }
  return response.json();
}
const message = (error: unknown) =>
  error instanceof Error ? error.message : "Request failed";
function Status({ value }: { value: string }) {
  return (
    <span className={"status " + value}>{value.replaceAll("_", " ")}</span>
  );
}
function Shell({ children }: { children: React.ReactNode }) {
  return (
    <div className="workspace">
      <aside className="rail">
        <Link className="brand" href="/">
          FABLIS<span>Dataset studio</span>
        </Link>
        <Link className="nav-link" href="/">
          ▦ &nbsp; Workspace
        </Link>
        <div className="rail-note">
          <strong>Local MVP</strong>
          <p>Classification datasets from labeled reference variations.</p>
          <Status value="CPU available" />
          <p>Kaggle worker awaiting connection.</p>
        </div>
      </aside>
      <div className="workspace-body">
        <header className="topbar">
          <span>Personal workspace</span>
          <span className="muted">Shared local development</span>
        </header>
        <main className="content">{children}</main>
      </div>
    </div>
  );
}
function ErrorNotice({ error }: { error: string }) {
  return (
    error && (
      <div role="alert" className="error-notice">
        {error}
      </div>
    )
  );
}
export function Dashboard() {
  const [projects, setProjects] = useState<Project[]>([]),
    [jobs, setJobs] = useState<Job[]>([]);
  const [name, setName] = useState(""),
    [error, setError] = useState("");
  const [busy, setBusy] = useState(false),
    [loading, setLoading] = useState(true);
  const load = useCallback(async () => {
    try {
      const [p, j] = await Promise.all([
        api<{ items: Project[] }>("/projects"),
        api<{ items: Job[] }>("/jobs"),
      ]);
      setProjects(p.items);
      setJobs(j.items);
      setError("");
    } catch (e) {
      setError(message(e));
    } finally {
      setLoading(false);
    }
  }, []);
  useEffect(() => {
    void Promise.resolve().then(load);
    const timer = setInterval(load, 5000);
    return () => clearInterval(timer);
  }, [load]);
  async function create(event: React.FormEvent) {
    event.preventDefault();
    setBusy(true);
    try {
      await api("/projects", "POST", { name });
      setName("");
      await load();
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <Shell>
      <div className="page-heading">
        <div>
          <h1>Your datasets</h1>
          <p>From reference images to a reviewed training dataset.</p>
        </div>
      </div>
      <ErrorNotice error={error} />
      <div className="stats">
        <div>
          <span>Projects</span>
          <strong>{projects.length}</strong>
        </div>
        <div>
          <span>Dataset requests</span>
          <strong>{jobs.length}</strong>
        </div>
        <div>
          <span>Completed</span>
          <strong>{jobs.filter((j) => j.state === "completed").length}</strong>
        </div>
      </div>
      <section className="panel">
        <h2>Projects</h2>
        <form className="inline-form" onSubmit={create}>
          <input
            aria-label="Project name"
            placeholder="Project name, e.g. Vehicle inspection"
            required
            maxLength={100}
            value={name}
            onChange={(e) => setName(e.target.value)}
          />
          <button disabled={busy || !name.trim()}>Create project</button>
        </form>
        {loading ? (
          <p>Loading workspace…</p>
        ) : projects.length ? (
          <div className="project-list">
            {projects.map((p) => (
              <div key={p.id}>
                <strong>{p.name}</strong>
                <Link
                  className="button secondary"
                  href={"/projects/" + p.id + "/new"}
                >
                  New dataset →
                </Link>
              </div>
            ))}
          </div>
        ) : (
          <p className="empty">
            Create a project to organize your references and dataset requests.
          </p>
        )}
      </section>
      <section className="panel">
        <h2>Dataset requests</h2>
        {jobs.length ? (
          <div className="job-list">
            {jobs.map((j) => (
              <Link key={j.id} href={"/jobs/" + j.id}>
                <div>
                  <strong>{j.title}</strong>
                  <span>
                    {j.spec.target_count} images · {j.spec.classes.join(", ")}
                  </span>
                </div>
                <Status value={j.state} />
                <span>→</span>
              </Link>
            ))}
          </div>
        ) : (
          <p className="empty">Your dataset requests will appear here.</p>
        )}
      </section>
    </Shell>
  );
}
export function Composer({ projectId }: { projectId: string }) {
  const router = useRouter();
  const [assets, setAssets] = useState<Asset[]>([]),
    [selected, setSelected] = useState<string[]>([]);
  const [title, setTitle] = useState(""),
    [prompt, setPrompt] = useState(""),
    [className, setClassName] = useState("");
  const [count, setCount] = useState(30),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false);
  useEffect(() => {
    api<{ items: Asset[] }>("/projects/" + projectId + "/assets")
      .then((data) => setAssets(data.items))
      .catch((e) => setError(message(e)));
  }, [projectId]);
  async function upload(files: FileList | null) {
    if (!files) return;
    setBusy(true);
    setError("");
    try {
      for (const file of Array.from(files)) {
        const data = new FormData();
        data.set("file", file);
        data.set("class_name", className.trim());
        const asset = await api<Asset>(
          "/projects/" + projectId + "/assets",
          "POST",
          data,
        );
        setAssets((current) => [...current, asset]);
        setSelected((current) => [...current, asset.id]);
      }
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  }
  async function submit(event: React.FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError("");
    try {
      const classes = [
        ...new Set(
          assets
            .filter((a) => selected.includes(a.id))
            .map((a) => a.class_name),
        ),
      ];
      const job = await api<Job>("/projects/" + projectId + "/jobs", "POST", {
        title,
        prompt,
        target_count: count,
        classes,
        reference_asset_ids: selected,
        label_type: "classification",
        quality_level: "balanced",
      });
      router.push("/jobs/" + job.id);
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <Shell>
      <Link className="back-link" href="/">
        ← Workspace
      </Link>
      <h1>New dataset</h1>
      <p className="muted">Choose labeled references and describe your goal.</p>
      <ErrorNotice error={error} />
      <form className="composer" onSubmit={submit}>
        <section className="panel form-stack">
          <h2>Dataset request</h2>
          <label>
            Dataset name
            <input
              required
              maxLength={150}
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              placeholder="Vehicle classification variations"
            />
          </label>
          <label>
            Describe your dataset
            <textarea
              required
              minLength={5}
              maxLength={4000}
              value={prompt}
              onChange={(e) => setPrompt(e.target.value)}
              placeholder="Describe the intended subjects and use. This MVP preserves the subject and varies brightness, contrast, color, and compression."
            />
          </label>
          <div className="form-row">
            <label>
              Target images
              <input
                type="number"
                min={1}
                max={200}
                required
                value={count}
                onChange={(e) => setCount(Number(e.target.value))}
              />
            </label>
            <label>
              Label type
              <input readOnly value="Classification" />
            </label>
          </div>
        </section>
        <section className="panel form-stack">
          <h2>Reference library</h2>
          <p className="muted">
            Assign the correct class before uploading. Generated variations
            inherit that class.
          </p>
          <label>
            Reference class
            <input
              maxLength={80}
              value={className}
              onChange={(e) => setClassName(e.target.value)}
              placeholder="e.g. damaged"
            />
          </label>
          <label className="upload-zone">
            {busy ? "Uploading…" : "Choose reference photos"}
            <input
              type="file"
              multiple
              accept="image/jpeg,image/png,image/webp"
              disabled={busy || !className.trim()}
              onChange={(e) => {
                void upload(e.target.files);
                e.target.value = "";
              }}
            />
            <small>JPEG, PNG, WebP · 25 MB · 8,000 px maximum side</small>
          </label>
          <div className="asset-grid">
            {assets.map((a) => (
              <label
                key={a.id}
                className={
                  "asset " + (selected.includes(a.id) ? "selected" : "")
                }
              >
                <img
                  src={"/api/v1/assets/" + a.id + "/file"}
                  alt={a.filename}
                />
                <span>
                  <input
                    type="checkbox"
                    checked={selected.includes(a.id)}
                    onChange={(e) =>
                      setSelected((ids) =>
                        e.target.checked
                          ? [...ids, a.id]
                          : ids.filter((id) => id !== a.id),
                      )
                    }
                  />
                  {a.class_name}
                </span>
              </label>
            ))}
          </div>
        </section>
        <div className="actionbar">
          <span>{selected.length} references selected</span>
          <button disabled={busy || !selected.length}>
            {busy ? "Working…" : "Create plan"}
          </button>
        </div>
      </form>
    </Shell>
  );
}
export function Dataset({ jobId }: { jobId: string }) {
  const [job, setJob] = useState<Job | null>(null),
    [images, setImages] = useState<Output[]>([]);
  const [tab, setTab] = useState("plan"),
    [filter, setFilter] = useState("all");
  const [error, setError] = useState(""),
    [busy, setBusy] = useState(false),
    [target, setTarget] = useState(30);
  const [version, setVersion] = useState<number | null>(null),
    [focused, setFocused] = useState<Output | null>(null);
  const preview = tab === "preview";
  const load = useCallback(async () => {
    try {
      const [j, i] = await Promise.all([
        api<Job>("/jobs/" + jobId),
        api<{ items: Output[] }>(
          "/jobs/" + jobId + "/images?preview=" + preview,
        ),
      ]);
      setJob(j);
      setImages(i.items);
    } catch (e) {
      setError(message(e));
    }
  }, [jobId, preview]);
  useEffect(() => {
    void Promise.resolve().then(load);
    const timer = setInterval(load, 2000);
    return () => clearInterval(timer);
  }, [load]);
  async function action(path: string, body?: unknown) {
    setBusy(true);
    setError("");
    try {
      await api("/jobs/" + jobId + path, "POST", body);
      await load();
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  }
  async function decide(image: Output, status: string) {
    setBusy(true);
    setError("");
    try {
      await api("/images/" + image.id + "/decision", "PATCH", { status });
      setFocused(null);
      await load();
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  }
  if (!job)
    return (
      <Shell>
        <ErrorNotice error={error} />
        <p>Loading dataset…</p>
      </Shell>
    );
  const plan =
    job.plans.find((p) => p.version === (version ?? job.version)) ??
    job.plans[0];
  const editable = ["plan_ready", "preview_ready"].includes(job.state);
  const visible = images.filter((i) => filter === "all" || i.status === filter);
  return (
    <Shell>
      <Link href="/" className="back-link">
        ← Workspace
      </Link>
      <div className="page-heading">
        <div>
          <h1>{job.title}</h1>
          <p>
            {job.spec.target_count} images · Classification · CPU variations
          </p>
        </div>
        <Status value={job.state} />
      </div>
      <nav className="tabs" aria-label="Dataset screens">
        {["plan", "preview", "run", "images", "review", "report", "export"].map(
          (t) => (
            <button
              key={t}
              className={tab === t ? "active" : ""}
              onClick={() => {
                setTab(t);
                setFilter(t === "review" ? "review" : "all");
              }}
            >
              {t}
            </button>
          ),
        )}
      </nav>
      <ErrorNotice error={error} />
      {job.error && (
        <div className="error-notice">
          {job.error}
          <button disabled={busy} onClick={() => void action("/retry")}>
            Retry
          </button>
        </div>
      )}
      {tab === "plan" && (
        <section className="panel form-stack">
          <div className="section-heading">
            <h2>Review your plan</h2>
            <select
              aria-label="Plan version"
              value={version ?? job.version}
              onChange={(e) => setVersion(Number(e.target.value))}
            >
              {job.plans.map((p) => (
                <option key={p.version} value={p.version}>
                  Version {p.version}
                  {p.version === job.version ? " · current" : ""}
                </option>
              ))}
            </select>
          </div>
          <p>{plan.spec.prompt}</p>
          <div className="chips">
            {plan.spec.classes.map((c) => (
              <span key={c}>{c}</span>
            ))}
          </div>
          <div className="recipe">
            <h3>Vary reference appearance</h3>
            <p>
              Brightness 70–130% · Contrast 80–120% · Color 75–125% · JPEG
              quality 80–96
            </p>
            <h3>Check and label</h3>
            <p>
              Check format, blank images, exact duplicates, and pixel fidelity.
              Inherit the reference class you provided.
            </p>
            <h3>Review and export</h3>
            <p>
              Inspect uncertain outputs and export accepted images with
              provenance and reference-grouped splits.
            </p>
          </div>
          <p className="muted">
            CPU runs have no provider charge. Plans expire after 72 hours. Your
            description is saved with the explicit variation recipe above.
          </p>
          {editable && (version === null || version === job.version) && (
            <>
              <div className="inline-form">
                <label>
                  New target count
                  <input
                    type="number"
                    min={1}
                    max={200}
                    value={target}
                    onChange={(e) => setTarget(Number(e.target.value))}
                  />
                </label>
                <button
                  className="secondary"
                  disabled={busy || target < 1 || target > 200}
                  onClick={() =>
                    void action("/plan/revise", {
                      ...job.spec,
                      target_count: target,
                    })
                  }
                >
                  Save new version
                </button>
              </div>
              <div className="actionbar">
                <button
                  className="secondary"
                  disabled={busy || job.state !== "plan_ready"}
                  onClick={() => {
                    setTab("preview");
                    void action("/preview");
                  }}
                >
                  Preview samples
                </button>
                <button
                  disabled={busy}
                  onClick={() => {
                    setTab("run");
                    void action("/plans/" + job.version + "/approve");
                  }}
                >
                  Approve and generate
                </button>
              </div>
            </>
          )}
        </section>
      )}
      {tab === "run" && (
        <section className="panel">
          <h2>Generation</h2>
          <Status value={job.state} />
          <div className="progress">
            <div
              style={{
                width:
                  Math.min(100, (job.generated / job.spec.target_count) * 100) +
                  "%",
              }}
            />
          </div>
          <p>
            {job.generated} of {job.spec.target_count} outputs saved
          </p>
          {job.state === "completed" && (
            <button onClick={() => setTab("report")}>View report →</button>
          )}
          {["plan_ready", "preview_ready", "running"].includes(job.state) && (
            <button
              className="secondary"
              disabled={busy}
              onClick={() => void action("/cancel")}
            >
              Cancel run
            </button>
          )}
          <div className="timeline">
            {job.events.map((event, i) => (
              <div key={i}>
                <Status value={event.to_state} />
                <span>{event.reason}</span>
                <small>{new Date(event.created_at).toLocaleString()}</small>
              </div>
            ))}
          </div>
        </section>
      )}
      {["preview", "images", "review"].includes(tab) && (
        <section>
          <div className="section-heading">
            <h2>
              {tab === "preview"
                ? "Preview samples"
                : tab === "review"
                  ? "Review queue"
                  : "Image explorer"}
            </h2>
            <select
              aria-label="Status filter"
              value={filter}
              onChange={(e) => setFilter(e.target.value)}
            >
              {["all", "accepted", "review", "rejected"].map((s) => (
                <option key={s}>{s}</option>
              ))}
            </select>
          </div>
          {tab === "preview" && job.state === "preview_ready" && (
            <div className="actionbar">
              <span>Inspect samples before the full run.</span>
              <button
                disabled={busy}
                onClick={() => {
                  setTab("run");
                  void action("/plans/" + job.version + "/approve");
                }}
              >
                Approve full run
              </button>
            </div>
          )}
          {!visible.length ? (
            <div className="panel empty">
              {job.state === "preview_running"
                ? "Making preview samples…"
                : "No images match this view. Generate samples or change the filter."}
            </div>
          ) : (
            <div className="image-grid">
              {visible.map((image) => (
                <button
                  className="image-card"
                  key={image.id}
                  onClick={() => setFocused(image)}
                >
                  <img
                    src={"/api/v1/images/" + image.id + "/file"}
                    alt={image.class_name + " generated variation"}
                    loading="lazy"
                  />
                  <div>
                    <strong>{image.class_name}</strong>
                    <Status value={image.status} />
                  </div>
                  <small>
                    Fidelity {Math.round(image.score * 100)}% · Synthetic
                  </small>
                </button>
              ))}
            </div>
          )}
        </section>
      )}
      {tab === "report" && (
        <section className="panel">
          <h2>Quality report</h2>
          {!job.report ? (
            <p className="empty">
              The report is built after generation completes.
            </p>
          ) : (
            <>
              <div className="stats">
                {(["generated", "accepted", "review", "rejected"] as const).map(
                  (key) => (
                    <div key={key}>
                      <span>{key}</span>
                      <strong>{job.report![key]}</strong>
                    </div>
                  ),
                )}
              </div>
              <h3>Accepted class balance</h3>
              {Object.entries(job.report.classes).map(([name, count]) => (
                <div className="balance-row" key={name}>
                  <span>{name}</span>
                  <progress
                    value={count}
                    max={Math.max(1, job.report!.accepted)}
                  />
                  <strong>{count}</strong>
                </div>
              ))}
              <h3>Coverage</h3>
              <p>
                {job.report.accepted} of {job.report.target} target images
                accepted.
              </p>
              <p>
                {job.report.gaps.length
                  ? "Missing classes: " + job.report.gaps.join(", ")
                  : "Every requested class has accepted images."}
              </p>
              <p className="muted">{job.report.notice}</p>
              <button onClick={() => setTab("export")}>Export dataset →</button>
            </>
          )}
        </section>
      )}
      {tab === "export" && (
        <section className="panel form-stack">
          <h2>Export dataset</h2>
          <p>
            Image-folder ZIP with accepted images, class mapping, hashes,
            provenance, and quality report.
          </p>
          <p>
            Train / validation / test use an 80 / 10 / 10 reference-grouped
            split. All variations of one reference stay together. Small
            reference sets may leave splits empty.
          </p>
          {job.state === "completed" && (job.report?.accepted ?? 0) > 0 ? (
            <a className="button" href={"/api/v1/jobs/" + job.id + "/export"}>
              Download dataset ZIP
            </a>
          ) : (
            <p className="empty">
              Complete generation and accept images to enable export.
            </p>
          )}
        </section>
      )}
      {focused && (
        <div className="dialog-backdrop">
          <Modal onClose={() => setFocused(null)} label="Image evidence"
            className="image-dialog"
          >
            <div className="section-heading">
              <h2>{focused.class_name}</h2>
              <button
                className="secondary"
                autoFocus
                onClick={() => setFocused(null)}
              >
                Close
              </button>
            </div>
            <img
              src={"/api/v1/images/" + focused.id + "/file"}
              alt={focused.class_name + " variation"}
            />
            <h3>Check results</h3>
            <dl>
              {Object.entries(focused.checks).map(([key, value]) => (
                <div key={key}>
                  <dt>{key.replaceAll("_", " ")}</dt>
                  <dd>{String(value)}</dd>
                </div>
              ))}
            </dl>
            <details>
              <summary>Provenance</summary>
              <pre>{JSON.stringify(focused.provenance, null, 2)}</pre>
            </details>
            {job.state === "completed" && (
              <div className="actionbar">
                {["accepted", "rejected", "review"].map((status) => (
                  <button
                    key={status}
                    disabled={busy}
                    className={status === "accepted" ? "" : "secondary"}
                    onClick={() => void decide(focused, status)}
                  >
                    {status === "accepted"
                      ? "Accept"
                      : status === "rejected"
                        ? "Reject"
                        : "Flag for review"}
                  </button>
                ))}
              </div>
            )}
          </Modal>
        </div>
      )}
    </Shell>
  );
}
