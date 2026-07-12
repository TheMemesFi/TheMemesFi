import assert from "node:assert/strict";
import {mkdtemp, readdir, stat, writeFile} from "node:fs/promises";
import {tmpdir} from "node:os";
import {join} from "node:path";
import {test} from "node:test";

import {AtomicFileStateStore} from "../src/index.ts";
import type {HolderState} from "../src/index.ts";
import {TOKEN, address, hash} from "./helpers.ts";

function exampleState(block = 10n): HolderState {
  return {
    version: 1,
    chainId: 4663n,
    token: TOKEN,
    creationBlock: 1n,
    cursor: {number: block, hash: hash(block)},
    trackedSupply: 10n,
    balances: new Map([[address(1), 3n], [address(2), 7n]]),
    snapshotReady: true,
  };
}

test("atomic state survives restart with restrictive permissions and no temporary residue", async () => {
  const directory = await mkdtemp(join(tmpdir(), "metf-holder-state-"));
  const path = join(directory, "holders.json");
  const first = new AtomicFileStateStore(path);
  await first.save(exampleState());
  const restarted = new AtomicFileStateStore(path);
  const loaded = await restarted.load();
  assert.deepEqual(loaded?.cursor, exampleState().cursor);
  assert.deepEqual([...loaded!.balances], [...exampleState().balances]);
  assert.equal((await stat(path)).mode & 0o777, 0o600);
  assert.deepEqual(await readdir(directory), ["holders.json"]);

  await restarted.save(exampleState(11n));
  assert.equal((await restarted.load())?.cursor.number, 11n);
  assert.deepEqual(await readdir(directory), ["holders.json"]);
});

test("corrupt or unreconciled persisted state fails closed", async () => {
  const directory = await mkdtemp(join(tmpdir(), "metf-holder-corrupt-"));
  const path = join(directory, "holders.json");
  const store = new AtomicFileStateStore(path);
  await writeFile(path, "not-json", "utf8");
  await assert.rejects(store.load(), /not valid JSON/);
  await writeFile(path, JSON.stringify({
    version: 1,
    chainId: "4663",
    token: TOKEN,
    creationBlock: "1",
    cursor: {number: "2", hash: hash(2)},
    trackedSupply: "10",
    snapshotReady: true,
    balances: [{account: address(1), balance: "9"}],
  }), "utf8");
  await assert.rejects(store.load(), /do not reconcile/);
});
