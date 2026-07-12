import assert from "node:assert/strict";
import {mkdtemp, rm} from "node:fs/promises";
import {tmpdir} from "node:os";
import {join} from "node:path";
import test from "node:test";

import {getAddress} from "viem";

import {parseRuntimeConfig} from "../src/runtime-config.ts";
import {AtomicRuntimeLedgerStore} from "../src/runtime-ledger-store.ts";
import {DirectRewardRuntimeTasks, type RuntimeConsensusBackend} from "../src/runtime-tasks.ts";
import {readRouteConfigFile} from "../src/route-config.ts";
import type {RouteReader} from "../src/route-guard.ts";
import {MemoryStateStore} from "../src/state-store.ts";
import type {Address, Hex32} from "../src/types.ts";
import type {ViemExecutionBackend} from "../src/viem-execution-backend.ts";
import {FakeChainReader, address, hash, transfer} from "./helpers.ts";

const ROUTES = await readRouteConfigFile(new URL("../config/routes.mainnet.json", import.meta.url));
const METF = getAddress(address(90_001)) as Address;
const OPERATOR = getAddress(address(90_002)) as Address;
const PAYOUT = getAddress(address(90_003)) as Address;
const POOL = getAddress(address(90_004)) as Address;
const HOLDER = getAddress(address(1)) as Address;
const CODE_HASH = `0x${"77".repeat(32)}` as Hex32;

function runtime(stateDirectory?: string) {
  return parseRuntimeConfig({
    REWARD_BOT_METF_TOKEN: METF,
    REWARD_BOT_METF_CREATION_BLOCK: "1",
    REWARD_BOT_OPERATOR_ADDRESS: OPERATOR,
    REWARD_BOT_BATCH_PAYOUT: PAYOUT,
    REWARD_BOT_BATCH_PAYOUT_CODE_HASH: CODE_HASH,
    REWARD_BOT_METF_POOL_ADDRESSES: POOL,
    ...(stateDirectory === undefined ? {} : {REWARD_BOT_STATE_DIRECTORY: stateDirectory}),
  }, ROUTES, "/repo/thememes");
}

function fundingBackend(wethBalance: bigint): RuntimeConsensusBackend {
  return {
    getChainId: () => Promise.resolve(4663n),
    getHeadBlockNumber: () => Promise.resolve(100n),
    getBlock: (blockNumber) => Promise.resolve({
      number: blockNumber,
      hash: hash(blockNumber),
      timestamp: 2_000_000n + blockNumber,
    }),
    getTokenBalance: () => Promise.resolve(wethBalance),
    getNativeBalance: () => Promise.resolve(0n),
    getAllowance: () => Promise.resolve(0n),
    getCodeHash: () => Promise.resolve(CODE_HASH),
    getSuggestedFees: () => Promise.resolve({maxFeePerGas: 1n, maxPriorityFeePerGas: 0n}),
    readBatchExecution: (_payoutContract, _batchId) => Promise.resolve({
      executed: false,
      blockNumber: 68n,
      blockHash: hash(68n),
    }),
  };
}

test("composed runtime scan persists only a dual-RPC-agreed finalized holder cursor", async () => {
  const directory = await mkdtemp(join(tmpdir(), "thememes-runtime-tasks-"));
  try {
    const primary = new FakeChainReader(40n);
    const secondary = new FakeChainReader(40n);
    const mint = transfer({
      token: METF,
      blockNumber: 1n,
      blockHash: hash(1),
      transactionIndex: 0n,
      from: "0x0000000000000000000000000000000000000000",
      to: HOLDER,
      amount: 1_000n,
    });
    primary.logs = [mint];
    secondary.logs = [mint];
    const holderStore = new MemoryStateStore();
    const config = runtime();
    const tasks = new DirectRewardRuntimeTasks({
      config,
      identities: {
        operator: OPERATOR,
        metfToken: METF,
        metfCreationBlock: 1n,
        batchPayout: PAYOUT,
        batchPayoutCodeHash: CODE_HASH,
        snapshotExclusions: config.snapshotExclusions!,
      },
      primaryChain: primary,
      secondaryChain: secondary,
      primaryRoutes: {} as RouteReader,
      secondaryRoutes: {} as RouteReader,
      primaryBackend: {} as ViemExecutionBackend,
      secondaryBackend: {} as RuntimeConsensusBackend,
      holderStore,
      ledgerStore: new AtomicRuntimeLedgerStore(join(directory, "ledger.json")),
    });
    await tasks.scanFinalizedBlocks(new AbortController().signal);
    const state = await holderStore.load();
    assert.equal(state?.cursor.number, 8n);
    assert.equal(state?.cursor.hash, hash(8));
    assert.equal(state?.balances.get(HOLDER), 1_000n);
    assert.equal(state?.snapshotReady, true);

    secondary.totalSupplyOverride = 999n;
    await assert.rejects(tasks.scanFinalizedBlocks(new AbortController().signal), /secondary RPC disagrees/);
  } finally {
    await rm(directory, {recursive: true, force: true});
  }
});

test("a new runtime ledger starts only from a dual-RPC-agreed zero-WETH baseline", async () => {
  const directory = await mkdtemp(join(tmpdir(), "thememes-runtime-funding-"));
  try {
    const config = runtime(directory);
    const makeTasks = (balance: bigint, ledgerName: string) => {
      const primary = fundingBackend(balance);
      const secondary = fundingBackend(balance);
      return new DirectRewardRuntimeTasks({
        config,
        identities: {
          operator: OPERATOR,
          metfToken: METF,
          metfCreationBlock: 1n,
          batchPayout: PAYOUT,
          batchPayoutCodeHash: CODE_HASH,
          snapshotExclusions: config.snapshotExclusions!,
        },
        primaryChain: new FakeChainReader(40n),
        secondaryChain: new FakeChainReader(40n),
        primaryRoutes: {} as RouteReader,
        secondaryRoutes: {} as RouteReader,
        primaryBackend: primary as unknown as ViemExecutionBackend,
        secondaryBackend: secondary,
        holderStore: new MemoryStateStore(),
        ledgerStore: new AtomicRuntimeLedgerStore(join(directory, ledgerName)),
      });
    };

    await assert.rejects(
      makeTasks(1n, "nonzero-ledger.json").runRewardCycle(new AbortController().signal),
      /zero-WETH baseline/,
    );

    const zeroLedger = join(directory, "zero-ledger.json");
    await makeTasks(0n, "zero-ledger.json").runRewardCycle(new AbortController().signal);
    const stored = await new AtomicRuntimeLedgerStore(zeroLedger).load();
    assert.equal(stored?.state.funding.carriedIn, 0n);
    assert.equal(stored?.state.funding.availableWeth, 0n);
    assert.equal(stored?.state.activeCycleId, null);
  } finally {
    await rm(directory, {recursive: true, force: true});
  }
});
