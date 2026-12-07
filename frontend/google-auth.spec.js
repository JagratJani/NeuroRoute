import { expect, test } from "@playwright/test";

const origin = process.env.NEUROROUTE_TEST_UI || "http://127.0.0.1:8501";
const authUrl = "https://accounts.google.com/o/oauth2/v2/auth?prompt=select_account&state=mock-state";

for (const [title, intent, query, message] of [
  ["Log in", "login", "code=mock-code", "No NeuroRoute account found. Please sign up first."],
  ["Sign up", "register", "error=access_denied", "Google sign-in was cancelled. You can try again."],
]) {
  test(`${title} with Google opens the chooser on click and restores a retryable form`, async ({ page, context }) => {
    const starts = [];
    const callbacks = [];
    const googleRequests = [];
    await page.route("**/api/auth/me", route => route.fulfill({ status: 401, json: {} }));
    await page.route("**/api/auth/google/start", route => {
      starts.push(route.request().postDataJSON());
      return route.fulfill({ json: { authorization_url: authUrl } });
    });
    await page.route("https://accounts.google.com/**", route => {
      googleRequests.push(route.request().url());
      return route.fulfill({
        contentType: "text/html",
        body: `<a href="${origin}/auth/google/callback?state=mock-state&amp;${query}">Return to NeuroRoute</a>`,
      });
    });
    await page.route("**/api/auth/google/callback", route => {
      callbacks.push(route.request().postDataJSON());
      return route.fulfill({ status: intent === "login" ? 404 : 400, json: { detail: message } });
    });

    await page.goto(origin);
    if (intent === "register") await page.getByRole("button", { name: "Sign up", exact: true }).click();
    const button = page.getByRole("button", { name: title + " with Google", exact: true });
    await expect(button).toBeVisible();
    await expect(page.getByLabel("Email", { exact: true })).toBeVisible();
    await expect(page.getByLabel("Password", { exact: true })).toBeVisible();
    await expect(page.getByRole("button", { name: /Start again|Sign in as/i })).toHaveCount(0);
    expect([...starts, ...googleRequests]).toEqual([]);
    await button.click();
    await expect(page).toHaveURL(authUrl);
    expect(context.pages()).toHaveLength(1);
    expect(starts).toEqual([{ intent, redirect: true }]);
    await page.getByRole("link", { name: "Return to NeuroRoute" }).click();
    await expect(page.getByRole("heading", { name: title, exact: true })).toBeVisible();
    await expect(page.getByRole("alert")).toHaveText(message);
    expect(callbacks).toEqual([{
      state: "mock-state", intent,
      code: intent === "login" ? "mock-code" : null,
      error: intent === "register" ? "access_denied" : null,
    }]);
    await expect(page).toHaveURL(origin + "/");
    await button.click();
    await expect(page).toHaveURL(authUrl);
    expect(starts).toHaveLength(2);
    await page.goBack();
    await expect(page.getByRole("heading", { name: title, exact: true })).toBeVisible();
    await expect(page.getByRole("alert")).toHaveText("Google sign-in was cancelled. You can try again.");
    await expect(button).toBeEnabled();
  });
}
