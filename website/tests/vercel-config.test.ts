import { describe, expect, it } from "vitest";

import vercelConfig from "../vercel.json";

describe("Vercel landing-page configuration", () => {
  it("is a static Vite deployment without server functions or rewrites", () => {
    expect(vercelConfig).toMatchObject({
      $schema: "https://openapi.vercel.sh/vercel.json",
      framework: "vite",
      installCommand: "npm ci",
      buildCommand: "npm run build",
      outputDirectory: "dist",
      cleanUrls: true,
    });
    expect("functions" in vercelConfig).toBe(false);
    expect("rewrites" in vercelConfig).toBe(false);
  });

  it("keeps the static site non-embeddable with strict browser boundaries", () => {
    const headers = Object.fromEntries(vercelConfig.headers[0].headers.map(({ key, value }) => [key, value]));
    const policy = headers["Content-Security-Policy"];

    expect(policy).toContain("connect-src 'self'");
    expect(policy).toContain("frame-src 'none'");
    expect(policy).toContain("frame-ancestors 'none'");
    expect(policy).not.toMatch(/connect-src[^;]*(?:https:|wss:)/);
    expect(headers["Strict-Transport-Security"]).toContain("includeSubDomains");
    expect(headers["X-Content-Type-Options"]).toBe("nosniff");
  });
});
