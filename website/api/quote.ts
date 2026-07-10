import type { Address, Hex } from "viem";

import { createProductionQuoteRuntime, productionEnvironment } from "../server/bootstrap";

const MAX_BODY_BYTES = 4_096;
const ADDRESS_PATTERN = /^0x[0-9a-fA-F]{40}$/;
const HASH_PATTERN = /^0x[0-9a-fA-F]{64}$/;
const SHA256_PATTERN = /^[0-9a-f]{64}$/;
const COMMIT_PATTERN = /^[0-9a-f]{40}$/;
const ZERO_ADDRESS = "0x0000000000000000000000000000000000000000";
const UINT256_MAX = (1n << 256n) - 1n;
const COMMON_HEADERS = {
  "cache-control": "no-store, max-age=0",
  "content-type": "application/json; charset=utf-8",
  "x-content-type-options": "nosniff",
} as const;

export interface QuoteEngineRequest {
  schemaVersion: 1;
  chainId: 4663 | 46630;
  account: Address;
  action: "buy" | "sellToETH";
  amountIn: bigint;
  genesisState: 5 | 7 | null;
  degradedPoolExit: boolean;
  routeHash?: Hex;
  poolId: Hex;
  serviceVersion: string;
  serviceIdentitySha256: string;
  serviceArtifactSha256: string;
}

export interface QuoteEngine {
  quote(request: QuoteEngineRequest): Promise<unknown>;
}

export interface QuoteHandlerConfig {
  origin: string;
  chainId: 4663 | 46630;
  routeHash: Hex;
  poolId: Hex;
  serviceVersion: string;
  serviceIdentitySha256: string;
  serviceArtifactSha256: string;
}

interface RawQuoteRequest {
  schemaVersion: number;
  chainId: number;
  account: string;
  action: string;
  amountIn: string;
  genesisState: number | null;
  degradedPoolExit: boolean;
  routeHash?: string;
  poolId: string;
  serviceVersion: string;
  serviceIdentitySha256: string;
  serviceArtifactSha256: string;
}

function response(status: number, error: string, extraHeaders: Record<string, string> = {}): Response {
  return new Response(JSON.stringify({ error }), { status, headers: { ...COMMON_HEADERS, ...extraHeaders } });
}

function jsonResponse(value: unknown): Response {
  return new Response(JSON.stringify(value), { status: 200, headers: COMMON_HEADERS });
}

function isObject(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === "object" && !Array.isArray(value);
}

function hasExactKeys(value: Record<string, unknown>, expected: readonly string[]): boolean {
  const present = Object.keys(value).sort();
  const sorted = [...expected].sort();
  return present.length === sorted.length && present.every((key, index) => key === sorted[index]);
}

function hasDuplicateKeys(raw: string): boolean {
  const keys = new Set<string>();
  const pattern = /"((?:\\.|[^"\\])*)"\s*:/g;
  for (const match of raw.matchAll(pattern)) {
    let key: string;
    try {
      key = JSON.parse(`"${match[1]}"`) as string;
    } catch {
      return true;
    }
    if (keys.has(key)) return true;
    keys.add(key);
  }
  return false;
}

function validOrigin(value: string): string | null {
  try {
    const parsed = new URL(value);
    if (parsed.protocol !== "https:" || parsed.username || parsed.password || parsed.pathname !== "/" || parsed.search || parsed.hash) {
      return null;
    }
    return parsed.origin;
  } catch {
    return null;
  }
}

function normalizeConfig(config: QuoteHandlerConfig | null): QuoteHandlerConfig | null {
  if (!config) return null;
  const origin = validOrigin(config.origin);
  if (
    !origin
    || (config.chainId !== 4663 && config.chainId !== 46630)
    || !HASH_PATTERN.test(config.routeHash)
    || BigInt(config.routeHash) === 0n
    || !HASH_PATTERN.test(config.poolId)
    || BigInt(config.poolId) === 0n
    || !COMMIT_PATTERN.test(config.serviceVersion)
    || !SHA256_PATTERN.test(config.serviceIdentitySha256)
    || /^0+$/.test(config.serviceIdentitySha256)
    || !SHA256_PATTERN.test(config.serviceArtifactSha256)
    || /^0+$/.test(config.serviceArtifactSha256)
  ) return null;
  return { ...config, origin };
}

function parseAmount(value: unknown): bigint | null {
  if (typeof value !== "string" || !/^[1-9][0-9]*$/.test(value)) return null;
  try {
    const parsed = BigInt(value);
    return parsed <= UINT256_MAX ? parsed : null;
  } catch {
    return null;
  }
}

function parseRequest(value: unknown, config: QuoteHandlerConfig): QuoteEngineRequest | null {
  if (!isObject(value)) return null;
  const degraded = value.degradedPoolExit === true;
  const expected = [
    "schemaVersion",
    "chainId",
    "account",
    "action",
    "amountIn",
    "genesisState",
    "degradedPoolExit",
    ...(degraded ? [] : ["routeHash"]),
    "poolId",
    "serviceVersion",
    "serviceIdentitySha256",
    "serviceArtifactSha256",
  ];
  if (!hasExactKeys(value, expected)) return null;
  const raw = value as unknown as RawQuoteRequest;
  const amountIn = parseAmount(raw.amountIn);
  if (
    raw.schemaVersion !== 1
    || raw.chainId !== config.chainId
    || typeof raw.account !== "string"
    || !ADDRESS_PATTERN.test(raw.account)
    || raw.account.toLowerCase() === ZERO_ADDRESS
    || (raw.action !== "buy" && raw.action !== "sellToETH")
    || amountIn === null
    || typeof raw.degradedPoolExit !== "boolean"
    || typeof raw.poolId !== "string"
    || raw.poolId.toLowerCase() !== config.poolId.toLowerCase()
    || raw.serviceVersion !== config.serviceVersion
    || raw.serviceIdentitySha256 !== config.serviceIdentitySha256
    || raw.serviceArtifactSha256 !== config.serviceArtifactSha256
  ) return null;

  if (degraded) {
    if (raw.action !== "sellToETH" || raw.genesisState !== null || raw.routeHash !== undefined) return null;
  } else {
    if (
      typeof raw.routeHash !== "string"
      || raw.routeHash.toLowerCase() !== config.routeHash.toLowerCase()
      || (raw.genesisState !== 5 && raw.genesisState !== 7)
      || (raw.action === "buy" && raw.genesisState !== 5)
    ) return null;
  }

  return {
    schemaVersion: 1,
    chainId: config.chainId,
    account: raw.account as Address,
    action: raw.action,
    amountIn,
    genesisState: raw.genesisState,
    degradedPoolExit: degraded,
    ...(degraded ? {} : { routeHash: config.routeHash }),
    poolId: config.poolId,
    serviceVersion: config.serviceVersion,
    serviceIdentitySha256: config.serviceIdentitySha256,
    serviceArtifactSha256: config.serviceArtifactSha256,
  };
}

function outputMatchesRequest(output: unknown, request: QuoteEngineRequest): output is Record<string, unknown> {
  if (!isObject(output)) return false;
  const expected = [
    "schemaVersion",
    "chainId",
    "serviceVersion",
    "serviceIdentitySha256",
    "serviceArtifactSha256",
    "action",
    "amountIn",
    ...(request.degradedPoolExit ? [] : ["routeHash"]),
    "poolId",
    "quotedAtMs",
    "blockNumber",
    "blockHash",
    "routes",
    "market",
  ];
  return hasExactKeys(output, expected)
    && output.schemaVersion === 1
    && output.chainId === request.chainId
    && output.serviceVersion === request.serviceVersion
    && output.serviceIdentitySha256 === request.serviceIdentitySha256
    && output.serviceArtifactSha256 === request.serviceArtifactSha256
    && output.action === request.action
    && output.amountIn === request.amountIn.toString()
    && output.poolId === request.poolId
    && (request.degradedPoolExit ? output.routeHash === undefined : output.routeHash === request.routeHash)
    && typeof output.quotedAtMs === "number"
    && Number.isSafeInteger(output.quotedAtMs)
    && output.quotedAtMs >= 0
    && typeof output.blockNumber === "string"
    && /^[1-9][0-9]*$/.test(output.blockNumber)
    && typeof output.blockHash === "string"
    && HASH_PATTERN.test(output.blockHash)
    && !/^0x0{64}$/.test(output.blockHash)
    && Array.isArray(output.routes)
    && (output.market === null || isObject(output.market));
}

export function createQuoteHandler(engine: QuoteEngine | null, suppliedConfig: QuoteHandlerConfig | null) {
  const config = normalizeConfig(suppliedConfig);
  return async function quoteHandler(request: Request): Promise<Response> {
    if (request.method !== "POST") return response(405, "Method not allowed", { allow: "POST" });
    if (!config) return response(503, "Quote service is not configured");

    let requestOrigin: string;
    try {
      requestOrigin = new URL(request.url).origin;
    } catch {
      return response(400, "Invalid request URL");
    }
    const origin = request.headers.get("origin");
    const fetchSite = request.headers.get("sec-fetch-site");
    if (requestOrigin !== config.origin || origin !== config.origin || (fetchSite !== null && fetchSite !== "same-origin")) {
      return response(403, "Same-origin request required");
    }

    const contentType = request.headers.get("content-type")?.split(";", 1)[0].trim().toLowerCase();
    if (contentType !== "application/json") return response(415, "Content-Type must be application/json");
    const contentLength = request.headers.get("content-length");
    if (contentLength !== null) {
      if (!/^[0-9]+$/.test(contentLength)) return response(400, "Invalid Content-Length");
      if (Number(contentLength) > MAX_BODY_BYTES) return response(413, "Request body too large");
    }

    let raw: string;
    try {
      raw = await request.text();
    } catch {
      return response(400, "Unreadable JSON body");
    }
    if (new TextEncoder().encode(raw).byteLength > MAX_BODY_BYTES) return response(413, "Request body too large");
    if (!raw || hasDuplicateKeys(raw)) return response(400, "JSON body must have unique exact fields");

    let parsed: unknown;
    try {
      parsed = JSON.parse(raw);
    } catch {
      return response(400, "Malformed JSON body");
    }
    const quoteRequest = parseRequest(parsed, config);
    if (!quoteRequest) return response(400, "Quote request does not match the verified deployment");
    if (!engine) return response(503, "Quote engine is unavailable");

    try {
      const output = await engine.quote(quoteRequest);
      if (!outputMatchesRequest(output, quoteRequest)) throw new Error("engine identity mismatch");
      return jsonResponse({
        ...output,
        serviceVersion: config.serviceVersion,
        serviceIdentitySha256: config.serviceIdentitySha256,
        serviceArtifactSha256: config.serviceArtifactSha256,
      });
    } catch {
      return response(503, "Quote engine is unavailable");
    }
  };
}

const productionRuntime = createProductionQuoteRuntime(productionEnvironment());

export default createQuoteHandler(
  productionRuntime?.engine ?? null,
  productionRuntime?.handlerConfig ?? null,
);
