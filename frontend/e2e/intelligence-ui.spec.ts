import { expect, test, type Page } from "@playwright/test";

// All application API requests are mocked. No planner, model or GPU endpoint is called.
const pixel = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jgTEAAAAASUVORK5CYII=";
const reference = { id: "source", original_filename: "source.png", width: 100, height: 100, url: pixel, status: "ready" };
const mask = { ...reference, id: "mask", original_filename: "mask.png" };
const classes = [{ id: "negative", name: "empty", is_negative: true }, { id: "positive", name: "cup", is_negative: false }];

async function mockApp(page: Page, options: { state?: string; noPlan?: boolean; maskGate?: Promise<void>; paginate?: boolean; visualReview?: boolean } = {}) {
  const writes: { method: string; path: string; body: unknown }[] = [];
  const unexpected: string[] = [];
  const plan = {
    id: "plan", version: 1, expires_at: "2099-01-01T00:00:00Z", assumptions: [], questions: [], risks: [],
    task_spec: { target_count: 3, quality_level: "balanced", label_type: "bbox", classes: [{ name: "cup" }], split: { train: .7, val: .2, test: .1 } },
    understanding: { summary: "Fixture plan", intelligence_version: "2", reference_analysis: [], visual_requirements: [], strategy: { reference_mode: "source" } },
    feasibility: { rating: "good", score: .5, reasons: [] },
    estimates: { credits: { low: 3, high: 6 }, accepted_images: { low: 0, high: 3 }, duration_minutes: { low: 1, high: 5 }, confidence: "low", basis: "defaults", notes: [] },
    stages: [{ index: 0, name: "Edit source", type: "edit", adapter_id: "diffusers_inpaint", input_from: "references", target_outputs: 3, params: { source_asset_id: "source", mask_asset_id: "mask", region: [.25, .25, .5, .5] } }],
  };
  const image = {
    id: "image", url: pixel, thumb_url: pixel, status: "review", quality_score: null,
    checks: [], decisions: [], params: options.visualReview ? { visual_requirements: [{ id: "subject", description: "Visible fixture subject" }] } : {}, labels: [{ id: "label", type: "classification", class_id: "negative", class_name: "empty", is_current: true }],
  };
  const job = { id: "job", project_id: "project", current_plan_id: options.noPlan ? null : "plan", current_plan: options.noPlan ? null : plan,
    title: "Offline UI fixture", state: options.state || "plan_ready", target_count: 3, stage_cursor: 0, credits_spent: 0,
    counters: { generated: 0, accepted: 0, review: 0, rejected: 0 } };
  await page.route("**/api/v1/**", async route => {
    const request = route.request(), path = new URL(request.url()).pathname.replace("/api/v1", "");
    const method = request.method();
    const json = (body: unknown) => route.fulfill({ json: body });
    if (method !== "GET") {
      writes.push({ method, path, body: request.headers()["content-type"]?.includes("application/json") ? request.postDataJSON() : null });
      if (path === "/jobs/job/plan/revise") return json({ id: "job" });
      if (path === "/images/image/decision") return json({ id: "image", status: "accepted" });
      if (path === "/images/image/labels" || path === "/images/reference-image/labels") return json({ label_version: 2, status: "review" });
      if (path === "/projects/project/assets/uploads") return json({ items: [{ asset_id: "uploaded-mask", upload_url: "/api/v1/mock-upload" }] });
      if (path === "/mock-upload") return route.fulfill({ status: 200 });
      if (path === "/assets/uploaded-mask/complete") return json({ ...mask, id: "uploaded-mask" });
      if (path === "/workspaces/ws/quality-reviews") return json({ expires_at: "2099-01-01T00:00:00Z", auto_acceptance_validated: false });
      if (path === "/jobs/job/exports") return json({ id: "export", status: "pending" });
    } else {
      if (path.endsWith("/events")) return route.fulfill({ contentType: "text/event-stream", body: ": offline fixture\n\n" });
      if (path === "/workspaces") return json({ items: [{ id: "ws", slug: "fixture", name: "Fixture workspace", role: "owner" }] });
      if (path === "/workspaces/ws/projects") return json({ items: [] });
      if (path === "/workspaces/ws/jobs") return json({ items: [job] });
      if (path === "/workspaces/ws/credits") return json({ available: "100", held: "0" });
      if (path === "/jobs/job") return json(job);
      if (path === "/jobs/job/plans") return json({ items: options.noPlan ? [] : [plan] });
      if (path === "/jobs/job/references") return json({ items: [reference, { ...reference, id: "wide", original_filename: "wide.png", width: 200 }] });
      if (path === "/assets/mask") { await options.maskGate; return json(mask); }
      if (path === "/assets/uploaded-mask") return json({ ...mask, id: "uploaded-mask" });
      if (path === "/assets/uploaded-mask/mask-geometry") return json({ box: [.1, .2, .3, .4], annotation: false });
      if (path === "/jobs/job/images") {
        const search = new URL(request.url()).searchParams;
        if (search.get("origin") === "reference") return json({ items: [{ ...image, id: "reference-image" }], next_cursor: null });
        if (search.get("cursor")) return json({ items: [{ ...image, id: "image-2" }], next_cursor: null });
        return json({ items: [image], next_cursor: options.paginate ? "next-page" : null });
      }
      if (path === "/images/image") return json(image);
      if (path === "/images/reference-image") return json({ ...image, id: "reference-image" });
      if (path === "/jobs/job/classes") return json({ items: classes });
      if (path === "/jobs/job/gaps") return json({ items: [] });
      if (path === "/jobs/job/report") return json({
        summary: { generated: 2, accepted: 1, rejected: 1, review: 0, target: 3, credits_spent: "2" },
        class_balance: { cup: 1 }, verifier_stats: [], thresholds: { notice: "Offline evidence fixture." },
        coverage: [{ class: "cup", accepted_images: 1, target_images: 3, shortfall: 2, variation_coverage: { lighting: { daylight: 1 } }, view_coverage: {}, identity_validated: false }],
        domain_gap: { status: "supporting_evidence", samples: 2, nearest_cosine: .4, calibrated: false },
        diversity: { status: "unavailable", samples: 0, calibrated: false }, funnel: { create: { generated: 2, rejected: 1 } }, audit_estimates: null,
      });
      if (path === "/exports/export") return json({ id: "export", status: "pending" });
      if (path === "/workspaces/ws/adapters") return json({ items: [{ id: "diffusers_t2i", name: "SDXL", kind: "generator", workspace_enabled: true }] });
      if (path === "/jobs/job/audit-sample") return json({ cohort_size: 30, sample_size: 30, items: Array.from({ length: 30 }, (_, i) => ({ image_id: `audit-${i}`, url: pixel, artifact_sha256: "a".repeat(64) })) });
    }
    unexpected.push(`${method} ${path}`);
    return route.fulfill({ status: 404, json: { detail: "Unexpected mocked request" } });
  });
  return { writes, unexpected };
}

test("new job without a plan renders planning state without crashing", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", error => errors.push(error.message));
  const { writes, unexpected } = await mockApp(page, { state: "planning", noPlan: true });
  await page.goto("/w/fixture/jobs/job/plan");
  await expect(page.getByRole("heading", { name: "Planning your dataset…", exact: true })).toBeVisible();
  await expect(page.getByText("This page couldn’t load", { exact: true })).toHaveCount(0);
  expect(errors).toEqual([]);
  expect(writes).toEqual([]);
  expect(unexpected).toEqual([]);
});

test("source revision waits for mask metadata and rejects mismatched dimensions", async ({ page }) => {
  let releaseMask!: () => void;
  const maskGate = new Promise<void>(resolve => { releaseMask = resolve; });
  const { writes, unexpected } = await mockApp(page, { maskGate });
  await page.goto("/w/fixture/jobs/job/plan");
  await page.getByText("Source image and editable region", { exact: true }).click();
  const apply = page.getByRole("button", { name: "Apply inputs in a new plan" });
  await expect(page.getByText("Loading edit mask…", { exact: true })).toBeVisible();
  await expect(apply).toBeDisabled();
  releaseMask();
  await expect(apply).toBeEnabled();
  await page.getByLabel("Source", { exact: true }).selectOption("wide");
  await expect(page.getByText("Mask and source dimensions differ. Upload a matching mask.")).toBeVisible();
  await expect(apply).toBeDisabled();
  await page.getByLabel("Source", { exact: true }).selectOption("source");
  await apply.click();
  await expect.poll(() => writes.length).toBe(1);
  expect(writes[0]).toEqual({ method: "POST", path: "/jobs/job/plan/revise", body: { patch: {
    source_asset_id: "source", edit_region: [.25, .25, .5, .5], mask_asset_id: "mask",
    stages: [{ index: 0, params: { source_asset_id: "source", region: [.25, .25, .5, .5], mask_asset_id: "mask" } }],
  } } });
  expect(unexpected).toEqual([]);
});

test("uploaded edit mask uses measured geometry in a new immutable plan revision", async ({ page }) => {
  const { writes, unexpected } = await mockApp(page);
  await page.goto("/w/fixture/jobs/job/plan");
  await page.getByText("Source image and editable region", { exact: true }).click();
  await page.getByLabel("Upload a matching binary PNG mask").setInputFiles({ name: "mask.png", mimeType: "image/png", buffer: Buffer.from(pixel.split(",")[1], "base64") });
  const apply = page.getByRole("button", { name: "Apply inputs in a new plan" });
  await expect(apply).toBeEnabled();
  await apply.click();
  await expect.poll(() => writes.find(row => row.path === "/jobs/job/plan/revise")).toBeTruthy();
  expect(writes.find(row => row.path === "/jobs/job/plan/revise")?.body).toMatchObject({ patch: { edit_region: [.1, .2, .3, .4], mask_asset_id: "uploaded-mask" } });
  expect(unexpected).toEqual([]);
});

test("explicit visual review sends actual criteria and a user attestation", async ({ page }) => {
  const { writes, unexpected } = await mockApp(page, { state: "preview_ready", visualReview: true });
  await page.goto("/w/fixture/jobs/job/preview");
  await page.getByRole("button").filter({ has: page.getByAltText("Generated image image", { exact: true }) }).click();
  const dialog = page.getByRole("dialog", { name: "Image evidence" });
  await dialog.getByText("Explicit visual review", { exact: true }).click();
  await expect(dialog.getByText("Visible fixture subject", { exact: true })).toBeVisible();
  await dialog.getByLabel("Observed visual evidence").fill("Offline fixture review contract; not real image validation.");
  await dialog.getByRole("checkbox", { name: /I inspected this image/ }).check();
  await dialog.getByRole("button", { name: "Accept", exact: true }).click();
  await expect.poll(() => writes.length).toBe(1);
  expect(writes[0]).toMatchObject({ method: "PATCH", path: "/images/image/decision", body: {
    decision: "accepted", reviewed_requirements: ["subject"], content_safe: true,
    review_note: "Offline fixture review contract; not real image validation.",
  } });
  expect(unexpected).toEqual([]);
});

test("human annotation editor replaces absence tags with actual objects and keeps modal focus", async ({ page }) => {
  const { writes, unexpected } = await mockApp(page, { state: "preview_ready" });
  await page.goto("/w/fixture/jobs/job/preview");
  const opener = page.getByRole("button").filter({ has: page.getByAltText("Generated image image", { exact: true }) });
  await opener.click();
  const dialog = page.getByRole("dialog", { name: "Image evidence" });
  await expect(dialog).toBeVisible();
  await dialog.getByRole("button", { name: "Correct annotations" }).click();
  await dialog.getByRole("button", { name: "Add object", exact: true }).click();
  await expect(dialog.getByLabel("Class for object 1")).toHaveValue("positive");
  await expect(dialog.getByLabel("Class for object 2")).toHaveCount(0);
  await dialog.getByLabel("Reason for correction").fill("Confirmed the visible object and its box.");
  await dialog.getByRole("button", { name: "Save label version" }).click();
  await expect.poll(() => writes.length).toBe(1);
  expect(writes[0]).toMatchObject({ method: "PUT", path: "/images/image/labels", body: {
    labels: [{ class_id: "positive", type: "bbox", box: [.1, .1, .5, .5], mask_png: null, existing_label_id: null }],
  } });
  await dialog.getByRole("button", { name: "Close", exact: true }).focus();
  await page.keyboard.press("Shift+Tab");
  expect(await dialog.evaluate(element => element.contains(document.activeElement))).toBe(true);
  await page.keyboard.press("Escape");
  await expect(dialog).toHaveCount(0);
  await expect(opener).toBeFocused();
  expect(unexpected).toEqual([]);
});

test("experimental quality review needs a complete judged cohort and explicit thresholds", async ({ page }) => {
  const { writes, unexpected } = await mockApp(page);
  await page.goto("/w/fixture/settings/adapters");
  await page.getByText("Review an experimental operation for manual full runs", { exact: true }).click();
  await page.getByLabel("Finished datasets or previews").selectOption("job");
  const release = page.getByRole("button", { name: "Record reviewed release" });
  await expect(page.getByAltText(/^Blind audit image /)).toHaveCount(30);
  await expect(release).toBeDisabled();
  for (let i = 1; i <= 30; i++) await page.getByLabel(`Image ${i}: all hard requirements`, { exact: true }).selectOption("yes");
  await page.getByLabel("Independent review rubric").fill("Offline UI contract fixture; these judgments are not model quality evidence.");
  await page.getByLabel(/Approved minimum success rate/).fill("0.9");
  await page.getByLabel("I independently reviewed every sampled attempt.").check();
  await page.getByLabel("These acceptance thresholds are approved.").check();
  await expect(release).toBeDisabled();
  await page.getByLabel("Model and asset usage rights have been reviewed.").check();
  await release.click();
  await expect(page.getByRole("status")).toContainText("Automatic acceptance remains uncalibrated.");
  expect(writes).toHaveLength(1);
  expect(writes[0]).toMatchObject({ path: "/workspaces/ws/quality-reviews", body: { adapter_id: "diffusers_t2i", label_type: "classification", independent_review: true, thresholds_approved: true, license_reviewed: true } });
  expect(unexpected).toEqual([]);
});

test("explorer appends cursor pages and reference mode starts a separate query", async ({ page }) => {
  const { writes, unexpected } = await mockApp(page, { state: "completed", paginate: true });
  await page.goto("/w/fixture/jobs/job/images");
  await expect(page.getByAltText("Generated image image", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Load more images" }).click();
  await expect(page.getByAltText("Generated image image-2", { exact: true })).toBeVisible();
  await expect(page.getByText("2 images loaded.", { exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "Load more images" })).toHaveCount(0);
  await page.getByLabel("Image source", { exact: true }).selectOption("reference");
  await expect(page.getByAltText("Reference image reference-image", { exact: true })).toBeVisible();
  await expect(page.getByAltText("Generated image image", { exact: true })).toHaveCount(0);
  await expect(page.getByText("1 images loaded.", { exact: true })).toBeVisible();
  await expect(page.getByText(/References become available here after preview preparation/)).toBeVisible();
  await page.getByRole("button").filter({ has: page.getByAltText("Reference image reference-image", { exact: true }) }).click();
  const dialog = page.getByRole("dialog", { name: "Image evidence" });
  await dialog.getByRole("button", { name: "Correct annotations" }).click();
  await dialog.getByRole("button", { name: "Add object", exact: true }).click();
  await dialog.getByLabel("Reason for correction").fill("Confirmed the actual reference object region.");
  await dialog.getByRole("button", { name: "Save label version" }).click();
  await expect.poll(() => writes.length).toBe(1);
  expect(writes[0]).toMatchObject({ method: "PUT", path: "/images/reference-image/labels", body: { labels: [{ class_id: "positive", type: "bbox", box: [.1, .1, .5, .5] }] } });
  expect(unexpected).toEqual([]);
});

test("report shows measured coverage and makes missing calibration and audit evidence explicit", async ({ page }) => {
  const { unexpected } = await mockApp(page, { state: "completed" });
  await page.goto("/w/fixture/jobs/job/report");
  await expect(page.getByRole("heading", { name: "Verified coverage" })).toBeVisible();
  await page.getByText("Coverage evidence", { exact: true }).click();
  await expect(page.getByText(/"daylight": 1/)).toBeVisible();
  await page.getByText("Domain gap measurements", { exact: true }).click();
  await expect(page.getByText(/"nearest_cosine": 0.4/)).toBeVisible();
  await page.getByText("Stage funnel", { exact: true }).click();
  await expect(page.getByText(/"generated": 2/)).toBeVisible();
  await page.getByText("Human audit estimates", { exact: true }).click();
  await expect(page.getByText("No independent human audit estimates are available.")).toBeVisible();
  await expect(page.getByText("unavailable · Uncalibrated", { exact: true })).toBeVisible();
  expect(unexpected).toEqual([]);
});

test("export validates custom split percentages and submits the selected seed", async ({ page }) => {
  const { writes, unexpected } = await mockApp(page, { state: "completed" });
  await page.goto("/w/fixture/jobs/job/export");
  await expect(page.getByLabel("Training percentage")).toHaveValue("70");
  const submit = page.getByRole("button", { name: "Create export", exact: true });
  await page.getByLabel("Training percentage").fill("60");
  await expect(submit).toBeDisabled();
  await page.getByLabel("Test percentage").fill("20");
  await page.getByLabel("Split seed", { exact: true }).fill("12");
  await expect(submit).toBeEnabled();
  await submit.click();
  await expect.poll(() => writes.length).toBe(1);
  expect(writes[0]).toEqual({ method: "POST", path: "/jobs/job/exports", body: {
    format: "yolo", splits: { train: .6, val: .2, test: .2 }, seed: 12, include_review: false,
  } });
  expect(unexpected).toEqual([]);
});
