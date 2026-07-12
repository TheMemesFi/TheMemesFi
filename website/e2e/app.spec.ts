import { expect, expectNoBlockingAccessibilityViolations, test } from "./fixtures";

test.beforeEach(async ({ page }) => {
  await page.goto("/");
});

test("renders the complete minimal launch story", async ({ page }) => {
  await expect(page).toHaveTitle("The Memes — One memecoin. Ten meme rewards.");
  await expect(page.getByRole("heading", { level: 1, name: /One memecoin\. Ten meme rewards\./ })).toBeVisible();
  await expect(page.locator(".reward-node")).toHaveCount(10);
  await expect(page.locator(".rail-track > span")).toHaveCount(10);
  await expect(page.getByText("NO STAKING", { exact: true })).toBeVisible();
  await expect(page.getByText("NO CLAIM BUTTON", { exact: true })).toBeVisible();
  await expect(page.getByText("Coin link soon", { exact: true })).toHaveCount(3);
  await expect(page.locator("body")).toContainText("confirmed WETH");
  await expect(page.locator("body")).toContainText("finalized holder snapshot");
  await expect(page.locator("body")).toContainText("pushed directly");
  await expect(page.locator("body")).toContainText("externally unaudited");
  await expect(page.getByRole("button")).toHaveCount(0);
  await expect(page.getByRole("textbox")).toHaveCount(0);
  await expect(page.locator("body")).not.toContainText("Connect wallet");
  await expect(page.locator("body")).not.toContainText(/Noxa|creator share|creator-side|Merkle|root publisher|snapshot publisher/i);
});

test("uses only the configured X destination until the coin URL exists", async ({ page }) => {
  const externalLinks = page.locator('a[target="_blank"]');
  await expect(externalLinks).toHaveCount(4);
  for (let index = 0; index < await externalLinks.count(); index += 1) {
    await expect(externalLinks.nth(index)).toHaveAttribute("href", "https://x.com/TheMemesFi");
    await expect(externalLinks.nth(index)).toHaveAttribute("rel", "noreferrer");
  }
});

test("brand is presentational and adds no extra destination", async ({ page }) => {
  await expect(page.locator("header .brand")).toHaveText(/The Memes.*mETF/);
  await expect(page.getByRole("link", { name: "The Memes home" })).toHaveCount(0);
});

test("publishes complete social preview metadata", async ({ page }) => {
  await expect(page.locator('meta[name="description"]')).toHaveAttribute("content", /planned Robinhood Chain memecoin/);
  await expect(page.locator('meta[property="og:description"]')).toHaveAttribute("content", /Rewards are not guaranteed/);
  await expect(page.locator('meta[property="og:image"]')).toHaveAttribute(
    "content",
    "https://thememes.finance/og.png",
  );
  await expect(page.locator('meta[name="twitter:card"]')).toHaveAttribute("content", "summary_large_image");
  const preview = await page.request.get("/og.png");
  expect(preview.ok()).toBe(true);
  expect(preview.headers()["content-type"]).toBe("image/png");
});

test("has no horizontal page overflow", async ({ page }) => {
  const widths = await page.evaluate(() => ({
    viewport: document.documentElement.clientWidth,
    content: document.documentElement.scrollWidth,
  }));
  expect(widths.content).toBe(widths.viewport);
});

test("passes the serious accessibility gate", async ({ page }) => {
  await expectNoBlockingAccessibilityViolations(page);
});
