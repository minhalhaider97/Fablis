"use client";
/* eslint-disable @next/next/no-img-element */
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { Output } from "@/lib/types";

type Label = {
  id?: string; class_id: string; class_name?: string; type: string;
  bbox_x?: number; bbox_y?: number; bbox_w?: number; bbox_h?: number;
  mask_url?: string; mask_png?: string; is_current?: boolean;
};

export function AnnotationReview({ image, jobId, labelType, editable, onSaved }: {
  image: Output; jobId: string; labelType: string; editable: boolean; onSaved: () => Promise<void>;
}) {
  const current = image.labels.filter(l => l.is_current !== false) as Label[];
  const [draft, setDraft] = useState<Label[]>(current);
  const [editing, setEditing] = useState(false), [busy, setBusy] = useState(false);
  const [reason, setReason] = useState(""), [error, setError] = useState("");
  const { data } = useQuery({
    queryKey: ["classes", jobId],
    queryFn: () => api<{ items: { id: string; name: string; is_negative: boolean }[] }>(`/jobs/${jobId}/classes`),
    enabled: editable,
  });
  const shown = editing ? draft : current;
  const objectClass = data?.items.find(c => labelType === "classification" || !c.is_negative);
  const update = (index: number, patch: Partial<Label>) =>
    setDraft(rows => rows.map((row, i) => i === index ? { ...row, ...patch } : row));
  async function save() {
    setBusy(true); setError("");
    try {
      await api(`/images/${image.id}/labels`, "PUT", {
        reason, labels: draft.map(l => ({
          class_id: l.class_id, type: l.type,
          box: l.type === "classification" ? null : [l.bbox_x, l.bbox_y, l.bbox_w, l.bbox_h],
          mask_png: l.mask_png || null, existing_label_id: l.id || null,
        })),
      });
      await onSaved(); setEditing(false);
    } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  }
  return <>
    <div className="annotation-canvas">
      <img src={image.url} alt="Image with current annotation overlays" />
      {shown.map((l, index) => <div key={index}>
        {l.mask_url && <img className="annotation-mask" src={l.mask_url} alt={`Mask ${index + 1}`} />}
        {l.type !== "classification" && <div className="annotation-box" style={{
          left: `${(l.bbox_x || 0) * 100}%`, top: `${(l.bbox_y || 0) * 100}%`,
          width: `${(l.bbox_w || 0) * 100}%`, height: `${(l.bbox_h || 0) * 100}%`,
        }}><span>{index + 1} · {data?.items.find(c => c.id === l.class_id)?.name || l.class_name}</span></div>}
      </div>)}
    </div>
    {editable && !editing && <button className="secondary" onClick={() => {
      setDraft(current); setEditing(true);
    }}>Correct annotations</button>}
    {editing && <fieldset disabled={busy}>
      <legend>Annotation correction</legend>
      <p>Box coordinates are fractions of the original image. Masks must be binary PNGs at the original dimensions. Saving creates a new label version and returns the image to review.</p>
      {draft.map((l, index) => <div className="annotation-row" key={index}>
        <label>Object {index + 1}<select aria-label={`Class for object ${index + 1}`} value={l.class_id}
          onChange={e => {
            const classId = e.target.value;
            if (data?.items.find(c => c.id === classId)?.is_negative) {
              setDraft([{ class_id: classId, type: "classification" }]);
            } else {
              update(index, { class_id: classId, type: labelType,
                ...(l.type === "classification" && labelType !== "classification" ? {
                  id: undefined, mask_png: undefined, mask_url: undefined,
                  bbox_x: .1, bbox_y: .1, bbox_w: .5, bbox_h: .5,
                } : {}),
              });
            }
          }}>
          {data?.items.map(c => <option key={c.id} value={c.id}>{c.name}</option>)}
        </select></label>
        {l.type !== "classification" && (["bbox_x", "bbox_y", "bbox_w", "bbox_h"] as const).map(key =>
          <label key={key}>{key.slice(5)}<input type="number" min="0" max="1" step="0.001"
            value={l[key] ?? 0} onChange={e => update(index, { [key]: Number(e.target.value) })} /></label>)}
        {l.type === "mask" && <label>Replacement binary mask<input type="file" accept="image/png" onChange={async e => {
          const file = e.target.files?.[0]; if (!file) return;
          if (file.size > 3_000_000) { setError("Mask must be under 3 MB"); return; }
          const reader = new FileReader(); reader.onload = () => {
            const url = String(reader.result); update(index, { mask_png: url.split(",")[1], mask_url: url });
          }; reader.readAsDataURL(file);
        }} /></label>}
        {l.type !== "classification" && <button className="secondary" onClick={() => setDraft(rows => rows.filter((_, i) => i !== index))}>Remove object {index + 1}</button>}
      </div>)}
      {labelType !== "classification" && data?.items.filter(c => c.is_negative).map(c =>
        <button className="secondary" key={c.id} onClick={() => setDraft([{class_id:c.id,type:"classification"}])}>
          Mark as {c.name} (no target objects)
        </button>)}
    {(labelType !== "classification" || draft.length === 0) && <button className="secondary" disabled={!objectClass} onClick={() => setDraft(rows => [...rows.filter(row => labelType === "classification" || row.type !== "classification"), {
        class_id: objectClass?.id || "", type: labelType,
        bbox_x: .1, bbox_y: .1, bbox_w: .5, bbox_h: .5,
      }])}>Add object</button>}
      <label>Reason for correction<textarea value={reason} onChange={e => setReason(e.target.value)} minLength={5} maxLength={1000} /></label>
      {error && <p role="alert">{error}</p>}
      <div className="actionbar"><button disabled={reason.trim().length < 5 || draft.length === 0} onClick={() => void save()}>Save label version</button>
        <button className="secondary" onClick={() => setEditing(false)}>Cancel</button></div>
    </fieldset>}
  </>;
}
