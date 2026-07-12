import assert from "node:assert/strict";
import {mkdtemp, stat} from "node:fs/promises";
import {tmpdir} from "node:os";
import {join} from "node:path";
import {test} from "node:test";
import {keccak256} from "viem";

import {
  AtomicCycleJournalStore,
  createCycleJournal,
  determineRecovery,
  recordFinalizedReceipt,
  recordTransactionIntent,
  recordTransactionSubmitted,
  MemoryCycleJournalStore,
} from "../src/cycle-journal.ts";
import type {TransactionIntent, TransactionReceiptRecord} from "../src/cycle-journal.ts";
import {JournaledLiveExecutor} from "../src/executor.ts";
import type {ExecutionPolicy, LiveExecutionBackend, UnsignedTransactionPlan} from "../src/executor.ts";
import {address, hash} from "./helpers.ts";

function intent(id = "approve:0"): TransactionIntent {
  return {
    id,
    kind: "approve",
    chainId: 4663n,
    cycleId: 12n,
    sequence: 0,
    from: address(1),
    to: address(2),
    nonce: 7n,
    value: 0n,
    data: "0x095ea7b3",
    gasLimit: 100_000n,
    maxFeePerGas: 20n,
    maxPriorityFeePerGas: 1n,
    quoteBlockHash: hash(699),
    deadline: 2_000n,
    createdAt: "2026-07-12T12:00:00.000Z",
  };
}

function receipt(transactionHash = hash(999), blockHash = hash(700)): TransactionReceiptRecord {
  return {transactionHash, blockNumber: 700n, blockHash, success: true, gasUsed: 50_000n};
}

test("journal enforces intent -> submitted hash -> finalized receipt", () => {
  let state = createCycleJournal(4663n, 12n);
  state = recordTransactionIntent(state, intent());
  assert.equal(state.transactions[0]!.status, "intent");
  assert.throws(() => recordFinalizedReceipt(state, "approve:0", receipt()), /must be submitted/);
  state = recordTransactionSubmitted(state, "approve:0", hash(999), "0x02aa");
  assert.equal(state.transactions[0]!.status, "submitted");
  state = recordFinalizedReceipt(state, "approve:0", receipt());
  assert.equal(state.transactions[0]!.status, "finalized");
  assert.throws(() => recordTransactionSubmitted(state, "approve:0", hash(1), "0x02bb"), /already exists|cannot be submitted/);
});

function executionPolicy(): ExecutionPolicy {
  return {
    chainId: 4663n,
    sender: address(1),
    maxGasLimit: 1_000_000n,
    maxNativeValue: 1_000n,
    maxFeePerGas: 100n,
    maxPriorityFeePerGas: 10n,
    maxExactBroadcastAttempts: 2,
    allowedCalls: [{target: address(2), selectors: ["0x095ea7b3", "0x04837eb3"]}],
  };
}

function transactionPlan(id = "approve:live"): UnsignedTransactionPlan {
  return {
    id,
    kind: "approve",
    chainId: 4663n,
    cycleId: 12n,
    sequence: 0,
    from: address(1),
    to: address(2),
    nonce: 7n,
    value: 0n,
    data: "0x095ea7b3",
    gasLimit: 100_000n,
    maxFeePerGas: 20n,
    maxPriorityFeePerGas: 1n,
    deadline: 2_000n,
  };
}

class FakeLiveBackend implements LiveExecutionBackend {
  readonly raw = "0x02aa" as const;
  declaredHash = keccak256(this.raw);
  observation: Awaited<ReturnType<LiveExecutionBackend["getTransactionObservation"]>> = {status: "not-found"};
  broadcastCount = 0;
  failBroadcast = false;
  batchExecuted = false;

  simulate() { return Promise.resolve({success: true, gasUsed: 50_000n}); }
  isBatchExecuted() { return Promise.resolve(false); }
  getPendingNonce() { return Promise.resolve(7n); }
  prepareTransaction() { return Promise.resolve({transactionHash: this.declaredHash, rawTransaction: this.raw}); }
  broadcastRawTransaction(raw: `0x${string}`) {
    this.broadcastCount += 1;
    if (this.failBroadcast) {
      this.failBroadcast = false;
      return Promise.reject(new Error("crash after prepared bytes were persisted"));
    }
    return Promise.resolve(keccak256(raw));
  }
  getTransactionObservation() { return Promise.resolve(this.observation); }
  getCanonicalBlockHash(blockNumber: bigint) { return Promise.resolve(hash(blockNumber)); }
  getCurrentTimestamp() { return Promise.resolve(1_000n); }
  readBatchExecution() {
    return Promise.resolve({executed: this.batchExecuted, blockNumber: 800n, blockHash: hash(800)});
  }
}

test("live executor persists exact signed bytes before broadcast and only rebroadcasts those bytes", async () => {
  const store = new MemoryCycleJournalStore();
  await store.save(createCycleJournal(4663n, 12n));
  const backend = new FakeLiveBackend();
  backend.failBroadcast = true;
  const executor = new JournaledLiveExecutor(backend, executionPolicy(), store, () => "2026-07-12T12:00:00.000Z");
  await assert.rejects(executor.submitNew(transactionPlan()), /crash after prepared/);
  const crashed = await store.load();
  assert.equal(crashed!.transactions[0]!.status, "submitted");
  if (crashed!.transactions[0]!.status === "submitted") {
    assert.equal(crashed!.transactions[0]!.rawTransaction, backend.raw);
    assert.equal(crashed!.transactions[0]!.broadcastAttempts, 1);
  }
  const decision = await executor.recover("approve:live");
  assert.equal(decision.action, "wait");
  assert.equal(backend.broadcastCount, 2);
  const recovered = await store.load();
  if (recovered!.transactions[0]!.status === "submitted") {
    assert.equal(recovered!.transactions[0]!.broadcastAttempts, 2);
    assert.equal(recovered!.transactions[0]!.rawTransaction, backend.raw);
  }
  const exhausted = await executor.recover("approve:live");
  assert.equal(exhausted.action, "halt");
  assert.match(exhausted.reason, /attempts are exhausted/);
});

test("executor independently rejects a prepared raw/hash mismatch before persistence or broadcast", async () => {
  const store = new MemoryCycleJournalStore();
  await store.save(createCycleJournal(4663n, 12n));
  const backend = new FakeLiveBackend();
  backend.declaredHash = hash(123);
  const executor = new JournaledLiveExecutor(backend, executionPolicy(), store);
  await assert.rejects(executor.submitNew(transactionPlan()), /keccak does not match/);
  assert.equal(backend.broadcastCount, 0);
  assert.equal((await store.load())!.transactions[0]!.status, "intent");
});

test("missing push hash checks persisted batchId before any exact raw rebroadcast", async () => {
  const store = new MemoryCycleJournalStore();
  await store.save(createCycleJournal(4663n, 12n));
  const backend = new FakeLiveBackend();
  backend.failBroadcast = true;
  const batchId = hash(55);
  const plan: UnsignedTransactionPlan = {
    ...transactionPlan("push:0"),
    kind: "push-batch",
    data: "0x04837eb3",
    batchId,
    replay: {
      payoutContract: address(2), sender: address(1), cycleId: 12n, token: address(3),
      recipients: [address(4)], amounts: [1n],
    },
  };
  const executor = new JournaledLiveExecutor(backend, executionPolicy(), store);
  await assert.rejects(executor.submitNew(plan), /crash after prepared/);
  backend.batchExecuted = true;
  const decision = await executor.recover("push:0");
  assert.equal(decision.action, "done");
  assert.match(decision.reason, /executed/);
  assert.equal(backend.broadcastCount, 1);
});

test("atomic journal persists crash points in a private file", async () => {
  const directory = await mkdtemp(join(tmpdir(), "metf-journal-"));
  const path = join(directory, "cycle-12.json");
  const store = new AtomicCycleJournalStore(path);
  let state = recordTransactionIntent(createCycleJournal(4663n, 12n), intent());
  await store.save(state);
  assert.equal((await stat(path)).mode & 0o077, 0);
  assert.equal((await store.load())!.transactions[0]!.status, "intent");

  state = recordTransactionSubmitted(state, "approve:0", hash(999), "0x02aa");
  await store.save(state);
  const restarted = await store.load();
  assert(restarted !== null);
  assert.equal(restarted.transactions[0]!.status, "submitted");
  assert.equal(restarted.transactions[0]!.txHash, hash(999));
});

test("recovery never blind-resends pending/not-found hashes and halts on receipt reorg", () => {
  const base = recordTransactionIntent(createCycleJournal(4663n, 12n), intent());
  assert.equal(determineRecovery(base.transactions[0]!, {status: "not-queried"}).action, "submit-after-revalidation");
  const submitted = recordTransactionSubmitted(base, "approve:0", hash(999), "0x02aa").transactions[0]!;
  assert.equal(determineRecovery(submitted, {status: "pending"}).action, "wait");
  assert.equal(determineRecovery(submitted, {status: "not-found"}).action, "rebroadcast-exact");
  assert.equal(determineRecovery(submitted, {status: "finalized", receipt: receipt()}).action, "persist-finalized");

  const finalized = recordFinalizedReceipt(
    recordTransactionSubmitted(base, "approve:0", hash(999), "0x02aa"),
    "approve:0",
    receipt(),
  ).transactions[0]!;
  assert.equal(determineRecovery(finalized, {status: "canonical-block", blockHash: hash(700)}).action, "done");
  const reorg = determineRecovery(finalized, {status: "canonical-block", blockHash: hash(700, 1)});
  assert.equal(reorg.action, "halt");
  assert.match(reorg.reason, /reorg/);
});
