/** Studio pages: WCAG 2.2 AA (axe), feedback triage with counts, propose-from-cluster, four-eyes. */
import AxeBuilder from "@axe-core/playwright";
import { expect, type Page, test } from "@playwright/test";

import { TOKEN } from "../../playwright.studio.config";

async function axe(page: Page): Promise<void> {
  const r = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"]).analyze();
  expect(r.violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target.join(" ")).join(" | ")}`)).toEqual([]);
}

test.beforeEach(async ({ page }) => {
  await page.goto(`/login?token=${TOKEN}`);
  await expect(page.getByRole("heading", { level: 1, name: "Overview" })).toBeVisible();
});

test("every page is accessible and reachable from the navigation", async ({ page }) => {
  await axe(page);
  for (const name of ["Metrics", "Feedback", "Fixes", "Drift", "Ask"]) {
    await page.getByRole("navigation", { name: "Studio" }).getByRole("link", { name }).click();
    await expect(page.getByRole("heading", { level: 1, name })).toBeVisible();
    await axe(page);
  }
});

test("triage shows clusters with counts, and a fix can be proposed from one", async ({ page }) => {
  await page.goto("/feedback");
  await expect(page.getByRole("heading", { name: /^2 x wrong_metric/ })).toBeVisible();
  await expect(page.getByRole("heading", { name: /^1 x wrong_period/ })).toBeVisible();
  const cluster = page.locator("section", { has: page.getByRole("heading", { name: /^2 x wrong_metric/ }) });
  await expect(cluster.getByText("takings last month").first()).toBeVisible();
  await cluster.getByLabel("Fix type").selectOption("synonym");
  await cluster.getByLabel("Term").fill("takings");
  await cluster.getByLabel(/^Metric/).selectOption("net_sales");
  await cluster.getByRole("button", { name: "Propose fix" }).click();
  await expect(page.getByRole("status")).toContainText("another reviewer must approve it");
  await expect(page.getByRole("heading", { level: 1, name: "Fixes" })).toBeVisible();
  await axe(page);
});

test("four-eyes: the operator cannot approve their own fix but can approve another owner's", async ({ page }) => {
  await page.goto("/fixes");
  const rows = page.locator("tr", { hasText: "owner_b" });
  if ((await rows.count()) > 0) {
    await rows.first().getByRole("button", { name: "Approve" }).click();
    await expect(page.getByRole("status")).toContainText("four-eyes");
  }
  const theirs = page.locator("tr", { hasText: "turnover" });
  await theirs.getByRole("button", { name: "Approve" }).click();
  await expect(page.getByRole("status")).toContainText(": active");
  await expect(page.locator("tr", { hasText: "turnover" })).toContainText("regressions: none");
});

test("metrics can be tested from the page", async ({ page }) => {
  await page.goto("/metrics");
  const row = page.locator("tr", { hasText: "covers" }).first();
  await row.getByRole("button", { name: "Run golden tests" }).click();
  await expect(page.getByRole("status")).toContainText(/covers: \d+ golden tests, 0 failed/);
});
