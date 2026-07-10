import { describe, expect, it } from "vitest";
import type { Address, Hex } from "viem";

import { parseQuoteDeploymentCandidate } from "../src/config";
import { createAttestationQuoteEngine } from "../server/bootstrap";
import type { QuoteBundleJson, QuoteEngineRequest } from "../server/quote-engine";

const environment = (globalThis as typeof globalThis & {
  process?: { env?: Record<string, string | undefined> };
}).process?.env ?? {};
const enabled = environment.METF_LIVE_QUOTE_ATTESTATION === "1";

interface ProbeInput {
  request: Record<string, unknown>;
  response: QuoteBundleJson;
  observedBlock: { number: number; hash: Hex; timestamp: number };
}

function quoteRequest(value: Record<string, unknown>): QuoteEngineRequest {
  return {
    ...value,
    account: value.account as Address,
    amountIn: BigInt(value.amountIn as string),
  } as QuoteEngineRequest;
}

describe.skipIf(!enabled)("live quote output attestation", () => {
  it("recomputes all three random endpoint quotes against the independent pinned RPC", async () => {
    const rawManifest = environment.METF_LIVE_QUOTE_MANIFEST_JSON;
    const rpcUrl = environment.METF_ATTESTATION_RPC_URL;
    expect(rawManifest).toBeTruthy();
    expect(rpcUrl).toMatch(/^https:\/\//);
    const manifest = JSON.parse(rawManifest as string) as {
      candidate: unknown;
      probes: Record<string, ProbeInput>;
    };
    const receipt = parseQuoteDeploymentCandidate(manifest.candidate);
    const modes = ["finalizedBuy", "recoverySell", "degradedSell"] as const;
    await Promise.all(modes.map(async (mode) => {
      const probe = manifest.probes[mode];
      expect(probe).toBeTruthy();
      const engine = createAttestationQuoteEngine(receipt, rpcUrl as string, {
        blockNumber: BigInt(probe.observedBlock.number),
        blockHash: probe.observedBlock.hash,
        timestampMs: probe.observedBlock.timestamp * 1_000,
      });
      const locallyRecomputed = await engine.quote(quoteRequest(probe.request));
      expect(probe.response).toEqual(locallyRecomputed);
    }));
    console.log("LIVE_QUOTE_ATTESTATION_PASS");
  }, 15_000);
});
