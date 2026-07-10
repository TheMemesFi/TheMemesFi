import { describe, expect, it, vi } from "vitest";

import {
  createQuoteHandler,
  type QuoteEngine,
  type QuoteEngineRequest,
  type QuoteHandlerConfig,
} from "../api/quote";

const config: QuoteHandlerConfig = {
  origin: "https://thememeetf.com",
  chainId: 46630,
  routeHash: `0x${"a".repeat(64)}`,
  poolId: `0x${"b".repeat(64)}`,
  serviceVersion: "c".repeat(40),
  serviceIdentitySha256: "d".repeat(64),
  serviceArtifactSha256: "e".repeat(64),
};

function body(overrides: Record<string, unknown> = {}) {
  return {
    schemaVersion: 1,
    chainId: 46630,
    account: "0x1111111111111111111111111111111111111111",
    action: "buy",
    amountIn: "1000",
    genesisState: 5,
    degradedPoolExit: false,
    routeHash: config.routeHash,
    poolId: config.poolId,
    serviceVersion: config.serviceVersion,
    serviceIdentitySha256: config.serviceIdentitySha256,
    serviceArtifactSha256: config.serviceArtifactSha256,
    ...overrides,
  };
}

function request(
  value: unknown = body(),
  overrides: { method?: string; origin?: string | null; headers?: Record<string, string>; raw?: string; url?: string } = {},
) {
  const headers = new Headers({ "content-type": "application/json", "sec-fetch-site": "same-origin", ...overrides.headers });
  if (overrides.origin !== null) headers.set("origin", overrides.origin ?? config.origin);
  return new Request(overrides.url ?? `${config.origin}/api/quote`, {
    method: overrides.method ?? "POST",
    headers,
    body: overrides.method === "GET" ? undefined : (overrides.raw ?? JSON.stringify(value)),
  });
}

function bundle(overrides: Record<string, unknown> = {}) {
  return {
    schemaVersion: 1,
    chainId: config.chainId,
    serviceVersion: config.serviceVersion,
    serviceIdentitySha256: config.serviceIdentitySha256,
    serviceArtifactSha256: config.serviceArtifactSha256,
    action: "buy",
    amountIn: "1000",
    routeHash: config.routeHash,
    poolId: config.poolId,
    quotedAtMs: 1_800_000_000_000,
    blockNumber: "100",
    blockHash: `0x${"f".repeat(64)}`,
    routes: [],
    market: null,
    ...overrides,
  };
}

describe("quote API transport and origin boundary", () => {
  it("is POST-only and always disables caching", async () => {
    const response = await createQuoteHandler(null, config)(request(undefined, { method: "GET" }));
    expect(response.status).toBe(405);
    expect(response.headers.get("allow")).toBe("POST");
    expect(response.headers.get("cache-control")).toContain("no-store");
  });

  it("requires the configured same origin and same-origin fetch metadata", async () => {
    const handler = createQuoteHandler(null, config);
    expect((await handler(request(body(), { origin: null }))).status).toBe(403);
    expect((await handler(request(body(), { origin: "https://attacker.invalid" }))).status).toBe(403);
    expect((await handler(request(body(), { headers: { "sec-fetch-site": "cross-site" } }))).status).toBe(403);
    expect((await handler(request(body(), { url: "https://preview.invalid/api/quote" }))).status).toBe(403);
  });

  it("requires JSON and rejects declared or actual oversized bodies", async () => {
    const handler = createQuoteHandler(null, config);
    expect((await handler(request(body(), { headers: { "content-type": "text/plain" } }))).status).toBe(415);
    expect((await handler(request(body(), { headers: { "content-length": "4097" } }))).status).toBe(413);
    expect((await handler(request(body(), { raw: JSON.stringify({ padding: "x".repeat(5_000) }) }))).status).toBe(413);
  });

  it("rejects malformed, duplicate and extra JSON fields", async () => {
    const handler = createQuoteHandler(null, config);
    expect((await handler(request(body(), { raw: "{" }))).status).toBe(400);
    const duplicate = JSON.stringify(body()).replace('"chainId":46630', '"chainId":46630,"chainId":46630');
    expect((await handler(request(body(), { raw: duplicate }))).status).toBe(400);
    expect((await handler(request({ ...body(), rpcUrl: "https://attacker.invalid" }))).status).toBe(400);
  });
});

describe("quote API deployment binding", () => {
  it("returns 503 instead of a fixture quote when no real engine is wired", async () => {
    const response = await createQuoteHandler(null, config)(request());
    expect(response.status).toBe(503);
    await expect(response.json()).resolves.toEqual({ error: "Quote engine is unavailable" });
  });

  it("rejects chain, account, route, pool and service-identity drift", async () => {
    const handler = createQuoteHandler(null, config);
    for (const mutation of [
      { chainId: 4663 },
      { account: "0x0000000000000000000000000000000000000000" },
      { routeHash: `0x${"f".repeat(64)}` },
      { poolId: `0x${"f".repeat(64)}` },
      { serviceVersion: "f".repeat(40) },
      { serviceIdentitySha256: "f".repeat(64) },
      { serviceArtifactSha256: "f".repeat(64) },
    ]) {
      expect((await handler(request(body(mutation)))).status).toBe(400);
    }
  });

  it("enforces Finalized, Recovery and degraded-exit request shapes", async () => {
    const handler = createQuoteHandler(null, config);
    expect((await handler(request(body({ action: "buy", genesisState: 7 })))).status).toBe(400);
    expect((await handler(request(body({ genesisState: null })))).status).toBe(400);
    expect((await handler(request(body({ degradedPoolExit: true, genesisState: null, action: "sellToETH" })))).status).toBe(400);

    const { routeHash: _routeHash, ...degraded } = body({ degradedPoolExit: true, genesisState: null, action: "sellToETH" });
    expect((await handler(request(degraded))).status).toBe(503);

    expect((await handler(request(body({ action: "sellToETH", genesisState: 7 })))).status).toBe(503);
  });

  it("rejects zero, malformed and uint256-overflowing amounts", async () => {
    const handler = createQuoteHandler(null, config);
    for (const amountIn of ["0", "01", "1.0", "-1", (1n << 256n).toString()]) {
      expect((await handler(request(body({ amountIn })))).status).toBe(400);
    }
  });

  it("passes only validated values to the engine and binds its response identity", async () => {
    const quote = vi.fn(async (_request: QuoteEngineRequest) => bundle());
    const engine: QuoteEngine = { quote };
    const response = await createQuoteHandler(engine, config)(request());
    expect(response.status).toBe(200);
    expect(quote).toHaveBeenCalledOnce();
    expect(quote.mock.calls[0][0]).toMatchObject({
      amountIn: 1000n,
      chainId: config.chainId,
      routeHash: config.routeHash,
      poolId: config.poolId,
      serviceVersion: config.serviceVersion,
    });
    await expect(response.json()).resolves.toMatchObject({
      serviceVersion: config.serviceVersion,
      serviceIdentitySha256: config.serviceIdentitySha256,
      serviceArtifactSha256: config.serviceArtifactSha256,
    });
  });

  it("fails closed when the engine throws or returns another deployment identity", async () => {
    const throws: QuoteEngine = { quote: async () => { throw new Error("secret RPC detail"); } };
    const wrong: QuoteEngine = { quote: async () => bundle({ poolId: `0x${"f".repeat(64)}` }) };
    for (const engine of [throws, wrong]) {
      const response = await createQuoteHandler(engine, config)(request());
      expect(response.status).toBe(503);
      expect(await response.text()).not.toContain("secret RPC detail");
    }
  });

  it("returns 503 for an incomplete server identity before reading a body", async () => {
    const response = await createQuoteHandler(null, { ...config, serviceIdentitySha256: "" })(request());
    expect(response.status).toBe(503);
  });
});
