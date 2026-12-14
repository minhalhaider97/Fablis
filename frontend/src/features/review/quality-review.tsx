"use client";
/* eslint-disable @next/next/no-img-element */
import { useState } from "react";
import { useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";

type AuditImage = { image_id: string; url: string; artifact_sha256: string };
type Cohort = { cohort_size: number; sample_size: number; items: AuditImage[] };

export function QualityReviewPanel({ workspaceId, adapters }: { workspaceId: string; adapters: { id: string; name: string; kind: string }[] }) {
  const client = useQueryClient();
  const [open,setOpen] = useState(false);
  const [selected, setSelected] = useState<string[]>([]);
  const [adapter, setAdapter] = useState("diffusers_t2i");
  const [label, setLabel] = useState("classification");
  const [rubric, setRubric] = useState("");
  const [minimum, setMinimum] = useState(""), [iou, setIou] = useState("");
  const [verdicts, setVerdicts] = useState<Record<string, string>>({});
  const [independent, setIndependent] = useState(false), [approved, setApproved] = useState(false);
  const [licensed, setLicensed] = useState(false), [busy, setBusy] = useState(false);
  const [error, setError] = useState(""), [notice, setNotice] = useState("");
  const { data: jobs } = useQuery({
    queryKey: ["audit-jobs", workspaceId],
    enabled:open,
    queryFn: () => api<{ items: { id: string; title: string }[] }>(`/workspaces/${workspaceId}/jobs?state=preview_ready&state=completed&limit=200`),
  });
  const cohorts = useQueries({ queries: selected.map(id => ({
    queryKey: ["audit-cohort", id],
    enabled:open,
    queryFn: () => api<Cohort>(`/jobs/${id}/audit-sample?limit=200&blinded=true`),
  })) });
  const images = cohorts.flatMap(query => query.data?.items || []);
  const complete = cohorts.length > 0 && cohorts.every(query => query.data && query.data.cohort_size === query.data.sample_size);
  const judged = images.every(image => verdicts[image.image_id] === "yes" || verdicts[image.image_id] === "no");
  async function submit(event: React.FormEvent) {
    event.preventDefault(); setBusy(true); setError(""); setNotice("");
    try {
      const result = await api<{ expires_at: string }>(`/workspaces/${workspaceId}/quality-reviews`, "POST", {
        adapter_id: adapter, label_type: label, rubric,
        approved_min_success_rate: Number(minimum),
        approved_min_iou: label === "classification" ? null : Number(iou),
        independent_review: independent, thresholds_approved: approved, license_reviewed: licensed,
        reviews: images.map(image => ({ image_id: image.image_id, artifact_sha256: image.artifact_sha256,
          human_met: verdicts[image.image_id] === "yes" })),
      });
      setNotice(`Manual-review release recorded until ${new Date(result.expires_at).toLocaleString()}. Automatic acceptance remains uncalibrated.`);
      await client.invalidateQueries({ queryKey: ["settings", workspaceId, "adapters"] });
    } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  }
  return <details className="panel" onToggle={e => setOpen(e.currentTarget.open)}><summary>Review an experimental operation for manual full runs</summary>
    <p>Review complete finished cohorts, including rejected outputs. Select runs made with the same operation, label type and current models. Spatial labels must be corrected or confirmed in the image editor. This review does not enable automatic acceptance.</p>
    <form className="form-stack" onSubmit={e => void submit(e)}>
      <label>Operation<select value={adapter} onChange={e => setAdapter(e.target.value)}>
        {adapters.filter(item => item.kind === "generator").map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
      </select></label>
      <label>Label type<select value={label} onChange={e => setLabel(e.target.value)}>
        <option value="classification">Classification</option><option value="bbox">Bounding boxes</option><option value="mask">Segmentation masks</option>
      </select></label>
      <label>Finished datasets or previews<select multiple size={6} value={selected} onChange={e => {
        setSelected(Array.from(e.target.selectedOptions, option => option.value)); setVerdicts({});
      }}>{jobs?.items.map(job => <option key={job.id} value={job.id}>{job.title}</option>)}</select></label>
      <p>{images.length} images loaded. At least 30 are required. Choose complete runs of up to 200 images each.</p>
      {cohorts.some(query => query.isError) && <p role="alert">A selected cohort could not be loaded.</p>}
      {!complete && selected.length > 0 && <p>Wait for all selected cohorts to load. Oversized cohorts require a separate full audit.</p>}
      <div className="image-grid">{images.map((image, index) => <div className="image-card" key={image.image_id}>
        <img loading="lazy" src={image.url} alt={`Blind audit image ${index + 1}`} />
        <label>Image {index + 1}: all hard requirements<select aria-label={`Image ${index + 1}: all hard requirements`} required value={verdicts[image.image_id] || ""} onChange={e => setVerdicts(rows => ({ ...rows, [image.image_id]: e.target.value }))}>
          <option value="">Not reviewed</option><option value="yes">Met</option><option value="no">Not met</option>
        </select></label>
      </div>)}</div>
      <label>Independent review rubric<textarea minLength={30} maxLength={4000} required value={rubric} onChange={e => setRubric(e.target.value)} /></label>
      <label>Approved minimum success rate (0–1)<input type="number" step="0.01" min="0.01" max="1" required value={minimum} onChange={e => setMinimum(e.target.value)} /></label>
      {label !== "classification" && <label>Approved minimum mean IoU (0–1)<input type="number" step="0.01" min="0.01" max="1" required value={iou} onChange={e => setIou(e.target.value)} /></label>}
      <label><input type="checkbox" checked={independent} onChange={e => setIndependent(e.target.checked)} /> I independently reviewed every sampled attempt.</label>
      <label><input type="checkbox" checked={approved} onChange={e => setApproved(e.target.checked)} /> These acceptance thresholds are approved.</label>
      <label><input type="checkbox" checked={licensed} onChange={e => setLicensed(e.target.checked)} /> Model and asset usage rights have been reviewed.</label>
      {error && <p role="alert">{error}</p>}{notice && <p role="status">{notice}</p>}
      <button disabled={busy || !complete || images.length < 30 || images.length > 2000 || !judged || !independent || !approved || !licensed}>Record reviewed release</button>
    </form>
  </details>;
}
