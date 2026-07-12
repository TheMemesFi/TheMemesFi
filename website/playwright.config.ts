import { defineConfig } from "@playwright/test";
import path from "node:path";

const evidenceRoot = process.env.METF_E2E_EVIDENCE_DIR ?? "/tmp/metf-wallet-e2e";

export default defineConfig({
  testDir: "./e2e",
  fullyParallel: false,
  forbidOnly: true,
  retries: 0,
  workers: 2,
  timeout: 30_000,
  expect: { timeout: 8_000 },
  outputDir: path.join(evidenceRoot, "test-results"),
  reporter: [
    ["list"],
    ["html", { outputFolder: path.join(evidenceRoot, "playwright-report"), open: "never" }],
    ["json", { outputFile: path.join(evidenceRoot, "results.json") }],
  ],
  use: {
    baseURL: "http://127.0.0.1:4173",
    browserName: "chromium",
    colorScheme: "light",
    locale: "en-US",
    reducedMotion: "reduce",
    screenshot: "on",
    trace: "retain-on-failure",
    video: "off",
  },
  projects: [
    { name: "desktop-1440", use: { viewport: { width: 1440, height: 1100 } } },
    { name: "mobile-390", use: { viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true } },
  ],
  webServer: {
    command: "npm run build && npm run preview -- --port 4173",
    url: "http://127.0.0.1:4173",
    reuseExistingServer: false,
    timeout: 30_000,
    stdout: "pipe",
    stderr: "pipe",
  },
});
