import assert from "node:assert/strict";
import {chmod, mkdtemp, readFile, readdir, rm, writeFile} from "node:fs/promises";
import {tmpdir} from "node:os";
import {join} from "node:path";
import test from "node:test";

import {createFundingLedger, reserveCycleFunding} from "../src/funding-ledger.ts";
import {
  AtomicRuntimeLedgerStore,
  mergeRuntimeRewardDust,
  rewardCarryForTokens,
  validateRuntimeLedgerState,
  type RuntimeLedgerState,
} from "../src/runtime-ledger-store.ts";
import type {Address, Hex32} from "../src/types.ts";

const OPERATOR = "0x1000000000000000000000000000000000000001" as Address;
const WETH = "0x2000000000000000000000000000000000000002" as Address;
const HASH = `0x${"11".repeat(32)}` as Hex32;
const TOKENS = Array.from({length: 10}, (_, index) =>
  `0x${(index + 10).toString(16).padStart(40, "0")}` as Address);

function initial(): RuntimeLedgerState {
  return Object.freeze({
    version: 1,
    activeCycleId: null,
    lastCompletedCycleId: null,
    rewardDust: Object.freeze([]),
    funding: createFundingLedger({
      chainId: 4663n,
      fundingToken: WETH,
      operator: OPERATOR,
      baseline: {blockNumber: 100n, blockHash: HASH, balance: 10_000n},
      carriedIn: 10_000n,
    }),
  });
}

test("runtime ledger persists private canonical state plus no-clobber content history", async () => {
  const directory = await mkdtemp(join(tmpdir(), "thememes-runtime-ledger-"));
  try {
    const path = join(directory, "runtime-ledger.json");
    const store = new AtomicRuntimeLedgerStore(path);
    const firstHash = await store.save(initial());
    const loaded = await store.load();
    assert.equal(loaded?.contentHash, firstHash);
    assert.deepEqual(loaded?.state, initial());
    const mode = (await import("node:fs/promises")).stat(path).then((metadata) => metadata.mode & 0o777);
    assert.equal(await mode, 0o600);

    const reserved = reserveCycleFunding(loaded!.state.funding, {
      cycleId: 1n,
      tokens: TOKENS,
      minCycleWeth: 1_000n,
      maxCycleWeth: 10_000n,
      maxPerLegWeth: 1_000n,
    });
    const active = Object.freeze({...loaded!.state, activeCycleId: 1n, funding: reserved.state});
    const secondHash = await store.save(active);
    assert.notEqual(firstHash, secondHash);
    const history = await readdir(join(directory, "ledger-history"));
    assert.deepEqual(history.sort(), [`${firstHash.slice(2)}.json`, `${secondHash.slice(2)}.json`].sort());
    assert.deepEqual((await store.load())?.state, active);
  } finally {
    await rm(directory, {recursive: true, force: true});
  }
});

test("token-set rotation preserves removed dust and restores it when the token returns", () => {
  const removed = TOKENS[0]!;
  const retained = TOKENS[1]!;
  const replacement = "0x00000000000000000000000000000000000000ff" as Address;
  const first = mergeRuntimeRewardDust([], TOKENS.map((token, index) => ({
    token,
    amount: index === 0 ? 7n : index === 1 ? 3n : 0n,
  })));
  const rotatedSet = [...TOKENS.slice(1), replacement];
  const rotated = mergeRuntimeRewardDust(first, rotatedSet.map((token) => ({
    token,
    amount: token === retained ? 2n : token === replacement ? 5n : 0n,
  })));
  assert.deepEqual(rotated, [
    {token: removed, amount: 7n},
    {token: retained, amount: 2n},
    {token: replacement, amount: 5n},
  ]);

  const activeTokens = [removed, ...TOKENS.slice(1)];
  const carry = rewardCarryForTokens(rotated, activeTokens);
  assert.equal(carry.find((entry) => entry.token === removed)?.amount, 7n);
  assert.equal(carry.find((entry) => entry.token === retained)?.amount, 2n);
  assert.equal(carry.filter((entry) => entry.amount === 0n).length, 8);

  assert.throws(
    () => validateRuntimeLedgerState({...initial(), rewardDust: [
      {token: removed, amount: 1n},
      {token: removed, amount: 2n},
    ]}),
    /duplicate token/,
  );
});

test("runtime ledger rejects tampering, public permissions and pointer/reservation mismatch", async () => {
  const directory = await mkdtemp(join(tmpdir(), "thememes-runtime-ledger-negative-"));
  try {
    const path = join(directory, "runtime-ledger.json");
    const store = new AtomicRuntimeLedgerStore(path);
    await store.save(initial());
    const body = await readFile(path, "utf8");
    await writeFile(path, body.replace("10000", "10001"), "utf8");
    await assert.rejects(store.load(), /content hash mismatch/);

    await store.save(initial());
    await chmod(path, 0o644);
    await assert.rejects(store.load(), /private regular file/);

    const reserved = reserveCycleFunding(initial().funding, {
      cycleId: 1n,
      tokens: TOKENS,
      minCycleWeth: 1_000n,
      maxCycleWeth: 10_000n,
      maxPerLegWeth: 1_000n,
    });
    assert.throws(
      () => validateRuntimeLedgerState({...initial(), activeCycleId: 2n, funding: reserved.state}),
      /active funding reservation/,
    );
  } finally {
    await rm(directory, {recursive: true, force: true});
  }
});
