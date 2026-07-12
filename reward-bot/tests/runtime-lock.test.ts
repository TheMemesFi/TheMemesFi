import assert from "node:assert/strict";
import {mkdtemp, readFile, rm, writeFile} from "node:fs/promises";
import {tmpdir} from "node:os";
import {join} from "node:path";
import test from "node:test";

import {acquireRuntimeLock} from "../src/runtime-lock.ts";

test("runtime lock prevents two bot processes and releases only its own token", async () => {
  const directory = await mkdtemp(join(tmpdir(), "thememes-runtime-lock-"));
  try {
    const lock = await acquireRuntimeLock(directory);
    await assert.rejects(acquireRuntimeLock(directory), /already running/);
    const original = await readFile(lock.path, "utf8");
    await writeFile(lock.path, original.replace(/"token":"[^"]+"/, '"token":"changed"'), "utf8");
    await assert.rejects(lock.release(), /ownership changed/);
  } finally {
    await rm(directory, {recursive: true, force: true});
  }
});

test("runtime lock archives a stale pid record before acquiring", async () => {
  const directory = await mkdtemp(join(tmpdir(), "thememes-runtime-lock-stale-"));
  try {
    await writeFile(
      join(directory, ".runtime.lock"),
      `${JSON.stringify({pid: 2_147_483_647, token: "stale-token", startedAt: new Date(0).toISOString()})}\n`,
      {mode: 0o600},
    );
    const lock = await acquireRuntimeLock(directory);
    assert.match(await readFile(lock.path, "utf8"), new RegExp(`"pid":${process.pid}`));
    await lock.release();
  } finally {
    await rm(directory, {recursive: true, force: true});
  }
});
