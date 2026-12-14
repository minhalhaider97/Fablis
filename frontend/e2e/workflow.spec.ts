import { expect, test } from "@playwright/test";

// Worker credentials are briefly visible during this flow; never capture them.
test.use({ screenshot: "off" });

test("register, verify email, create a tenant and project, upload a reference", async ({
  page,
  request,
}) => {
  const suffix = Date.now().toString(36);
  const email = "browser-" + suffix + "@example.com";
  const password = "Browser-smoke-password-123!";
  await page.goto("/register");
  await page.getByLabel("Your name").fill("Browser verification");
  await page.getByLabel("Email", { exact: true }).fill(email);
  await page.getByLabel(/^Password/).fill(password);
  await page.getByRole("button", { name: "Create your account" }).click();
  await expect(page.getByRole("status")).toContainText("Check your email");
  let token = "";
  await expect
    .poll(async () => {
      const result = await (
        await request.get("http://localhost:8025/api/v1/messages")
      ).json();
      const mail = result.messages.find((m: { To: { Address: string }[] }) =>
        m.To.some((to) => to.Address === email),
      );
      if (!mail) return false;
      const message = await (
        await request.get("http://localhost:8025/api/v1/message/" + mail.ID)
      ).json();
      token = /token=([A-Za-z0-9_-]+)/.exec(message.Text)?.[1] ?? "";
      return Boolean(token);
    })
    .toBe(true);
  await page.goto("/verify-email?token=" + token);
  await expect(page.getByRole("status")).toContainText("Email verified");
  await page.goto("/login");
  await page.getByLabel("Email", { exact: true }).fill(email);
  await page.getByLabel(/^Password/).fill(password);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(
    page.getByRole("heading", { name: "Create a workspace" }),
  ).toBeVisible();
  await page.getByLabel("Workspace name").fill("Browser workspace " + suffix);
  await page.getByLabel("Workspace address").fill("browser-workspace-" + suffix);
  await page
    .getByRole("button", { name: "Create workspace", exact: true })
    .click();
  await expect(
    page.getByRole("heading", { name: "Your workspace" }),
  ).toBeVisible();
  await page
    .getByRole("textbox", { name: "Project name" })
    .fill("Dataset references");
  await page.getByRole("button", { name: "Create project" }).click();
  await page
    .locator(".project-list > div")
    .filter({ hasText: "Dataset references" })
    .getByRole("link", { name: "New dataset" })
    .click();
  await expect(
    page.getByRole("heading", { name: "Describe your dataset" }),
  ).toBeVisible();
  await page.getByLabel("What do you need?").fill("Create three new images of ceramic cups.");
  await expect(page.getByRole("button", { name: "Create plan", exact: true })).toBeEnabled();
  const fixture = await page.context().newPage();
  await fixture.setContent(
    '<div style="width:200px;height:120px;background:#385774;padding:30px"><div style="width:140px;height:80px;background:#edc928">Reference</div></div>',
  );
  const reference = await fixture.screenshot();
  await fixture.close();
  await page.locator('input[type="file"]').setInputFiles({
    name: "reference.png",
    mimeType: "image/png",
    buffer: reference,
  });
  await expect(page.locator(".asset-grid .asset")).toHaveCount(1);
  await expect(page.getByRole("button", { name: "Create plan", exact: true })).toBeDisabled();
  await page
    .getByLabel("What do you need?")
    .fill(
      "Create 10 classification images by varying the brightness of the yellow reference.",
    );
  await page.getByRole("checkbox", { name: "I have the rights" }).check();
  await expect(
    page.getByRole("button", { name: "Create plan", exact: true }),
  ).toBeEnabled();
  await page.screenshot({
    path: "test-results/spec-composer.png",
    fullPage: true,
  });
  // Live planning is covered by the explicit opt-in backend integration test.
  const workspaceBase = new URL(page.url()).pathname
    .split("/")
    .slice(0, 3)
    .join("/");
  await page.goto(workspaceBase + "/settings/gpu-workers");
  await expect(
    page.getByRole("heading", { name: "gpu workers", exact: true }),
  ).toBeVisible();
  await page.getByLabel("Worker name").fill("Browser GPU worker");
  await page.getByRole("button", { name: "Create worker credentials" }).click();
  await expect(
    page.getByText("Copy this secret now. It is shown once."),
  ).toBeVisible();
  await page.getByRole("button", { name: "Dismiss secret" }).click();
  const worker = page
    .locator("details")
    .filter({ hasText: "Browser GPU worker" });
  await worker.locator("summary").click();
  await expect(worker.getByText("Offline", { exact: true })).toBeVisible();
  await worker.getByRole("button", { name: "Revoke worker" }).click();
  await expect(worker.getByText("Revoked", { exact: true })).toBeVisible();
  await expect(page.locator(".error-notice")).toHaveCount(0);
});
