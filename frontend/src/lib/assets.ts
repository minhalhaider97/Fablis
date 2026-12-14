import { api } from "@/lib/api";
import type { Asset } from "@/lib/types";

export async function uploadAsset(projectId: string, file: File): Promise<Asset> {
  if (!["image/jpeg", "image/png", "image/webp"].includes(file.type) || file.size > 25 * 1024 * 1024)
    throw new Error("Use JPEG, PNG, or WebP up to 25 MB.");
  const sha256 = Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256", await file.arrayBuffer())))
    .map(value => value.toString(16).padStart(2, "0")).join("");
  const upload = (await api<{ items: { asset_id: string; upload_url: string }[] }>(
    `/projects/${projectId}/assets/uploads`, "POST", [{ filename: file.name, mime: file.type, bytes: file.size, sha256 }])).items[0];
  const response = await fetch(upload.upload_url, { method: "PUT", body: file, headers: { "Content-Type": file.type } });
  if (!response.ok) throw new Error("Upload failed. Try again.");
  const asset = await api<Asset>(`/assets/${upload.asset_id}/complete`, "POST");
  if (asset.status !== "ready") throw new Error(asset.rejection_reason ?? "Reference rejected");
  return asset;
}
