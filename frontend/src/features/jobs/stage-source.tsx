"use client";
/* eslint-disable @next/next/no-img-element */
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { uploadAsset } from "@/lib/assets";
import type { Asset } from "@/lib/types";

export function StageSource({ jobId, projectId, stage, editable, onApply }: {
  jobId: string; projectId: string;
  stage: { index: number; adapter_id: string; input_from?: string | number; params?: Record<string, unknown> };
  editable: boolean; onApply: (patch: Record<string, unknown>) => Promise<void>;
}) {
  const params = stage.params || {};
  const [source, setSource] = useState(String(params.source_asset_id || ""));
  const [mask, setMask] = useState(String(params.mask_asset_id || ""));
  const [region, setRegion] = useState<number[]>(Array.isArray(params.region) ? params.region.map(Number) : [.25, .25, .5, .5]);
  const [busy, setBusy] = useState(false), [error, setError] = useState("");
  const [useCrop,setUseCrop] = useState(Array.isArray(params.reference_region));
  const [referenceRegion,setReferenceRegion] = useState<number[]>(Array.isArray(params.reference_region) ? params.reference_region.map(Number) : [0,0,1,1]);
  const { data: refs, error: referenceError } = useQuery({ queryKey: ["job-references", jobId],
    queryFn: () => api<{ items: Asset[] }>(`/jobs/${jobId}/references`), enabled: stage.input_from === "references" });
  const selected = source || (refs?.items.length === 1 ? refs.items[0].id : "");
  const asset = refs?.items.find(item => item.id === selected);
  const { data: maskAsset, error: maskError } = useQuery({ queryKey: ["asset", mask], enabled: !!mask,
    queryFn: () => api<Asset>(`/assets/${encodeURIComponent(mask)}`) });
  const inpaint = stage.adapter_id === "diffusers_inpaint";
  const cropCapable = stage.adapter_id.startsWith("diffusers_") && !inpaint;
  const cropValid = referenceRegion.length===4 && referenceRegion.every(Number.isFinite) && referenceRegion[0]>=0 && referenceRegion[1]>=0 && referenceRegion[2]>0 && referenceRegion[3]>0 && referenceRegion[0]+referenceRegion[2]<=1 && referenceRegion[1]+referenceRegion[3]<=1;
  const valid = region.length === 4 && region.every(Number.isFinite) && region[0] >= 0 && region[1] >= 0 && region[2] > 0 && region[3] > 0 && region[0] + region[2] <= 1 && region[1] + region[3] <= 1;
  const maskMatches = !maskAsset || !asset || (maskAsset.width === asset.width && maskAsset.height === asset.height);
  const inputsReady = !!asset && (!mask || !!maskAsset);
  if (stage.input_from !== "references" || stage.adapter_id === "diffusers_t2i") return null;
  if (referenceError) return <p role="alert">Cannot load source images: {referenceError.message}</p>;
  if (!refs) return <p role="status">Loading source images…</p>;
  if (!refs.items.length) return <p role="alert">This stage needs an attached source image.</p>;
  async function apply() {
    setError(""); setBusy(true);
    try {
      const inputs: Record<string, unknown> = { source_asset_id: selected };
      if (inpaint) { inputs.region = region; if (mask) inputs.mask_asset_id = mask; }
      if (cropCapable) inputs.reference_region = useCrop ? referenceRegion : [0,0,1,1];
      const patch: Record<string, unknown> = { stages: [{ index: stage.index, params: inputs }] };
      if (stage.index === 0) {
        patch.source_asset_id = selected;
        if (cropCapable) patch.reference_region = inputs.reference_region;
        if (inpaint) { patch.edit_region = region; if (mask) patch.mask_asset_id = mask; }
      }
      await onApply(patch);
    } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  }
  return <details><summary>Source image{inpaint ? " and editable region" : ""}</summary>
    {cropCapable && editable && <fieldset><legend>Optional reference region</legend>
      <label><input type="checkbox" checked={useCrop} onChange={e=>setUseCrop(e.target.checked)} />Use a region I selected for reference conditioning</label>
      {useCrop && <div className="annotation-row">{["Left","Top","Width","Height"].map((name,index)=><label key={name}>{name}<input type="number" min="0" max="1" step="0.001" value={referenceRegion[index]} onChange={e=>setReferenceRegion(values=>values.map((v,i)=>i===index?Number(e.target.value):v))} /></label>)}</div>}
      <p className="muted">Normalized source coordinates. This selects conditioning pixels, not an object annotation or guaranteed attribute transfer.</p>
      {useCrop && !cropValid && <p role="alert">Reference region must fit inside the source.</p>}
    </fieldset>}
    <label>Source<select aria-label="Source" disabled={!editable || busy} value={selected} onChange={e => setSource(e.target.value)}>
      <option value="">Choose an attached reference</option>{refs.items.map(item => <option key={item.id} value={item.id}>{item.original_filename}</option>)}
    </select></label>
    {asset && <div className="annotation-canvas"><img src={asset.url} alt="Selected source before generation" />
      {inpaint && maskAsset && maskMatches ? <img className="annotation-mask" src={maskAsset.url} alt="Binary edit mask" /> : inpaint && valid && <div className="annotation-box" style={{ left: `${region[0] * 100}%`, top: `${region[1] * 100}%`, width: `${region[2] * 100}%`, height: `${region[3] * 100}%` }} />}
    </div>}
    {inpaint && !mask && <div className="annotation-row">{["Left", "Top", "Width", "Height"].map((name, index) => <label key={name}>{name}<input type="number" min="0" max="1" step="0.001" disabled={!editable || busy} value={region[index]} onChange={e => setRegion(values => values.map((value, i) => i === index ? Number(e.target.value) : value))} /></label>)}</div>}
    {inpaint && editable && <label>Upload a matching binary PNG mask<input type="file" accept="image/png" disabled={busy} onChange={async e => {
      const file = e.target.files?.[0]; if (!file) return;
      setBusy(true); setError("");
      try {
        if (file.type !== "image/png") throw new Error("Use a black/white PNG mask.");
        const uploaded = await uploadAsset(projectId, file);
        const geometry = await api<{ box: number[] }>(`/assets/${uploaded.id}/mask-geometry`);
        setMask(uploaded.id); setRegion(geometry.box);
      } catch (e) { setError((e as Error).message); }
      finally { setBusy(false); }
    }} /></label>}
    {inpaint && <p className="muted">White pixels may change; black pixels must remain unchanged. This input mask does not create object annotations. A new plan needs preview and approval.</p>}
    {!maskMatches && <p role="alert">Mask and source dimensions differ. Upload a matching mask.</p>}
    {mask && !maskAsset && !maskError && <p role="status">Loading edit mask…</p>}
    {maskError && <p role="alert">Cannot load edit mask: {maskError.message}</p>}
    {selected && !asset && <p role="alert">The selected source is no longer attached. Choose a source image.</p>}
    {error && <p role="alert">{error}</p>}
    {editable && <button className="secondary" disabled={busy || !inputsReady || !maskMatches || (inpaint && !valid) || (useCrop && !cropValid)} onClick={() => void apply()}>Apply inputs in a new plan</button>}
  </details>;
}
