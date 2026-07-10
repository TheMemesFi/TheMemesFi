import { toFunctionSelector } from "viem";

import { CONTRACTS, INFRASTRUCTURE, expect, expectNoBlockingAccessibilityViolations, getBlockingAccessibilityViolations, installScenario, test } from "./fixtures";

async function chooseAction(page: import("@playwright/test").Page, action: "Buy" | "Sell to ETH" | "Redeem in kind") {
  await page.getByRole("tab", { name: action, exact: true }).click();
}

async function enterOne(page: import("@playwright/test").Page) {
  await page.locator("#trade-amount").fill("1");
}

async function expectSelected(page: import("@playwright/test").Page, route: "pool" | "zap") {
  const selected = page.locator(".route-row.selected");
  await expect(selected).toContainText(route === "pool" ? "Canonical v4 pool" : "Zap");
  await expect(selected).toContainText("Best net");
}

test("disconnected wallet connects without fallback live data", async ({ page }) => {
  await installScenario(page, { connected: false });
  await expect(page.getByRole("button", { name: "Connect wallet", exact: true })).toBeVisible();
  await expect(page.getByText("Not connected", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Connect wallet", exact: true }).click();
  await expect(page.locator(".wallet-connected")).toContainText("0x0000…0013");
  await expect(page.locator(".genesis-heading > span")).toHaveText("Finalized");
});

test("wrong-chain wallet switches to the receipt chain", async ({ page }) => {
  await installScenario(page, { chainId: 1 });
  await expect(page.locator(".wallet-wrongChain")).toContainText("Wrong chain · 1");
  await expect(page.locator(".wallet-wrongChain")).toContainText("Expected 46630");
  await page.getByRole("button", { name: "Switch chain" }).click();
  await expect(page.locator(".wallet-connected")).toContainText("Robinhood Chain");
  await expect(page.locator(".genesis-heading > span")).toHaveText("Finalized");
});

test("connected state is receipt- and runtime-verified", async ({ page }) => {
  await installScenario(page);
  await expect(page.locator(".wallet-connected")).toBeVisible();
  await page.locator(".verification-panel > summary").click();
  await expect(page.locator(".evidence-meta")).toContainText("13/13 verified");
  await expect(page.locator(".address-row")).toHaveCount(18);
  await expect(page.getByText("UNAUDITED", { exact: true })).toHaveCount(2);
  await expect(page.getByText("Genesis reserves 1% of participant ETH exactly once", { exact: false })).toBeVisible();
});

test("accessibility gate rejects serious violations", async ({ page }) => {
  await installScenario(page);
  await page.evaluate(() => {
    const probe = document.createElement("a");
    probe.id = "intentional-serious-a11y-probe";
    probe.href = "#intentional-serious-a11y-probe";
    probe.style.cssText = "position:fixed;inset:0 auto auto 0;width:20px;height:20px";
    document.body.append(probe);
  });
  const violations = await getBlockingAccessibilityViolations(page);
  expect(violations.some((violation) => violation.impact === "serious"), "the probe must exercise the serious gate").toBe(true);
  let rejected = false;
  try {
    await expectNoBlockingAccessibilityViolations(page);
  } catch {
    rejected = true;
  }
  expect(rejected, "serious Axe violations must fail the shared quality gate").toBe(true);
  await page.evaluate(() => document.querySelector("#intentional-serious-a11y-probe")?.remove());
  await expectNoBlockingAccessibilityViolations(page);
});

test("a live wallet RPC outage remains distinct from disconnect", async ({ page }) => {
  const handle = await installScenario(page);
  await handle.setRpcFailure(true);
  await expect(page.locator(".wallet-rpcUnavailable")).toContainText("RPC unavailable", { timeout: 5_000 });
  await enterOne(page);
  await expect(page.locator(".review-button")).toHaveText("Wallet RPC is unavailable");
});

test("stale quote blocks writes and requires refresh", async ({ page }) => {
  await installScenario(page, { quoteMode: "stale" });
  await enterOne(page);
  await expect(page.locator(".quote-foot")).toContainText("Stale · refresh required");
  await expect(page.locator(".review-button")).toHaveText("Quote is stale — refresh required");
  await expect(page.locator(".review-button")).toBeDisabled();
});

test("missing complete route evidence blocks writes without fake output", async ({ page }) => {
  await installScenario(page, { quoteMode: "missing" });
  await enterOne(page);
  await expect(page.locator(".quote-foot")).toContainText("Quote bundle needs exactly two routes");
  await expect(page.locator(".review-button")).toHaveText("A complete fresh quote is required");
  await expect(page.locator(".output-box")).toContainText("—");
});

test("buy selects the canonical pool winner and requires UNAUDITED confirmation", async ({ page }) => {
  const handle = await installScenario(page, { winner: "pool" });
  await enterOne(page);
  await expectSelected(page, "pool");
  await page.getByRole("button", { name: "Review buy" }).click();
  const dialog = page.getByRole("dialog", { name: "Confirm mETF buy" });
  await expect(dialog).toContainText("Canonical v4 pool");
  await expect(dialog).toContainText("UNAUDITED");
  await expectNoBlockingAccessibilityViolations(page);
  await expect(dialog.getByRole("button", { name: "Confirm in wallet" })).toBeDisabled();
  await dialog.getByRole("checkbox").check();
  await expect(dialog.getByRole("button", { name: "Confirm in wallet" })).toBeEnabled();
  await dialog.getByRole("button", { name: "Confirm in wallet" }).click();
  await expect(page.getByRole("status")).toContainText("Confirmed");
  const telemetry = await handle.telemetry();
  expect(telemetry.sentTransactions).toHaveLength(1);
  expect(telemetry.sentTransactions[0].to?.toLowerCase()).toBe(INFRASTRUCTURE.universalRouter.toLowerCase());
});

test("buy selects the five-leg Zap winner", async ({ page }) => {
  const handle = await installScenario(page, { winner: "zap" });
  await enterOne(page);
  await expectSelected(page, "zap");
  await page.getByRole("button", { name: "Review buy" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("Five-leg Zap");
  await expectNoBlockingAccessibilityViolations(page);
  await dialog.getByRole("checkbox").check();
  await dialog.getByRole("button", { name: "Confirm in wallet" }).click();
  await expect(page.getByRole("status")).toContainText("Confirmed");
  const telemetry = await handle.telemetry();
  expect(telemetry.sentTransactions).toHaveLength(1);
  expect(telemetry.sentTransactions[0].to?.toLowerCase()).toBe(CONTRACTS.zapRouter.toLowerCase());
});

test("pool sell confirms both approvals, requotes, then executes", async ({ page }) => {
  const handle = await installScenario(page, { winner: "pool" });
  await chooseAction(page, "Sell to ETH");
  await enterOne(page);
  await expectSelected(page, "pool");
  await page.getByRole("button", { name: "Review sale" }).click();
  let dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("3 (approvals first; execution requires a fresh review)");
  await dialog.getByRole("checkbox").check();
  await dialog.getByRole("button", { name: "Confirm in wallet" }).click();
  await expect(page.getByRole("status")).toContainText("Approvals confirmed. Review a fresh execution quote before the swap.");
  await expect.poll(() => handle.quoteRequests.length).toBeGreaterThanOrEqual(2);
  let telemetry = await handle.telemetry();
  expect(telemetry.sentTransactions).toHaveLength(2);
  expect(telemetry.sentTransactions[0].to?.toLowerCase()).toBe(CONTRACTS.metf.toLowerCase());
  expect(telemetry.sentTransactions[1].to?.toLowerCase()).toBe(INFRASTRUCTURE.permit2.toLowerCase());

  await expectSelected(page, "pool");
  await page.getByRole("button", { name: "Review sale" }).click();
  dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("Wallet transactions1");
  await dialog.getByRole("checkbox").check();
  await dialog.getByRole("button", { name: "Confirm in wallet" }).click();
  await expect(page.getByRole("status")).toContainText("Confirmed");
  telemetry = await handle.telemetry();
  expect(telemetry.sentTransactions).toHaveLength(3);
  expect(telemetry.sentTransactions[2].to?.toLowerCase()).toBe(INFRASTRUCTURE.universalRouter.toLowerCase());
});

test("sell selects the five-leg Zap winner", async ({ page }) => {
  const handle = await installScenario(page, { winner: "zap" });
  await chooseAction(page, "Sell to ETH");
  await enterOne(page);
  await expectSelected(page, "zap");
  await page.getByRole("button", { name: "Review sale" }).click();
  let dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("Five-leg Zap");
  await expect(dialog).toContainText("2 (approvals first; execution requires a fresh review)");
  await expectNoBlockingAccessibilityViolations(page);
  await dialog.getByRole("checkbox").check();
  await dialog.getByRole("button", { name: "Confirm in wallet" }).click();
  await expect(page.getByRole("status")).toContainText("Approvals confirmed. Review a fresh execution quote before the swap.");
  await expect.poll(() => handle.quoteRequests.length).toBeGreaterThanOrEqual(2);
  let telemetry = await handle.telemetry();
  expect(telemetry.sentTransactions).toHaveLength(1);
  expect(telemetry.sentTransactions[0].to?.toLowerCase()).toBe(CONTRACTS.metf.toLowerCase());

  await expectSelected(page, "zap");
  await page.getByRole("button", { name: "Review sale" }).click();
  dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("Wallet transactions1");
  await expectNoBlockingAccessibilityViolations(page);
  await dialog.getByRole("checkbox").check();
  await dialog.getByRole("button", { name: "Confirm in wallet" }).click();
  await expect(page.getByRole("status")).toContainText("Confirmed");
  telemetry = await handle.telemetry();
  expect(telemetry.sentTransactions).toHaveLength(2);
  expect(telemetry.sentTransactions[1].to?.toLowerCase()).toBe(CONTRACTS.zapRouter.toLowerCase());
});

test("in-kind redeem shows five independent minima and executes without an ETH quote", async ({ page }) => {
  const handle = await installScenario(page);
  await chooseAction(page, "Redeem in kind");
  await enterOne(page);
  const grid = page.getByLabel("In-kind constituent output");
  await expect(grid).toContainText("Expected 1");
  await expect(grid).toContainText("Minimum 0.97");
  await page.getByRole("button", { name: "Review in-kind redeem" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("BasketVault in kind");
  await expect(dialog).toContainText("becomes proportional deferred claim units");
  await expectNoBlockingAccessibilityViolations(page);
  await dialog.getByRole("checkbox").check();
  await dialog.getByRole("button", { name: "Confirm in wallet" }).click();
  await expect(page.getByRole("status")).toContainText("Confirmed");
  const telemetry = await handle.telemetry();
  expect(telemetry.sentTransactions).toHaveLength(1);
  expect(telemetry.sentTransactions[0].to?.toLowerCase()).toBe(CONTRACTS.basketVault.toLowerCase());
  expect(handle.quoteRequests).toHaveLength(0);
});

const genesisStates = [
  "Configured",
  "Open",
  "Committed",
  "Executing",
  "LiquidityPending",
  "Finalized",
  "Refund",
  "Recovery",
] as const;

genesisStates.forEach((label, state) => {
  test(`Genesis state ${state} renders exactly as ${label}`, async ({ page }) => {
    await installScenario(page, { genesisState: state });
    await expect(page.locator(".genesis-heading > span")).toHaveText(label);
    await expect(page.locator(".genesis-rail li.active small")).toHaveText(label);
    if (state === 6) {
      await expect(page.locator(".genesis-facts")).toContainText("Refund ETH 0.5 ETH");
      await expect(page.locator(".genesis-facts")).toContainText("CASHCAT 1");
      await expect(page.locator(".genesis-facts")).not.toContainText("Your mETF claim Claimed");
    }
    if (state === 7) {
      await expect(page.locator(".genesis-facts")).toContainText("Recovery fee 0.5 ETH");
      await expect(page.locator(".genesis-facts")).toContainText("Your mETF claim");
    }
  });
});

test("mint and redeem pauses block only their relevant write paths", async ({ page }) => {
  await installScenario(page, { mintPaused: true, redeemPaused: true, winner: "zap" });
  await expect(page.locator(".status-list")).toContainText("Mint pausePaused");
  await expect(page.locator(".status-list")).toContainText("Redeem pausePaused");
  await enterOne(page);
  await expect(page.locator(".review-button")).toHaveText("New minting is paused");
  await chooseAction(page, "Redeem in kind");
  await expect(page.locator(".review-button")).toHaveText("Vault redeems are paused");
});

test("quarantine is visible and the resulting mint freeze blocks Zap buy", async ({ page }) => {
  await installScenario(page, { quarantinedIndex: 2, mintPaused: true, winner: "zap" });
  await expect(page.locator(".status-list")).toContainText("QuarantineARROW");
  await enterOne(page);
  await expect(page.locator(".review-button")).toHaveText("New minting is paused");
});

test("partial deferred claim executes and leaves remaining units visible", async ({ page }) => {
  const handle = await installScenario(page, { deferredIndex: 1 });
  await expect(page.locator(".status-list")).toContainText("Deferred claims1 units");
  const claim = page.getByRole("group", { name: "DIH deferred claim" });
  await claim.getByLabel("Units to claim").fill("0.4");
  await claim.getByRole("button", { name: "Review DIH claim" }).click();
  const dialog = page.getByRole("dialog", { name: "Confirm DIH deferred claim" });
  await expect(dialog).toContainText("Current gross quote");
  await expect(dialog).toContainText("Minimum net received");
  await expect(dialog).toContainText("BasketVault");
  await expect(dialog).toContainText("gross quote is not the exact received amount");
  await expectNoBlockingAccessibilityViolations(page);
  await expect(dialog.getByRole("button", { name: "Confirm in wallet" })).toBeDisabled();
  await dialog.getByRole("checkbox").check();
  await dialog.getByRole("button", { name: "Confirm in wallet" }).click();
  await expect(page.getByRole("status")).toContainText("Claim confirmed");
  await expect(page.locator(".status-list")).toContainText("Deferred claims0.6 units");
  await expect(claim).toContainText("0.6 units available");
  const telemetry = await handle.telemetry();
  expect(telemetry.sentTransactions).toHaveLength(1);
  expect(telemetry.sentTransactions[0].to?.toLowerCase()).toBe(CONTRACTS.basketVault.toLowerCase());
  expect(telemetry.sentTransactions[0].data?.slice(0, 10).toLowerCase()).toBe(
    toFunctionSelector("claim(address,uint256,address,uint256)").toLowerCase(),
  );
});

test("deferred claim unit race invalidates review before any wallet transaction", async ({ page }) => {
  const handle = await installScenario(page, { deferredIndex: 1, deferredChangesBeforeConfirm: true });
  const claim = page.getByRole("group", { name: "DIH deferred claim" });
  await claim.getByLabel("Units to claim").fill("0.4");
  await claim.getByRole("button", { name: "Review DIH claim" }).click();
  const dialog = page.getByRole("dialog", { name: "Confirm DIH deferred claim" });
  await dialog.getByRole("checkbox").check();
  await dialog.getByRole("button", { name: "Confirm in wallet" }).click();
  await expect(page.getByRole("alert")).toContainText("Available claim units changed");
  await expect(page.getByRole("dialog", { name: "Confirm DIH deferred claim" })).toHaveCount(0);
  const telemetry = await handle.telemetry();
  expect(telemetry.sentTransactions).toHaveLength(0);
});

test("Recovery exposes only the trustworthy Zap-out path", async ({ page }) => {
  await installScenario(page, { genesisState: 7, winner: "pool" });
  await chooseAction(page, "Sell to ETH");
  await enterOne(page);
  await expectSelected(page, "zap");
  await expect(page.locator(".route-row").filter({ hasText: "Canonical v4 pool" })).toContainText("Unavailable · launch pool not finalized");
  await expect(page.locator(".review-button")).toHaveText("Review sale");
});

test("Genesis runtime degradation preserves only the independently verified pool exit", async ({ page }) => {
  const handle = await installScenario(page, { runtimeMismatch: "genesisEscrow", winner: "zap" });
  await chooseAction(page, "Sell to ETH");
  await enterOne(page);
  await expect(page.getByText("EXIT-ONLY DEGRADED MODE", { exact: true })).toBeVisible();
  await expectSelected(page, "pool");
  await expect(page.locator(".route-row").filter({ hasText: "Zap" })).toContainText("Unavailable · degraded system verification");
  await expect(page.locator(".review-button")).toHaveText("Review sale");
  expect(handle.quoteRequests.at(-1)?.degradedPoolExit).toBe(true);
  expect(handle.quoteRequests.at(-1)?.routeHash).toBeUndefined();
});
