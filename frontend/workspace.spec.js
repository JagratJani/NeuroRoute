import { test, expect } from "@playwright/test";
const origin = process.env.NEUROROUTE_TEST_UI || "http://127.0.0.1:8501";

async function register(page) {
  await page.getByRole("button", { name: "Sign up", exact: true }).click();
  const email = "browser-" + crypto.randomUUID() + "@example.com";
  const password = crypto.randomUUID();
  await page.getByLabel("Email", { exact: true }).fill(email);
  await page.getByLabel("Password", { exact: true }).fill(password);
  await page.getByRole("button", { name: "Sign up", exact: true }).click();
  await expect(page.getByRole("button", { name: "Log out" })).toBeVisible();
  return { email, password };
}

test("inspect real runs, resize the workspace and inspect on mobile", async ({
  page,
}) => {
  test.setTimeout(150000);
  await page.setViewportSize({ width: 1280, height: 540 });
  await page.goto(origin);
  await register(page);
  const divider = page.getByRole("separator");
  const chatWidth = () =>
    page.locator(".chat").evaluate((el) => el.clientWidth);
  const start = await chatWidth();
  const box = await divider.boundingBox();
  const x = box.x + box.width / 2;
  await page.mouse.move(x, 200);
  await page.mouse.down();
  await page.mouse.move(x + 50, 200);
  expect(await chatWidth()).toBeGreaterThan(start);
  await page.mouse.move(x - 60, 200);
  await page.mouse.up();
  const smaller = await chatWidth();
  expect(smaller).toBeLessThan(start);
  await divider.press("ArrowRight");
  expect(await chatWidth()).toBeGreaterThan(smaller);
  await divider.press("ArrowLeft");
  const saved = await chatWidth();
  await page.reload();
  expect(await chatWidth()).toBe(saved);
  const touch = await page.context().newCDPSession(page);
  const handle = await divider.boundingBox();
  const finger = { x: handle.x + handle.width / 2, y: 200 };
  await touch.send("Input.dispatchTouchEvent", {
    type: "touchStart",
    touchPoints: [finger],
  });
  await touch.send("Input.dispatchTouchEvent", {
    type: "touchMove",
    touchPoints: [{ ...finger, x: finger.x + 40 }],
  });
  await touch.send("Input.dispatchTouchEvent", {
    type: "touchEnd",
    touchPoints: [],
  });
  expect(await chatWidth()).toBeGreaterThan(saved);
  async function send(question) {
    await page.getByRole("textbox").fill(question);
    const response = page.waitForResponse((r) => r.url().endsWith("/api/ask"), {
      timeout: 105000,
    });
    await page.getByRole("textbox").press("Enter");
    const run = await (await response).json();
    await expect(page.locator("aside")).toContainText(run.id);
    return run;
  }
  const first = await send("What is 12 * 850?");
  expect(first.model_calls).toBe(0);
  await expect(page.locator(".markdown")).toHaveText("10200");
  const metrics = page.locator("aside");
  const firstMetrics = await metrics.innerText();
  await expect(metrics).toContainText(first.latency_ms + " ms");
  await expect(metrics).toContainText("0 / 0");
  const second = await send("What is warm standby?");
  expect(second.route).not.toBe(first.route);
  const inspect = page.getByRole("button", { name: "View metrics" }).first();
  await inspect.click();
  expect(await metrics.innerText()).toBe(firstMetrics);
  const history = page.locator(".history");
  const scroll = (el) => el.scrollTop;
  await history.evaluate((el) => (el.scrollTop = el.scrollHeight));
  const pos = await history.evaluate(scroll);
  expect(pos).toBeGreaterThan(0);
  await metrics.evaluate((el) => (el.scrollTop = el.scrollHeight));
  expect(await metrics.evaluate(scroll)).toBeGreaterThan(0);
  expect(await history.evaluate(scroll)).toBe(pos);
  await page.setViewportSize({ width: 390, height: 680 });
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(
    390,
  );
  await inspect.scrollIntoViewIfNeeded();
  const before = await history.evaluate(scroll);
  await inspect.click();
  await expect(page.getByRole("dialog")).toContainText(first.id);
  await page.getByRole("button", { name: "Close" }).click();
  await expect(inspect).toBeFocused();
  expect(await history.evaluate(scroll)).toBe(before);
});

test("uploads, knowledge search, fixed mode and retry preserve the request", async ({
  page,
}) => {
  let attempts = 0;
  let payload;
  await page.route("**/api/ask", async (route) => {
    payload = route.request().postDataJSON();
    attempts++;
    if (attempts === 1) return route.fulfill({ status: 503 });
    await route.fulfill({
      json: {
        id: "fixture",
        answer: "| Result |\n|---|\n| Cedar |\n\n```text\nsample\n```",
        reason: "Retrieved evidence",
        confidence: "medium",
        status: "answered",
        route: "fixed",
        routing_reason: "Baseline uses Gemini once.",
        latency_ms: null,
        model_calls: 1,
        call_budget: 1,
        cost_usd: null,
        trace: [{ step: "gemini answer", ok: true, model: "test-model" }],
        sources: [{ source: "guide.txt", text: "Example passage", score: 0.9 }],
      },
    });
  });
  await page.goto(origin);
  await register(page);
  await page.getByRole("textbox").fill("Read this");
  await page.getByRole("textbox").press("Shift+Enter");
  await page.getByRole("textbox").pressSequentially("attachment");
  await page.getByRole("checkbox").check();
  await page.getByRole("combobox").selectOption("fixed");
  await page.locator("input[type=file]").setInputFiles({
    name: "sample.mp3",
    mimeType: "audio/mpeg",
    buffer: Buffer.from("example"),
  });
  await page.getByRole("button", { name: "Send" }).click();
  await expect(page.getByRole("alert")).toContainText("503");
  await expect(page.getByRole("textbox")).toHaveValue("Read this\nattachment");
  await page.getByRole("textbox").press("Enter");
  await expect(page.getByRole("table")).toContainText("Cedar");
  expect(payload).toEqual({
    text: "Read this\nattachment",
    mode: "fixed",
    documents: true,
    attachment: {
      mime: "audio/mpeg",
      data: Buffer.from("example").toString("base64"),
    },
  });
  await expect(page.locator("pre code")).toHaveText("sample\n");
  await page.locator("summary").click();
  await expect(page.getByText("Example passage")).toBeVisible();
  await expect(page.locator("aside")).toContainText("Unavailable");
});

test("a returning account reopens its calculator answer without a new request", async ({
  page,
}) => {
  await page.goto(origin);
  const { email, password } = await register(page);
  await page.reload();
  await expect(page.getByText(email, { exact: true })).toBeVisible();
  const question = "What is 12 * 850?";
  await page.getByRole("button",{name:question,exact:true}).click();
  await expect(page.getByRole("textbox")).toBeFocused();
  await expect(page.getByRole("textbox")).toHaveValue(question);
  const response = page.waitForResponse((r) => r.url().endsWith("/api/ask"));
  await page.getByRole("textbox").press("Enter");
  const run = await (await response).json();
  expect(run.model_calls).toBe(0);
  await expect(page.locator(".markdown")).toHaveText("10200");
  const metrics = await page.locator("aside").innerText();
  await page.getByRole("button", { name: "Log out" }).click();
  await expect(page.locator(".markdown")).toHaveCount(0);
  await page.getByLabel("Email", { exact: true }).fill(email);
  await page.getByLabel("Password", { exact: true }).fill(password);
  await page.getByRole("button", { name: "Log in", exact: true }).click();
  let calls = 0;
  page.on("request", (r) => {
    if (r.url().endsWith("/api/ask")) calls++;
  });
  await page.getByRole("button", { name: "History", exact: true }).click();
  await page.locator(".history-item").filter({hasText:"What is 12 * 850?"}).click();
  await expect(page.locator(".markdown")).toHaveText("10200");
  expect(await page.locator("aside").innerText()).toBe(metrics);
  expect(calls).toBe(0);
  await page.getByRole("textbox").fill("2+2");
  const continued = page.waitForResponse((r) => r.url().endsWith("/api/ask"));
  await page.getByRole("textbox").press("Enter");
  expect((await (await continued).json()).conversation_id).toBe(
    run.conversation_id,
  );
  await page.getByRole("button", { name: "View metrics" }).first().click();
  expect(await page.locator("aside").innerText()).toBe(metrics);
  await page.getByRole("button",{name:"New chat"}).click();
  await expect(page.getByRole("heading",{name:"Ask NeuroRoute"})).toBeVisible();
});

test("signing out in another tab clears drafts and pending results", async ({
  page,
  context,
}) => {
  await page.goto(origin);
  await register(page);
  const other = await context.newPage();
  await other.goto(origin);
  await expect(other.getByRole("button", { name: "Log out" })).toBeVisible();
  let release;
  const held = new Promise((resolve) => {
    release = resolve;
  });
  await page.route("**/api/ask", async (route) => {
    const result = await route.fetch();
    await held;
    await route.fulfill({ response: result });
  });
  await page.getByRole("textbox").fill("What is 12 * 850?");
  await page.getByRole("textbox").press("Enter");
  await expect(page.getByRole("status")).toContainText("Running request");
  await other.getByRole("button", { name: "Log out" }).click();
  await expect(
    page.getByRole("button", { name: "Log in", exact: true }),
  ).toBeVisible();
  await register(other);
  await expect(page.getByRole("button", { name: "Log out" })).toBeVisible();
  release();
  await page.unrouteAll({ behavior: "wait" });
  await expect(page.locator(".markdown")).toHaveCount(0);
  await expect(page.getByRole("textbox")).toHaveValue("");
  await expect(page.locator("aside")).toContainText("Select a response");
  await page.getByRole("button", { name: "History", exact: true }).click();
  await expect(page.getByRole("dialog")).toContainText(
    "No saved conversations",
  );
});
