/**
 * UI-01..05 / IF-SYS-114-V04: Playwright + axe (WCAG 2.2 AA) against both builds:
 * the React component (react.html) and the Web Component (wc.html, shadow DOM).
 * Every test fails if the page requests anything off-origin, violates the page CSP
 * (no 'unsafe-eval', connect-src 'self') or logs an error.
 */
import AxeBuilder from "@axe-core/playwright";
import { expect, type Page, test } from "@playwright/test";

const ORIGIN = "http://127.0.0.1:4317";
const PAGES = [
  ["react", "/test/pages/react.html"],
  ["web component", "/test/pages/wc.html"],
] as const;
const WCAG = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"];

interface Guard {
  offsite: string[];
  errors: string[];
}

const guards = new WeakMap<Page, Guard>();

test.beforeEach(async ({ page }) => {
  const g: Guard = { offsite: [], errors: [] };
  guards.set(page, g);
  await page.route((url) => !url.href.startsWith(ORIGIN) && !url.href.startsWith("data:"), (route) => {
    g.offsite.push(route.request().url());
    return route.abort();
  });
  page.on("console", (m) => m.type() === "error" && g.errors.push(m.text()));
  page.on("pageerror", (e) => g.errors.push(String(e)));
  await page.addInitScript(() => {
    (window as any).__csp = [];
    document.addEventListener("securitypolicyviolation", (e) => (window as any).__csp.push(`${e.violatedDirective} ${e.blockedURI}`));
  });
  // Every navigation carries ?t=<test id> so the fake host keeps a call log per test.
  const id = test.info().testId;
  const goto = page.goto.bind(page);
  page.goto = ((u: string, o?: Parameters<Page["goto"]>[1]) => goto(u + (u.includes("?") ? "&" : "?") + `t=${id}`, o)) as Page["goto"];
});

test.afterEach(async ({ page }) => {
  const g = guards.get(page)!;
  expect(g.offsite, "off-origin requests").toEqual([]);
  expect(await page.evaluate(() => (window as any).__csp), "CSP violations").toEqual([]);
  expect(g.errors.filter((e) => !e.includes("Failed to load resource")), "console errors").toEqual([]);
});

async function axe(page: Page): Promise<void> {
  const r = await new AxeBuilder({ page }).withTags(WCAG).analyze();
  const found = r.violations.map((v) => `${v.id} (${v.impact}): ${v.nodes.map((n) => n.target.join(" ")).join(" | ")}`);
  expect(found).toEqual([]);
}

async function calls(page: Page): Promise<Array<{ method: string; path: string; body: any; ctype: string | null }>> {
  return (await page.request.get(`${ORIGIN}/__calls?t=${test.info().testId}`)).json();
}

async function ask(page: Page, question: string): Promise<void> {
  const box = page.getByRole("combobox");
  await box.fill(question);
  await box.press("Escape");
  await box.press("Enter");
}

for (const [kind, url] of PAGES) {
  test.describe(kind, () => {
    test("initial state is accessible and offers policy-filtered suggestions", async ({ page }) => {
      await page.goto(url);
      const box = page.getByRole("combobox", { name: "Ask a question about your business" });
      await expect(box).toBeVisible();
      await axe(page);
      await box.focus();
      const list = page.getByRole("listbox", { name: "Suggestions" });
      await expect(list).toBeVisible();
      await expect(list.getByRole("option")).toHaveCount(3);
      await axe(page);
    });

    test("KPI answer: value, certification, confidence, assumptions", async ({ page }) => {
      await page.goto(url);
      await ask(page, "net sales last month");
      const answer = page.getByRole("article", { name: "Answer" });
      await expect(answer.locator(".if-kpi-value")).toHaveText("₹26,465.37");
      await expect(answer.getByText("Certified", { exact: true })).toBeVisible();
      await expect(answer.getByText("Confidence: medium")).toBeVisible();
      await answer.locator("summary", { hasText: "Assumptions" }).click();
      await expect(answer.getByText(/results are limited to your organization scope/)).toBeVisible();
      await axe(page);
      const log = await calls(page);
      const post = log.find((c) => c.path === "/insights/ask")!;
      expect(post.body.question).toBe("net sales last month");
      expect(post.body.conversation_id).toMatch(/^ui-[0-9a-f]{24}$/);
      expect(Object.keys(post.body).sort()).toEqual(["conversation_id", "question"]);
      expect(post.ctype).toBe("application/json");
    });

    test("chart renders as SVG with alt text, and toggles to a data table", async ({ page }) => {
      await page.goto(url);
      await ask(page, "net sales by outlet last month");
      const figure = page.locator("figure.if-chart");
      const img = figure.getByRole("img");
      await expect(img).toHaveAttribute("aria-label", /.+/);
      await expect(img.locator("svg")).toBeVisible();
      await axe(page);
      const toggle = figure.getByRole("button", { name: "Show table" });
      await toggle.click();
      const table = figure.getByRole("table");
      await expect(table).toBeVisible();
      expect(await table.locator("tbody tr").count()).toBeGreaterThan(1);
      await expect(figure.getByRole("button", { name: "Show chart" })).toHaveAttribute("aria-pressed", "true");
      await axe(page);
      await figure.getByRole("button", { name: "Show chart" }).click();
      await expect(figure.getByRole("img").locator("svg")).toBeVisible();
    });

    test("keyboard only: open suggestions, pick one, get the answer", async ({ page }) => {
      await page.goto(url);
      await page.keyboard.press("Tab");
      const box = page.getByRole("combobox");
      await expect(box).toBeFocused();
      await expect(page.getByRole("listbox")).toBeVisible();
      await page.keyboard.press("ArrowDown");
      const first = page.getByRole("option").first();
      await expect(first).toHaveAttribute("aria-selected", "true");
      await expect(box).toHaveAttribute("aria-activedescendant", (await first.getAttribute("id"))!);
      await page.keyboard.press("Enter");
      await expect(page.locator(".if-kpi-value")).toHaveText("₹26,465.37");
      await expect(box).toHaveValue("Net sales this month");
      await box.focus();
      await box.press("ArrowDown");
      await expect(page.getByRole("listbox")).toBeVisible();
      await box.press("Escape");
      await expect(page.getByRole("listbox")).toBeHidden();
    });

    test("clarification chips re-ask with the chosen metric", async ({ page }) => {
      await page.goto(url);
      await ask(page, "sales");
      await expect(page.getByRole("heading", { name: "Which one did you mean?" })).toBeVisible();
      await expect(page.locator(".if-chip")).toHaveText(["Gross sales", "Item sales", "Net sales"]);
      await axe(page);
      await page.getByRole("button", { name: "Net sales" }).click();
      await expect(page.locator(".if-kpi-value")).toHaveText("₹26,465.37");
      const asked = (await calls(page)).filter((c) => c.path === "/insights/ask").map((c) => c.body.question);
      expect(asked).toEqual(["sales", "Net sales"]);
    });

    test("how-calculated dialog: plain words, no SQL without permission, focus returns", async ({ page }) => {
      await page.goto(url);
      await ask(page, "net sales last month");
      const button = page.getByRole("button", { name: "How was this calculated?" });
      await button.click();
      const dialog = page.getByRole("dialog", { name: "How this answer was calculated" });
      await expect(dialog).toBeVisible();
      await expect(dialog.getByText("Calculate Net sales, for previous month: 2026-09-01 to 2026-10-01.")).toBeVisible();
      await expect(dialog.getByText("Metric definitions")).toBeVisible();
      await expect(dialog.getByText("SQL", { exact: true })).toHaveCount(0);
      await expect(dialog.getByRole("button", { name: "Close" })).toBeFocused();
      await axe(page);
      await page.keyboard.press("Escape");
      await expect(dialog).toBeHidden();
      await expect(button).toBeFocused();
    });

    test("feedback: thumbs down with a reason and comment", async ({ page }) => {
      await page.goto(url);
      await ask(page, "net sales last month");
      await page.getByRole("button", { name: "Not helpful" }).click();
      await expect(page.getByRole("button", { name: "Not helpful" })).toHaveAttribute("aria-pressed", "true");
      await page.getByLabel("What was wrong?").selectOption("wrong_period");
      await page.getByLabel("Comment (optional)").fill("I meant this month");
      await axe(page);
      await page.getByRole("button", { name: "Send feedback" }).click();
      await expect(page.locator(".if-note", { hasText: "Thanks, your feedback was recorded." })).toBeVisible();
      const fb = (await calls(page)).find((c) => c.path.endsWith("/feedback"))!;
      expect(fb.body).toEqual({ rating: "down", reason: "wrong_period", comment: "I meant this month" });
    });

    test("export: offered only with the export action, downloads the server's watermarked file", async ({ page }) => {
      await page.goto(url);
      await ask(page, "net sales by outlet last month");
      await expect(page.getByRole("article", { name: "Answer" }).locator(".if-answer-text")).not.toBeEmpty();
      await expect(page.getByRole("button", { name: "Export CSV" })).toHaveCount(0); // no export action
      await ask(page, "exportable breakdown");
      const button = page.getByRole("button", { name: "Export CSV" });
      await expect(button).toBeVisible();
      await axe(page);
      const [download] = await Promise.all([page.waitForEvent("download"), button.click()]);
      expect(download.suggestedFilename()).toMatch(/^insightflow-eeeeeeee-test\.csv$/);
      const path = await download.path();
      const text = (await import("node:fs")).readFileSync(path!, "utf8");
      expect(text).toContain("# exported_by: mgr.south");
      await expect(page.getByRole("status")).toHaveText("The export was downloaded. It is watermarked with your name.");
      const exp = (await calls(page)).find((c) => c.path.includes("/export"))!;
      expect(exp.method).toBe("GET");
      expect(exp.path).toMatch(/\/answers\/e{31}1\/export\?format=csv$/);
      await ask(page, "export refused");
      await page.getByRole("button", { name: "Export CSV" }).click();
      await expect(page.getByRole("status")).toHaveText("You are not allowed to export this data.");
    });

    test("document answer shows its sources", async ({ page }) => {
      await page.goto(url);
      await ask(page, "How often should the cash drawer be counted?");
      const sources = page.getByRole("heading", { name: "Sources" });
      await expect(sources).toBeVisible();
      await expect(page.locator(".if-citations q")).toHaveText("Count the cash drawer twice a day.");
      await expect(page.locator(".if-citations")).toContainText("Loss-prevention SOP · §2.5 Cash handling · effective 2026-01-01");
      await axe(page);
    });

    test("why-did-it-change answer lists drivers", async ({ page }) => {
      await page.goto(url);
      await ask(page, "why did net sales change last month");
      await expect(page.getByRole("heading", { name: "What changed" })).toBeVisible();
      await expect(page.getByRole("table", { name: "What changed" }).locator("tbody tr").first()).toContainText("Koramangala");
      await page.getByText("Details", { exact: true }).click();
      await expect(page.locator(".if-narrative")).toContainText("Hypotheses (not verified)");
      await axe(page);
    });

    test("denied and abstained answers carry no data or badges; only abstained can be rated", async ({ page }) => {
      await page.goto(url);
      for (const [q, rateable] of [["secret numbers", false], ["drop table orders", true]] as const) {
        await ask(page, q);
        const answer = page.getByRole("article", { name: "Answer" });
        await expect(answer.locator(".if-answer-text")).not.toBeEmpty();
        await expect(answer.locator(".if-badge, .if-kpi, figure")).toHaveCount(0);
        await expect(answer.getByRole("button", { name: "How was this calculated?" })).toHaveCount(0);
        await expect(answer.getByRole("button", { name: "Not helpful" })).toHaveCount(rateable ? 1 : 0);
      }
      await axe(page);
    });

    test("errors are announced with stable messages", async ({ page }) => {
      await page.goto(url);
      for (const [q, text] of [
        ["busy", "The system is busy. Please try again in a moment."],
        ["signed out", "Please sign in to ask questions."],
        ["boom", "Something went wrong. Please try again."],
      ] as const) {
        await ask(page, q);
        await expect(page.getByRole("alert")).toHaveText(text);
      }
      await axe(page);
    });

    test("streaming mode shows progress then the final answer", async ({ page }) => {
      await page.goto(`${url}?stream`);
      await ask(page, "net sales last month");
      await expect(page.locator(".if-kpi-value")).toHaveText("₹26,465.37");
      expect((await calls(page)).map((c) => c.path)).toContain("/insights/ask/stream");
    });

    test("Hindi strings and right-to-left layout", async ({ page }) => {
      await page.goto(`${url}?locale=hi-IN&dir=rtl`);
      const box = page.getByRole("combobox", { name: "अपने व्यवसाय के बारे में प्रश्न पूछें" });
      await expect(box).toBeVisible();
      const root = page.locator(".if-root");
      await expect(root).toHaveAttribute("dir", "rtl");
      expect(await root.evaluate((el) => getComputedStyle(el).direction)).toBe("rtl");
      const submit = page.getByRole("button", { name: "पूछें" });
      const [b, i] = [await submit.boundingBox(), await box.boundingBox()];
      expect(b!.x).toBeLessThan(i!.x); // the button sits at the inline end, i.e. on the left
      await ask(page, "net sales last month");
      await expect(page.getByText("प्रमाणित", { exact: true })).toBeVisible();
      await axe(page);
    });
  });
}

test("web component: shadow DOM, events, theme tokens from the host page", async ({ page }) => {
  await page.goto("/test/pages/wc.html?theme");
  const hasShadow = await page.locator("insight-ask").evaluate((el) => el.shadowRoot !== null && el.shadowRoot.querySelector(".if-root") !== null);
  expect(hasShadow).toBe(true);
  const submit = page.getByRole("button", { name: "Ask" });
  expect(await submit.evaluate((el) => getComputedStyle(el).backgroundColor)).toBe("rgb(107, 33, 168)");
  expect(await submit.evaluate((el) => getComputedStyle(el).borderTopLeftRadius)).toBe("2px");
  await ask(page, "net sales last month");
  await expect(page.locator(".if-kpi-value")).toHaveText("₹26,465.37");
  const events = await page.evaluate(() => (window as any).__events);
  expect(events.map((e: any) => e.name)).toEqual(["insightflow:answer"]);
  expect(events[0].detail.contract_version).toBe("2.0");
  await ask(page, "busy");
  await expect(page.getByRole("alert")).toBeVisible();
  const last = (await page.evaluate(() => (window as any).__events)).at(-1);
  expect(last).toEqual({ name: "insightflow:error", detail: { code: "IF-EXEC-ADMISSION-RATE", message: "IF-EXEC-ADMISSION-RATE: slow down" } });
  await axe(page);
});

test("web component: initial-question attribute and messages property", async ({ page }) => {
  await page.goto("/test/pages/wc.html?initial-question=net%20sales%20last%20month");
  await expect(page.locator(".if-kpi-value")).toHaveText("₹26,465.37");
  await page.locator("insight-ask").evaluate((el: any) => (el.messages = { ask: "Go" }));
  await expect(page.getByRole("button", { name: "Go" })).toBeVisible();
});

test("negative control: CSP blocks off-origin fetches and eval; the route guard catches the rest", async ({ page }) => {
  const g = guards.get(page)!;
  await page.goto("/test/pages/react.html");
  await page.evaluate(() => fetch("https://cdn.example.invalid/lib.js").catch(() => undefined));
  await expect.poll(() => page.evaluate(() => (window as any).__csp as string[])).toContain("connect-src https://cdn.example.invalid/lib.js");
  // (page.evaluate runs outside the page CSP, so eval is probed from a real page script)
  await page.addScriptTag({ url: "/test/pages/eval-probe.js" });
  await expect.poll(() => page.evaluate(() => (window as any).__evalAllowed)).toBe(false);
  await page.goto("/test/pages/react.html?nocsp");
  await page.evaluate(() => fetch("https://cdn.example.invalid/lib.js").catch(() => undefined));
  await expect.poll(() => g.offsite).toEqual(["https://cdn.example.invalid/lib.js"]);
  // All deliberate: clear them so afterEach checks the rest of the page.
  g.offsite.length = 0;
  g.errors.length = 0;
  await page.evaluate(() => ((window as any).__csp = []));
});
