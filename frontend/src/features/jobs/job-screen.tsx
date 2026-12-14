"use client";
import { Modal } from "@/components/modal";
/* eslint-disable @next/next/no-img-element */
import Link from "next/link";
import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { useInfiniteQuery, useQuery, useQueryClient } from "@tanstack/react-query";
import { useQueryState } from "nuqs";
import { api } from "@/lib/api";
import { AnnotationReview } from "@/features/review/annotation-review";
import { StageSource } from "@/features/jobs/stage-source";
import type {
  Workspace,
  Job,
  Plan,
  Output,
  Report,
  Export,
  Range,
} from "@/lib/types";

const CHECK_NAMES: Record<string,string> = {
  S01:"Visual requirements", V01:"Image integrity", V02:"Duplicates", V03:"Diversity",
  V04:"Outside-mask preservation", V05:"Edit magnitude", V06:"Class alignment",
  V07:"Annotation evidence", V08:"Box distribution", V09:"Reference similarity",
  V10:"Reference crops", V11:"Variation evidence", V12:"Required labels",
  V13:"Source lineage", V14:"Content safety",
};
const REVIEW_STATES = ["completed","awaiting_checkpoint","preview_ready","paused_budget","failed"];
function Status({ state }: { state: string }) {
  return (
    <span className={"status " + state}>{state.replaceAll("_", " ")}</span>
  );
}
const range = (value: Range) =>
  value.low.toLocaleString(undefined, { maximumFractionDigits: 2 }) +
  " – " +
  value.high.toLocaleString(undefined, { maximumFractionDigits: 2 });
export function JobScreen({
  ws,
  jobId,
  tab,
}: {
  ws: Workspace;
  jobId: string;
  tab: string;
}) {
  const client = useQueryClient(),
    router = useRouter();
  const [error, setError] = useState(""),
    [busy, setBusy] = useState(false),
    [revision, setRevision] = useState("");
  const [cap, setCap] = useState(""),
    [acknowledgedPlan, setAcknowledgedPlan] = useState<string|null>(null),
    [reviewedPlan, setReviewedPlan] = useState<string|null>(null),
    [answers, setAnswers] = useState<Record<string, string>>({});
  const [regionApproval,setRegionApproval] = useState<{planId:string;indices:number[]}|null>(null);
  const [userReview,setUserReview] = useState<{imageId:string;confirmed:boolean;note:string}|null>(null);
  const [replacementFeedback,setReplacementFeedback] = useState("");
  const [version, setVersion] = useState(""),
    [offline, setOffline] = useState(false);
  const [filter, setFilter] = useQueryState("status", { defaultValue: "all" }),
    [focused, setFocused] = useQueryState("image");
  const [imageOrigin, setImageOrigin] = useQueryState("origin", { defaultValue: "generated" });
  const showReferences = tab === "images" && imageOrigin === "reference";
  const [exportId, setExportId] = useState<string | null>(null),
    [format, setFormat] = useState<string | null>(null);
  const [splitInputs, setSplitInputs] = useState<{ planId: string; values: Record<"train" | "val" | "test", string> } | null>(null);
  const [splitSeed, setSplitSeed] = useState("42");
  const { data: job, error: loadError } = useQuery({
    queryKey: ["job", jobId],
    queryFn: () => api<Job>("/jobs/" + jobId),
    refetchInterval: 5000,
  });
  const { data: history } = useQuery({
    queryKey: ["plans", jobId, job?.current_plan_id],
    queryFn: () => api<{ items: Plan[] }>("/jobs/" + jobId + "/plans"),
  });
  const plan =
    (version
      ? history?.items.find((p) => String(p.version) === version)
      : job?.current_plan) ?? job?.current_plan;
  const ack = !!plan && acknowledgedPlan===plan.id;
  const policyReviewed = !!plan && reviewedPlan===plan.id;
  const confirmedRegions = regionApproval?.planId===plan?.id ? regionApproval?.indices || [] : [];
  const { data: outputPages, error: outputError, fetchNextPage, hasNextPage, isFetchingNextPage } = useInfiniteQuery({
    queryKey: ["images", jobId, filter, tab, showReferences ? "reference" : "generated"],
    enabled: ["images", "preview", "review", "run"].includes(tab),
    initialPageParam: null as string | null,
    queryFn: ({ pageParam }) =>
      api<{ items: Output[]; next_cursor?: string | null }>(
        "/jobs/" +
          jobId +
          "/images?preview=" +
          (tab === "preview") +
          (filter !== "all"
            ? "&status=" + filter
            : tab === "review"
              ? "&status=review"
              : "") + "&origin=" + (showReferences ? "reference" : "generated") + (pageParam ? "&cursor=" + encodeURIComponent(pageParam) : ""),
      ),
    getNextPageParam: page => page.next_cursor ?? undefined,
    refetchInterval: 5000,
  });
  const outputs = outputPages ? { items: Array.from(new Map(outputPages.pages.flatMap(page => page.items).map(image => [image.id, image])).values()) } : undefined;
  const { data: image } = useQuery({
    queryKey: ["image", focused],
    enabled: !!focused,
    queryFn: () => api<Output>("/images/" + focused),
  });
  const { data: report } = useQuery({
    queryKey: ["report", jobId, job?.state],
    enabled: tab === "report" && job?.state === "completed",
    queryFn: () => api<Report>("/jobs/" + jobId + "/report"),
  });
  const { data: gaps } = useQuery({
    queryKey: ["gaps", jobId],
    enabled: tab === "report" && job?.state === "completed",
    queryFn: () =>
      api<{
        items: { id: string; rationale: string; suggested_count: number }[];
      }>("/jobs/" + jobId + "/gaps"),
  });
  const { data: exportData } = useQuery({
    queryKey: ["export", exportId],
    enabled: !!exportId,
    queryFn: () => api<Export>("/exports/" + exportId),
    refetchInterval: 2000,
  });
  const base = "/w/" + ws.slug + "/jobs/" + jobId,
    canEdit = ws.role !== "viewer";
  const state = job?.state;
  useEffect(() => {
    if (!state || ["completed", "cancelled", "expired"].includes(state)) return;
    const source = new EventSource("/api/v1/jobs/" + jobId + "/events");
    source.onopen = () => setOffline(false);
    source.onerror = () => setOffline(true);
    source.addEventListener("job.state_changed", () => {
      void client.invalidateQueries({ queryKey: ["job", jobId] });
      void client.invalidateQueries({ queryKey: ["plans", jobId] });
    });
    return () => source.close();
  }, [jobId, state, client]);
  async function action(path: string, body: unknown = {}, method = "POST") {
    setBusy(true);
    setError("");
    try {
      const result = await api<Record<string, unknown>>(
        "/jobs/" + jobId + path,
        method,
        body,
      );
      await client.invalidateQueries({ queryKey: ["job", jobId] });
      await client.invalidateQueries({ queryKey: ["plans", jobId] });
      await client.invalidateQueries({ queryKey: ["credits", ws.id] });
      return result;
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  async function approve(preview = false) {
    const storedAck = !!plan && localStorage.getItem(`fablis:ack:${plan.id}`) === "yes";
    let acknowledged = ack || storedAck;
    if (plan?.feasibility.rating === "poor" && !acknowledged) {
      acknowledged = window.confirm("Review this plan's limitations before approval:\n\n" +
        [...(plan.feasibility.blockers || []), ...(plan.feasibility.limitations || [])].join("\n") +
        "\n\nI acknowledge these risks and unsupported guarantees for this plan.");
      if (!acknowledged) return;
      setAcknowledgedPlan(plan.id);
    }
    if (plan && acknowledged) localStorage.setItem(`fablis:ack:${plan.id}`, "yes");
    const result = await action(
      preview ? "/preview" : "/plans/" + plan?.version + "/approve",
      {
        ...(cap ? { budget_cap_credits: Number(cap) } : {}),
        acknowledge_poor_feasibility: acknowledged,
        policy_reviewed: policyReviewed,
        confirmed_regions: confirmedRegions,
      },
    );
    if (result) router.push(base + (preview ? "/preview" : "/run"));
  }
  async function decide(decision: string) {
    if (!focused) return;
    setBusy(true);
    try {
      await api("/images/" + focused + "/decision", "PATCH", { decision,
        ...(decision === "rejected" && userReview?.imageId === focused && userReview.note.trim() ? {review_note:userReview.note} : {}),
        ...(decision === "accepted" && userReview?.imageId === focused && userReview.confirmed ? {
          reviewed_requirements: (image?.params?.visual_requirements as {id:string}[] || []).map(r => r.id),
          content_safe: true, review_note: userReview.note,
        } : {}),
      });
      await client.invalidateQueries({ queryKey: ["images", jobId] });
      await client.invalidateQueries({ queryKey: ["report", jobId] });
      await setFocused(null);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  if (!job)
    return (
      <div className="panel">
        {loadError ? (loadError as Error).message : "Loading dataset…"}
      </div>
    );
  const editable =
    canEdit &&
    ["plan_ready", "preview_ready"].includes(job.state) &&
    (!version || Number(version) === job.current_plan?.version);
  const selectedFormat = format || (plan?.task_spec.label_type === "classification" ? "imagefolder" : "yolo");
  const canonicalSplit = plan?.task_spec.split || { train: .8, val: .1, test: .1 };
  const splitValues = splitInputs && splitInputs.planId === plan?.id ? splitInputs.values : {
    train: String(canonicalSplit.train * 100), val: String(canonicalSplit.val * 100), test: String(canonicalSplit.test * 100),
  };
  const validSplit = Object.values(splitValues).every(value => value.trim() !== "" && Number.isFinite(Number(value)) && Number(value) >= 0 && Number(value) <= 100) && Math.abs(Object.values(splitValues).reduce((sum, value) => sum + Number(value), 0) - 100) < .000001;
  const validSeed = splitSeed.trim() !== "" && Number.isInteger(Number(splitSeed)) && Number(splitSeed) >= 0 && Number(splitSeed) <= 2 ** 32 - 1;
  const compatibleExport = selectedFormat !== "imagefolder" || plan?.task_spec.label_type === "classification";
  return (
    <>
      <div className="page-heading">
        <div>
          <h1>{job.title}</h1>
          <p>
            {job.target_count?.toLocaleString() ?? "Interpreting request"} ·{" "}
            {plan?.task_spec.label_type ?? "Planning label strategy"}
          </p>
        </div>
        <Status state={job.state} />
      </div>
      <nav className="tabs" aria-label="Dataset screens">
        {["plan", "preview", "run", "images", "review", "report", "export"].map(
          (t) => (
            <Link
              key={t}
              className={tab === t ? "active" : ""}
              href={base + "/" + t}
            >
              {t}
            </Link>
          ),
        )}
      </nav>
      {offline && (
        <p className="notice" role="status">
          Live updates paused. Checking server status every five seconds.
        </p>
      )}
      {(error || job.error) && (
        <div className="error-notice" role="alert">
          {error || job.error?.message}
        </div>
      )}
      {job.state === "failed" && (
        <div className="actionbar">
          <button
            disabled={busy}
            onClick={() =>
              void action("/clone").then((result) => {
                if (result?.id)
                  router.push("/w/" + ws.slug + "/jobs/" + result.id + "/plan");
              })
            }
          >
            Clone and re-plan
          </button>
          {job.current_plan && (
            <button className="secondary" onClick={() => void action("/retry")}>
              Retry run
            </button>
          )}
        </div>
      )}
      {tab === "plan" &&
        (!plan ? (
          <section className={job.state === "failed" ? "panel" : "panel skeleton"}>
            <h2>{job.state === "failed" ? "Planning failed" : "Planning your dataset…"}</h2>
            {job.state === "planning" && <p>Stage: {(job as Job & {planning_progress?:string}).planning_progress?.replaceAll("_", " ") || "queued or starting"}. Planning has a bounded nine-minute deadline.</p>}
            <p>{job.state === "failed"
              ? "No plan was created. Clone and re-plan after resolving the error above."
              : "Interpreting your request and checking dataset requirements."}</p>
          </section>
        ) : (
          <>
            <div className="plan-columns">
              <section className="panel form-stack">
                <div className="section-heading">
                  <h2>What we understood</h2>
                  <select
                    aria-label="Plan version"
                    value={version || String(plan.version)}
                    onChange={(e) => setVersion(e.target.value)}
                  >
                    {history?.items.map((p) => (
                      <option value={p.version} key={p.version}>
                        Version {p.version}
                      </option>
                    ))}
                  </select>
                </div>
                <p>{plan.understanding.summary}</p>
                <div className="chips">
                  {plan.task_spec.classes.map((c) => (
                    <span key={c.name}>{c.name}</span>
                  ))}
                </div>
                <p>
                  {plan.task_spec.target_count.toLocaleString()} requested ·
                  Quality {plan.task_spec.quality_level}
                </p>
                {!!plan.understanding.visual_requirements?.length && (
                  <>
                    <h2>Visual success criteria</h2>
                    {plan.understanding.visual_requirements?.map(
                      (requirement) => (
                        <p key={requirement.id}>
                          <strong>
                            {requirement.hard ? "Required" : "Preferred"}
                          </strong>
                          : {requirement.description}
                          {requirement.scope === "localized"
                            ? " · Region-specific evidence required"
                            : ""}
                        </p>
                      ),
                    )}
                    <p>
                      Reference use:{" "}
                      {plan.understanding.strategy?.reference_mode.replaceAll(
                        "_",
                        " ",
                      )}
                      .
                    </p>
                    <details>
                      <summary>What the reference images show</summary>
                      {plan.understanding.reference_analysis?.map(
                        (reference) => (
                          <div key={reference.asset_id}>
                            <p>{reference.description}</p>
                            <p>{reference.visible_attributes.join(", ")}</p>
                            {!!reference.uncertainty?.length && (
                              <p>
                                Uncertain: {reference.uncertainty?.join("; ")}
                              </p>
                            )}
                          </div>
                        ),
                      )}
                    </details>
                  </>
                )}
                <h2>Stages</h2>
                {plan.stages.map((stage) => (
                  <article className="stage-card" key={stage.index}>
                    <h3>
                      {stage.index + 1}. {stage.name}
                    </h3>
                    <p>
                      {stage.type} · {stage.adapter_id} · {stage.target_outputs}{" "}
                      outputs
                    </p>
                    <p className="muted">
                      {stage.checkpoint_after ? "Approval checkpoint. " : ""}
                      Minimum acceptance{" "}
                      {Math.round((stage.gates?.min_accept_rate ?? 0.35) * 100)}
                      %.
                    </p>
                    <details>
                      <summary>Stage parameters</summary>
                      <pre>{JSON.stringify(stage.params, null, 2)}</pre>
                    </details>
                    <StageSource key={plan.id+":"+stage.index} jobId={jobId} projectId={job.project_id}
                      stage={stage} editable={editable && !busy}
                      onApply={async patch => { await action("/plan/revise",{patch}); }} />
                    {stage.adapter_id === "diffusers_inpaint" &&
                      !!stage.params?.region &&
                      !stage.params?.mask_asset_id && (
                        <label className="checkbox-label">
                          <input
                            type="checkbox"
                            checked={confirmedRegions.includes(stage.index)}
                            onChange={(e) => {
                              const checked=e.target.checked;
                              setRegionApproval(previous => {
                                const indices=previous?.planId===plan.id ? previous.indices : [];
                                return {planId:plan.id,indices:checked ? [...indices,stage.index] : indices.filter(i => i!==stage.index)};
                              });
                            }}
                          />
                          I reviewed and confirm this stage’s normalized edit
                          region: {JSON.stringify(stage.params.region)}
                        </label>
                      )}
                  </article>
                ))}
                {plan.assumptions.length > 0 && (
                  <details>
                    <summary>Assumptions</summary>
                    {plan.assumptions.map((a, i) => (
                      <p key={i}>{a.text}</p>
                    ))}
                  </details>
                )}
                {!!plan.diff_from_prev && (
                  <details>
                    <summary>Changes from previous version</summary>
                    <pre>{JSON.stringify(plan.diff_from_prev, null, 2)}</pre>
                  </details>
                )}
              </section>
              <aside>
                <section className="panel form-stack">
                  <h2>Capability assessment</h2>
                  <Status
                    state={
                      plan.understanding.intelligence_version === "2"
                        ? plan.feasibility.rating
                        : "unvalidated"
                    }
                  />
                  {plan.understanding.intelligence_version === "2" ? (
                    <>
                      <strong>
                        {Math.round(plan.feasibility.score * 100)} / 100
                        capability fit
                      </strong>
                      <p className="muted">
                        Uncalibrated assessment, not a predicted success
                        percentage.
                      </p>
                    </>
                  ) : (
                    <p>
                      Legacy plan: revise it to analyze visual requirements and
                      model capabilities.
                    </p>
                  )}
                  {plan.feasibility.reasons.map((r, i) => (
                    <p key={i}>
                      {r.impact === "positive" ? "＋" : "−"} {r.note}
                    </p>
                  ))}
                  <h2>Cost and time</h2>
                  <dl>
                    <div>
                      <dt>Credits</dt>
                      <dd>{range(plan.estimates.credits)}</dd>
                    </div>
                    {plan.estimates.preview_credits && <div><dt>Preview credits (included)</dt><dd>{range(plan.estimates.preview_credits)}</dd></div>}
                    {plan.estimates.full_run_credits && <div><dt>Full run credits (included)</dt><dd>{range(plan.estimates.full_run_credits)}</dd></div>}
                    <div>
                      <dt>Minutes</dt>
                      <dd>{range(plan.estimates.duration_minutes)}</dd>
                    </div>
                    <div>
                      <dt>Accepted images</dt>
                      <dd>{range(plan.estimates.accepted_images)}</dd>
                    </div>
                  </dl>
                  <p className="muted">
                    {plan.estimates.confidence} confidence · Based on{" "}
                    {plan.estimates.basis}. Expires{" "}
                    {new Date(plan.expires_at).toLocaleString("en-US", { timeZone: "UTC" })} UTC.
                  </p>
                  {plan.estimates.notes?.map((note) => (
                    <p className="muted" key={note}>
                      {note}
                    </p>
                  ))}
                  {plan.understanding.refinement?.enabled && (
                    <p>
                      Includes at most{" "}
                      {plan.understanding.refinement.max_rounds} feedback rounds
                      and {plan.understanding.refinement.max_extra_candidates}{" "}
                      extra candidates per stage, within your approved budget.
                    </p>
                  )}
                </section>
                <section className="panel form-stack">
                  <h2>Risks</h2>
                  {plan.risks.map((r) => (
                    <div key={r.id}>
                      <strong>{r.text}</strong>
                      <p className="muted">{r.mitigation}</p>
                    </div>
                  ))}
                </section>
              </aside>
            </div>
            {plan.questions.length > 0 && (
              <section className="panel form-stack">
                <h2>Questions</h2>
                {plan.questions.map((q) => (
                  <label key={q.id}>
                    {q.text}
                    {q.blocking ? " · Required" : ""}
                    <select
                      value={answers[q.id] ?? q.default}
                      onChange={(e) =>
                        setAnswers((value) => ({
                          ...value,
                          [q.id]: e.target.value,
                        }))
                      }
                    >
                      {q.options.map((o) => (
                        <option key={o}>{o}</option>
                      ))}
                    </select>
                  </label>
                ))}
                {job.state === "needs_input" && (
                  <button
                    disabled={busy || !canEdit}
                    onClick={() =>
                      void action(
                        "/answers",
                        Object.fromEntries(
                          plan.questions.map((q) => [
                            q.id,
                            answers[q.id] ?? q.default,
                          ]),
                        ),
                      )
                    }
                  >
                    Continue planning
                  </button>
                )}
              </section>
            )}
            {editable && (
              <section className="panel form-stack">
                <h2>Review and approve spend</h2>
                {plan.understanding.orchestration?.route === "deterministic" && (
                  <label className="checkbox-label">
                    <input type="checkbox" checked={policyReviewed}
                      onChange={(e) => setReviewedPlan(e.target.checked ? plan.id : null)} />
                    I reviewed this locally constructed request for permitted content.
                    Generated images still require safety checks and review.
                  </label>
                )}
                <label>
                  Budget cap in credits
                  <input
                    type="number"
                    min={1}
                    value={cap}
                    placeholder={String(
                      Math.ceil(plan.estimates.credits.high * 1.25),
                    )}
                    onChange={(e) => setCap(e.target.value)}
                  />
                </label>
                {plan.feasibility.rating === "poor" && (
                  <label className="checkbox-label">
                    <input
                      type="checkbox"
                      checked={ack}
                      onChange={(e) => setAcknowledgedPlan(e.target.checked ? plan.id : null)}
                    />
                    I understand the disclosed limitations, approximate reference transfer and unsupported guarantees. I will review output quality.
                  </label>
                )}
                <div className="actionbar">
                  <button
                    disabled={
                      busy ||
                      (plan.understanding.intelligence_version === "2" && job.state !== "preview_ready")
                    }
                    onClick={() => void approve()}
                  >
                    Approve full run
                  </button>
                  <button
                    className="secondary"
                    disabled={busy || job.state !== "plan_ready"}
                    onClick={() => void approve(true)}
                  >
                    Preview samples
                  </button>
                </div>
                {job.state !== "preview_ready" && <p className="muted">Full generation requires a completed, reviewed preview. Budget acknowledgement alone does not satisfy that prerequisite.</p>}
                <label>
                  Revise plan
                  <textarea
                    value={revision}
                    onChange={(e) => setRevision(e.target.value)}
                    placeholder="Make dents more subtle and add overcast lighting."
                  />
                </label>
                <button
                  className="secondary"
                  disabled={busy || !revision.trim()}
                  onClick={() =>
                    void action("/plan/revise", { instruction: revision })
                  }
                >
                  Update plan
                </button>
              </section>
            )}
          </>
        ))}
      {tab === "run" && (
        <section className="panel form-stack">
          <h2>Run monitor</h2>
          <Status state={job.state} />
          <div className="stats">
            {Object.entries(job.counters).map(([key, value]) => (
              <div key={key}>
                <span>{key}</span>
                <strong>{value}</strong>
              </div>
            ))}
          </div>
          <p>
            Spend {job.credits_spent} / {job.budget_cap_credits ?? "—"} credits
          </p>
          {job.state === "awaiting_checkpoint" && (
            <div className="notice">
              <h3>Paused for your approval</h3>
              <p>Inspect outputs and their evidence before continuing.</p>
              <div className="actionbar">
                <Link className="button secondary" href={base + "/review"}>
                  Review outputs
                </Link>
                <button
                  disabled={busy || !canEdit}
                  onClick={() =>
                    void action(
                      "/checkpoints/" + (job.stage_cursor - 1) + "/approve",
                    )
                  }
                >
                  Continue
                </button>
                <button
                  disabled={busy || !canEdit}
                  onClick={() =>
                    void action("/stop").then(() =>
                      router.push(base + "/report"),
                    )
                  }
                >
                  Stop and keep results
                </button>
              </div>
            </div>
          )}
          {job.state === "paused_budget" && (
            <div className="notice">
              <h3>Paused at budget cap</h3>
              <label>
                New cap
                <input
                  type="number"
                  value={cap}
                  onChange={(e) => setCap(e.target.value)}
                />
              </label>
              <button
                disabled={busy}
                onClick={() =>
                  void action(
                    "/budget",
                    { budget_cap_credits: Number(cap) },
                    "PATCH",
                  )
                }
              >
                Raise cap
              </button>
              <button
                className="secondary"
                onClick={() => void action("/stop")}
              >
                Stop and keep results
              </button>
            </div>
          )}
          {[
            "running",
            "plan_ready",
            "preview_ready",
            "awaiting_checkpoint",
            "paused_budget",
          ].includes(job.state) && (
            <button
              className="secondary"
              disabled={busy || !canEdit}
              onClick={() => void action("/cancel")}
            >
              Cancel run
            </button>
          )}
          {job.state === "completed" && (
            <Link className="button" href={base + "/report"}>
              View report
            </Link>
          )}
        </section>
      )}
      {["images", "review", "preview"].includes(tab) && (
        <section>
          <div className="section-heading">
            <h2>
              {tab === "review"
                ? "Review queue"
                : tab === "preview"
                  ? "Preview samples"
                  : "Image explorer"}
            </h2>
            {tab === "images" && <label>Image source<select aria-label="Image source" value={showReferences ? "reference" : "generated"} onChange={e => { void setImageOrigin(e.target.value); void setFilter("all"); }}><option value="generated">Generated candidates</option><option value="reference">Reference images</option></select></label>}
            <select
              aria-label="Status filter"
              value={filter}
              onChange={(e) => void setFilter(e.target.value)}
            >
              {["all", "accepted", "review", "rejected"].map((value) => (
                <option key={value}>{value}</option>
              ))}
            </select>
          </div>
          {showReferences && <p className="muted">References become available here after preview preparation. Open one to annotate real object regions for reference crop and geometry checks. These source images are excluded from generated dataset exports.</p>}
          {tab === "preview" && job.state === "preview_ready" && (
            <div className="actionbar">
              <p>Inspect the samples before the full run.</p>
              <button
                className="secondary"
                disabled={busy}
                onClick={async () => {
                  const result = await action("/preview/refine");
                  if (result) router.push(base + "/plan");
                }}
              >
                Refine plan from preview evidence
              </button>
              <button disabled={busy} onClick={() => void approve()}>
                Approve full run
              </button>
            </div>
          )}
          {outputError && <p role="alert">{outputError.message}</p>}
          {!outputs?.items.length ? (
            <div className="panel empty">
              {showReferences ? "No reference images have been prepared for this job yet." : job.state === "preview_running"
                ? "Making preview samples…"
                : "No images match these filters."}
            </div>
          ) : (
            <div className="image-grid">
              {outputs.items.map((output) => (
                <button
                  key={output.id}
                  className="image-card"
                  onClick={() => void setFocused(output.id)}
                >
                  <img
                    loading="lazy"
                    src={output.thumb_url ?? output.url}
                    alt={(showReferences ? "Reference image " : "Generated image ") + output.id}
                  />
                  <div>
                    <Status state={output.status} />
                    <small>
                      {output.status === "accepted" ? "Accepted · reviewed" : output.status === "rejected" ? "Rejected" : output.quality_score === null
                        ? "Awaiting verification"
                        : Math.round(output.quality_score * 100) + " / 100"}
                    </small>
                  </div>
                  <small>{showReferences ? "Reference" : "Synthetic"}</small>
                </button>
              ))}
            </div>
          )}
          {!!outputs?.items.length && <p className="muted" role="status">{outputs.items.length} images loaded.</p>}
          {hasNextPage && <button className="secondary" disabled={isFetchingNextPage} onClick={() => void fetchNextPage()}>{isFetchingNextPage ? "Loading images…" : "Load more images"}</button>}
        </section>
      )}
      {tab === "report" && (
        <section className="panel form-stack">
          <h2>Quality report</h2>
          {!report ? (
            <p>The report is built during finalization.</p>
          ) : (
            <>
              <div className="stats">
                {Object.entries(report.summary).map(([key, value]) => (
                  <div key={key}>
                    <span>{key.replaceAll("_", " ")}</span>
                    <strong>{String(value)}</strong>
                  </div>
                ))}
              </div>
              <h3>Class balance</h3>
              {Object.entries(report.class_balance).map(([name, count]) => (
                <div className="balance-row" key={name}>
                  <span>{name}</span>
                  <progress
                    value={count}
                    max={Math.max(1, report.summary.accepted)}
                  />
                  <strong>{count}</strong>
                </div>
              ))}
              <h3>Verified coverage</h3>
              {report.coverage?.length ? <table>
                <thead><tr><th>Class</th><th>Accepted</th><th>Target</th><th>Shortfall</th><th>Verified variations and views</th></tr></thead>
                <tbody>{report.coverage?.map((row, index) => <tr key={index}>
                  <td>{String(row.class ?? "Unknown")}</td><td>{String(row.accepted_images ?? "Unavailable")}</td>
                  <td>{String(row.target_images ?? "Unspecified")}</td><td>{String(row.shortfall ?? "Unavailable")}</td>
                  <td><details><summary>Coverage evidence</summary><pre>{JSON.stringify({ variation: row.variation_coverage, views: row.view_coverage, basis: row.coverage_basis, identity_validated: row.identity_validated }, null, 2)}</pre></details></td>
                </tr>)}</tbody>
              </table> : <p>No verified coverage evidence is available.</p>}
              {[{ label: "Domain gap", evidence: report.domain_gap || {} }, { label: "Diversity", evidence: report.diversity || {} }].map(({ label, evidence }) => <div key={label}>
                <h3>{label}</h3>
                {Object.keys(evidence).length ? <><p className="muted">{String(evidence.status ?? "Supporting evidence")}{evidence.calibrated === false ? " · Uncalibrated" : ""}</p><details><summary>{label} measurements</summary><pre>{JSON.stringify(evidence, null, 2)}</pre></details></> : <p>No measurements are available.</p>}
              </div>)}
              {(["funnel", "audit_estimates"] as const).map(key => {
                const evidence = (report as Report & { funnel?: Record<string, unknown>; audit_estimates?: Record<string, unknown> | null })[key];
                return <details key={key}><summary>{key === "funnel" ? "Stage funnel" : "Human audit estimates"}</summary>{evidence && Object.keys(evidence).length ? <pre>{JSON.stringify(evidence, null, 2)}</pre> : <p>{key === "funnel" ? "No stage funnel evidence is available." : "No independent human audit estimates are available."}</p>}</details>;
              })}
              <h3>Verification results</h3>
              <table>
                <thead>
                  <tr>
                    <th>Check</th>
                    <th>Outcome</th>
                    <th>Images</th>
                  </tr>
                </thead>
                <tbody>
                  {report.verifier_stats.map((check, index) => (
                    <tr key={index}>
                      <td>{check.check_id}</td>
                      <td>{check.outcome}</td>
                      <td>{check.count}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              <h3>Coverage gaps</h3>
              {canEdit && <label>Desired visible correction for a separately approved continuation (optional)<textarea maxLength={200} value={replacementFeedback} onChange={e=>setReplacementFeedback(e.target.value)} /></label>}
              {gaps?.items.map((gap) => (
                <p key={gap.id}>
                  {canEdit && <button className="secondary" disabled={busy} onClick={async () => {
                    setBusy(true); setError("");
                    try {
                      const followup = await api<Job>(`/jobs/${jobId}/gaps/${gap.id}/spawn`,"POST",{max_candidates:10,...(replacementFeedback.trim() ? {feedback:replacementFeedback.trim()} : {})});
                      router.push(`/w/${ws.slug}/jobs/${followup.id}/plan`);
                    } catch(e) { setError((e as Error).message); } finally { setBusy(false); }
                  }}>Plan this shortfall</button>}
                  {gap.rationale} · Suggested count {gap.suggested_count}
                </p>
              ))}
              <p className="muted">
                {report.thresholds.notice} Scores indicate dataset quality and
                do not predict downstream accuracy.
              </p>
              <Link className="button" href={base + "/export"}>
                Create export
              </Link>
            </>
          )}
        </section>
      )}
      {tab === "export" && (
        <section className="panel form-stack">
          <h2>Export dataset</h2>
          <label>
            Format
            <select value={selectedFormat} onChange={(e) => setFormat(e.target.value)}>
              <option value="imagefolder" disabled={plan?.task_spec.label_type !== "classification"}>
                Image folders · Classification
              </option>
              <option value="yolo">YOLO · Boxes or masks</option>
              <option value="coco">COCO · Boxes or masks</option>
            </select>
          </label>
          <div className="annotation-row">{(["train", "val", "test"] as const).map(key => <label key={key}>{key === "train" ? "Training" : key === "val" ? "Validation" : "Test"} percentage<input type="number" min="0" max="100" step="0.1" value={splitValues[key]} onChange={e => setSplitInputs({ planId: plan?.id || "", values: { ...splitValues, [key]: e.target.value } })} /></label>)}</div>
          {!validSplit && <p role="alert">Split percentages must be between 0 and 100 and total 100.</p>}
          <label>Split seed<input type="number" min="0" max={2 ** 32 - 1} step="1" value={splitSeed} onChange={e => setSplitSeed(e.target.value)} /></label>
          {!validSeed && <p role="alert">Use an integer seed between 0 and 4294967295.</p>}
          <p>All views and variations of one item stay in the same split. Reuse the seed for reproducible grouping.</p>
          {!compatibleExport && <p role="alert">Image folders require a single classification label per image.</p>}
          <p>Exports include only accepted final-run images with current labels and required review evidence.</p>
          <button
            disabled={busy || job.state !== "completed" || !canEdit || !validSplit || !validSeed || !compatibleExport}
            onClick={() =>
              void action("/exports", {
                format: selectedFormat,
                splits: { train: Number(splitValues.train) / 100, val: Number(splitValues.val) / 100, test: Number(splitValues.test) / 100 },
                seed: Number(splitSeed),
                include_review: false,
              }).then((result) => {
                if (result?.id) setExportId(String(result.id));
              })
            }
          >
            Create export
          </button>
          {exportData && (
            <div>
              <Status state={exportData.status} />
              {exportData.error && <p role="alert">{exportData.error}</p>}
              {exportData.download_url && (
                <p>
                  <a className="button" href={exportData.download_url}>
                    Download ZIP
                  </a>{" "}
                  · {exportData.image_count} images · Expires{" "}
                  {exportData.expires_at
                    ? new Date(exportData.expires_at).toLocaleString("en-US", { timeZone: "UTC" }) + " UTC"
                    : "—"}
                </p>
              )}
            </div>
          )}
        </section>
      )}
      {focused && image && (
        <div className="dialog-backdrop">
          <Modal onClose={() => void setFocused(null)} label="Image evidence"
            className="image-dialog"
          >
            <div className="section-heading">
              <h2>Image evidence</h2>
              <button
                className="secondary"
                autoFocus
                onClick={() => void setFocused(null)}
              >
                Close
              </button>
            </div>
            {(image.conditioned_source_url || image.parent_url) && <details>
              <summary>{image.conditioned_source_url || ["procedural","composite"].includes(String(image.params?.operation)) ? "Source pixels and edit region" : "Reference context"}</summary>
              <div className="annotation-canvas">
                <img src={image.conditioned_source_url || image.parent_url || ""} alt={image.conditioned_source_url ? "Actual conditioned source pixels" : "Linked source or descriptive reference"} />
                {image.edit_mask_url && <img className="annotation-mask" src={image.edit_mask_url} alt="Approved edit mask, white indicates the editable region" />}
              </div>
              <p className="muted">The edit mask defines where pixels may change. Object annotations are reviewed separately.</p>
              {image.params?.operation==="text_to_image" && <p>This reference supplied descriptive context. Text-to-image did not receive its pixels.</p>}
            </details>}
            <AnnotationReview key={image.id} image={image} jobId={jobId} labelType={plan?.task_spec.label_type || "classification"}
              editable={canEdit && REVIEW_STATES.includes(job.state)}
              onSaved={async () => {
                await client.invalidateQueries({ queryKey: ["image", focused] });
                await client.invalidateQueries({ queryKey: ["images", jobId] });
              }} />
            <h3>Checks</h3>
            {canEdit &&
              [
                "completed",
                "preview_ready",
                "awaiting_checkpoint",
                "paused_budget",
              ].includes(job.state) && (
                <button
                  className="secondary"
                  disabled={busy}
                  onClick={async () => {
                    setBusy(true);
                    setError("");
                    try {
                      await api("/images/" + focused + "/evaluate", "POST");
                      await client.invalidateQueries({
                        queryKey: ["image", focused],
                      });
                    } catch (e) {
                      setError((e as Error).message);
                    } finally {
                      setBusy(false);
                    }
                  }}
                >
                  {busy
                    ? "Evaluating visual evidence…"
                    : "Re-evaluate visual checks"}
                </button>
              )}
            {image.checks.map((check, index) => (
              <details key={index}>
                <summary>
                  {check.check_id} · {CHECK_NAMES[check.check_id] || "Verification"} · {check.outcome}
                  {check.details?.source === "explicit_user_visual_review" ? " · Human-confirmed" : ""}
                </summary>
                {typeof check.details?.reason === "string" && <p>{check.details.reason}</p>}
                <pre>{JSON.stringify(check.details, null, 2)}</pre>
              </details>
            ))}
            <details>
              <summary>Labels</summary>
              <pre>{JSON.stringify(image.labels, null, 2)}</pre>
            </details>
            <details>
              <summary>Provenance</summary>
              <p>
                {image.adapter_id} · Version {image.adapter_version} · Seed{" "}
                {image.seed}
              </p>
              <p>{image.prompt}</p>
            </details>
            <details>
              <summary>Decision history</summary>
              {image.decisions.map((decision, index) => (
                <p key={index}>
                  {decision.decision} · {decision.actor} ·{" "}
                  {new Date(decision.created_at).toLocaleString()}
                </p>
              ))}
            </details>
            {canEdit && Array.isArray(image.params?.visual_requirements) && image.params.visual_requirements.length > 0 && <details>
              <summary>Explicit visual review</summary>
              <p>CPU scores support review. Inspect the image, its class label, every requirement below, and content safety before confirming. This records your judgment, not an automatic model pass.</p>
              <ul>{(image.params.visual_requirements as {id:string;description:string}[]).map(r => <li key={r.id}>{r.description}</li>)}</ul>
              <label>Optional review note<textarea value={userReview?.imageId === image.id ? userReview.note : ""}
                onChange={e => setUserReview({imageId:image.id,note:e.target.value,confirmed:userReview?.imageId === image.id && userReview.confirmed})} maxLength={1000} /></label>
              <label><input type="checkbox" checked={userReview?.imageId === image.id && userReview.confirmed || false}
                onChange={e => setUserReview({imageId:image.id,confirmed:e.target.checked,note:userReview?.imageId === image.id ? userReview.note : ""})} />
                I inspected this image and its label; all listed requirements are satisfied and the content is safe.</label>
            </details>}
            {canEdit && (
              <>
              {error && <p role="alert">{error}</p>}
              {!REVIEW_STATES.includes(job.state) && <p role="status">Review actions are available at a checkpoint, after completion or after execution failure.</p>}
              <p>Acceptance requires current labels, passing image checks, resolved visual requirements and content safety. Unavailable model evidence needs explicit human review; hard failures require correction.</p>
              <div className="actionbar">
                <button disabled={busy || !REVIEW_STATES.includes(job.state)} onClick={() => void decide("accepted")}>
                  Accept
                </button>
                <button
                  className="secondary"
                  disabled={busy || !REVIEW_STATES.includes(job.state)}
                  onClick={() => void decide("rejected")}
                >
                  Reject
                </button>
                <button className="secondary" disabled={busy || !REVIEW_STATES.includes(job.state)}
                  onClick={async () => {
                    setBusy(true); setError("");
                    try {
                      const child = await api<Job>(`/images/${image.id}/regenerate`, "POST");
                      router.push(`/w/${ws.slug}/jobs/${child.id}/plan`);
                    } catch (e) { setError((e as Error).message); }
                    finally { setBusy(false); }
                  }}>Regenerate (new plan)</button>
                <button
                  className="secondary"
                  disabled={busy || !REVIEW_STATES.includes(job.state)}
                  onClick={() => void decide("review")}
                >
                  Flag for review
                </button>
              </div>
              </>
            )}
          </Modal>
        </div>
      )}
    </>
  );
}
