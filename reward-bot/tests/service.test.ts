import assert from "node:assert/strict";
import test from "node:test";

import {
  RetryableRuntimeError,
  RewardBotService,
  RpcConsensusMismatchError,
  requireDualRpcConsensus,
  type CriticalRpcReader,
  type CriticalRpcState,
} from "../src/service.ts";
import type {Address, Hex32} from "../src/types.ts";

const TOKEN = "0x1000000000000000000000000000000000000001" as Address;
const POOL = "0x2000000000000000000000000000000000000002" as Address;
const BLOCK_HASH = `0x${"11".repeat(32)}` as Hex32;
const CODE_HASH = `0x${"22".repeat(32)}` as Hex32;
const STATE_HASH = `0x${"33".repeat(32)}` as Hex32;

function delay(milliseconds: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, milliseconds));
}

async function waitFor(predicate: () => boolean, timeoutMs = 1_000): Promise<void> {
  const started = Date.now();
  while (!predicate()) {
    if (Date.now() - started > timeoutMs) throw new Error("test condition timed out");
    await delay(1);
  }
}

test("each schedule is non-overlapping while holder scans continue during a long reward cycle", async () => {
  let scanCount = 0;
  let scanActive = 0;
  let maximumScanActive = 0;
  let cycleCount = 0;
  let cycleActive = 0;
  let maximumCycleActive = 0;
  let releaseCycle!: () => void;
  const cycleGate = new Promise<void>((resolve) => {
    releaseCycle = resolve;
  });

  const service = new RewardBotService({
    async scanFinalizedBlocks() {
      scanActive += 1;
      maximumScanActive = Math.max(maximumScanActive, scanActive);
      scanCount += 1;
      await delay(1);
      scanActive -= 1;
    },
    async runRewardCycle() {
      cycleActive += 1;
      maximumCycleActive = Math.max(maximumCycleActive, cycleActive);
      cycleCount += 1;
      await cycleGate;
      cycleActive -= 1;
    },
  }, {
    holderPollIntervalMs: 2,
    cycleIntervalMs: 5,
    maximumAttemptsPerRun: 1,
    initialRetryDelayMs: 1,
    maximumRetryDelayMs: 1,
  });

  const running = service.run();
  await waitFor(() => cycleCount === 1);
  const scansAtCycleStart = scanCount;
  await waitFor(() => scanCount >= scansAtCycleStart + 3);
  assert.equal(cycleCount, 1, "a second reward cycle must not overlap the first");
  assert.equal(maximumScanActive, 1);
  assert.equal(maximumCycleActive, 1);
  assert.equal(service.health.rewardCycleRunning, true);
  assert.equal(service.health.holderScan.successes >= 3, true);

  releaseCycle();
  await service.stop();
  await running;
  assert.equal(service.health.status, "stopped");
});

test("only explicit network-like failures receive bounded immediate retries", async () => {
  let retryableAttempts = 0;
  const retryEvents: {status: string}[] = [];
  const retrying = new RewardBotService({
    scanFinalizedBlocks() {
      retryableAttempts += 1;
      if (retryableAttempts < 3) throw new RetryableRuntimeError("provider timeout");
      return Promise.resolve();
    },
    runRewardCycle: () => Promise.resolve(),
  }, {
    holderPollIntervalMs: 1_000,
    cycleIntervalMs: 1_000,
    maximumAttemptsPerRun: 3,
    initialRetryDelayMs: 1,
    maximumRetryDelayMs: 2,
    onEvent: (event) => retryEvents.push(event),
  });
  const retryingRun = retrying.run();
  await waitFor(() => retrying.health.holderScan.successes === 1);
  assert.equal(retrying.health.holderScan.attempts, 3);
  assert.equal(retrying.health.holderScan.retries, 2);
  assert.deepEqual(retryEvents.map((event) => event.status), ["retrying", "retrying", "recovered"]);
  await retrying.stop();
  await retryingRun;

  const rawSecret = `0x${"ab".repeat(32)}`;
  const providerSecret = "https://rpc.provider.example/v2/private-token?key=also-private";
  let deterministicAttempts = 0;
  const runtimeEvents: {status: string; message: string}[] = [];
  const deterministic = new RewardBotService({
    scanFinalizedBlocks() {
      deterministicAttempts += 1;
      throw new Error(`invalid signed intent ${rawSecret} from ${providerSecret}`);
    },
    runRewardCycle: () => Promise.resolve(),
  }, {
    holderPollIntervalMs: 1_000,
    cycleIntervalMs: 1_000,
    maximumAttemptsPerRun: 3,
    initialRetryDelayMs: 1,
    maximumRetryDelayMs: 2,
    onEvent: (event) => runtimeEvents.push(event),
  });
  const deterministicRun = deterministic.run();
  await waitFor(() => deterministic.health.holderScan.failedRuns === 1);
  assert.equal(deterministicAttempts, 1);
  assert.equal(deterministic.health.holderScan.retries, 0);
  assert.equal(deterministic.health.holderScan.lastError?.includes(rawSecret), false);
  assert.equal(deterministic.health.holderScan.lastError?.includes(providerSecret), false);
  assert.equal(deterministic.health.holderScan.lastError?.includes("also-private"), false);
  assert.match(deterministic.health.holderScan.lastError ?? "", /REDACTED/);
  assert.deepEqual(runtimeEvents.map((event) => event.status), ["failed"]);
  assert.equal(runtimeEvents[0]!.message.includes(rawSecret), false);
  assert.equal(runtimeEvents[0]!.message.includes("also-private"), false);
  await deterministic.stop();
  await deterministicRun;
});

function state(overrides: Partial<CriticalRpcState> = {}): CriticalRpcState {
  return {
    chainId: 4663,
    finalizedBlockNumber: 100n,
    finalizedBlockHash: BLOCK_HASH,
    operatorBalances: [{token: TOKEN, balance: 500n}],
    codeHashes: [{target: TOKEN, codeHash: CODE_HASH}],
    poolStateHashes: [{pool: POOL, stateHash: STATE_HASH}],
    ...overrides,
  };
}

function reader(value: CriticalRpcState): CriticalRpcReader {
  return {readCriticalState: () => Promise.resolve(value)};
}

test("dual RPC consensus accepts exact critical state and pauses on lag or state disagreement", async () => {
  const signal = new AbortController().signal;
  const agreed = await requireDualRpcConsensus(reader(state()), reader(state()), signal);
  assert.equal(agreed.finalizedBlockNumber, 100n);

  await assert.rejects(
    () => requireDualRpcConsensus(reader(state()), reader(state({finalizedBlockNumber: 99n})), signal),
    RpcConsensusMismatchError,
  );
  await assert.rejects(
    () => requireDualRpcConsensus(
      reader(state()),
      reader(state({operatorBalances: [{token: TOKEN, balance: 499n}]})),
      signal,
    ),
    /disagree/,
  );
  await assert.rejects(
    () => requireDualRpcConsensus(reader(state()), reader(state({chainId: 1})), signal),
    /chain identity/,
  );
});
