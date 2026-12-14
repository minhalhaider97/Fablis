import { expect, test } from "@playwright/test";
import { existsSync, readFileSync } from "node:fs";
import { resolve } from "node:path";

test.use({ screenshot: "off" });

test("live local MVP preview retains incomplete evidence for human review", async ({ page }) => {
  const job = process.env.FABLIS_MVP_PREVIEW_JOB_ID ?? "";
  const image = process.env.FABLIS_MVP_PREVIEW_IMAGE_ID ?? "";
  const sessionPath = resolve("../.local/gpu-session.json");
  test.skip(!job || !image || !existsSync(sessionPath), "Opt-in read-only local preview check");
  const session = JSON.parse(readFileSync(sessionPath, "utf8"));
  expect((await page.request.post("/api/v1/auth/login", { data: session.login })).ok()).toBeTruthy();
  await page.goto("/w/" + session.workspace.slug + "/jobs/" + job + "/preview");
  const opener = page.getByRole("button").filter({ has: page.getByAltText("Generated image " + image, { exact: true }) });
  await opener.click();
  const dialog = page.getByRole("dialog", { name: "Image evidence" });
  await expect(dialog.getByText(/S01.*warn/)).toBeVisible();
  await expect(dialog.getByText(/V14.*error/)).toBeVisible();
  await dialog.getByText("Explicit visual review", { exact: true }).click();
  await expect(dialog.getByRole("checkbox", { name: /I inspected this image/ })).not.toBeChecked();
  // Intentionally no decision or generation submission: a test cannot attest a human judgment.
  expect((await page.request.get("/api/v1/images/" + image)).ok()).toBeTruthy();
});

test("live recovered plan shows requirements and required inputs", async ({ page }) => {
  const job = process.env.FABLIS_RECOVERED_PLANNING_JOB_ID ?? "";
  const sessionPath = resolve("../.local/gpu-session.json");
  test.skip(!job || !existsSync(sessionPath), "Opt-in recovered live planning fixture");
  const session = JSON.parse(readFileSync(sessionPath, "utf8"));
  const login = await page.request.post("/api/v1/auth/login", { data: session.login });
  expect(login.ok()).toBeTruthy();
  await page.goto("/w/" + session.workspace.slug + "/jobs/" + job + "/plan");
  await expect(page.getByRole("heading", { name: "What we understood" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Questions", exact: true })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Planning failed", exact: true })).toHaveCount(0);
  await expect(page.getByText("Groq is interpreting your request and reference images.")).toHaveCount(0);
  await expect(page.getByRole("heading", { name: "Capability assessment" })).toBeVisible();
});

test("failed planning does not display an active planning indicator", async ({ page }) => {
  const job = process.env.FABLIS_FAILED_PLANNING_JOB_ID ?? "";
  const sessionPath = resolve("../.local/gpu-session.json");
  test.skip(!job || !existsSync(sessionPath), "Opt-in local failed planning fixture");
  const session = JSON.parse(readFileSync(sessionPath, "utf8"));
  const login = await page.request.post("/api/v1/auth/login", { data: session.login });
  expect(login.ok()).toBeTruthy();
  await page.goto("/w/" + session.workspace.slug + "/jobs/" + job + "/plan");
  await expect(page.getByRole("heading", { name: "Planning failed", exact: true })).toBeVisible();
  await expect(page.getByText("Groq is interpreting your request and reference images.")).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Clone and re-plan" })).toBeVisible();
});

test("legacy scores are identified and latest real model evidence is shown", async ({ page }) => {
  const job = process.env.FABLIS_AUDIT_JOB_ID ?? "";
  const image = process.env.FABLIS_AUDIT_IMAGE_ID ?? "";
  const sessionPath = resolve("../.local/gpu-session.json");
  test.skip(!job || !image || !existsSync(sessionPath), "Opt-in local audit fixture");
  const session = JSON.parse(readFileSync(sessionPath, "utf8"));
  const login = await page.request.post("/api/v1/auth/login", { data: session.login });
  expect(login.ok()).toBeTruthy();
  const base = "/w/" + session.workspace.slug + "/jobs/" + job;
  await page.goto(base + "/plan");
  await expect(page.getByRole("heading", { name: "Capability assessment" })).toBeVisible();
  await expect(page.getByText(/Legacy plan: revise it/)).toBeVisible();
  await expect(page.getByText("95 / 100", { exact: true })).toHaveCount(0);
  await page.goto(base + "/images?image=" + image);
  const dialog = page.getByRole("dialog", { name: "Image evidence" });
  await expect(dialog).toBeVisible();
  await expect(dialog.getByText(/S01.*fail/)).toBeVisible();
  const domain = dialog.locator("details").filter({ has: page.locator("summary", { hasText: /V09/ }) });
  await domain.locator("summary").click();
  await expect(domain.locator("pre")).toContainText("facebook/dinov2-small");
  await expect(domain.locator("pre")).toContainText("nearest_cosine");
  await expect(dialog.getByText("DINOv2 embedder is not configured", { exact: true })).toHaveCount(0);
});
