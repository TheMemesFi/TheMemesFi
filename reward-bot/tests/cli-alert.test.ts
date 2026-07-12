import assert from "node:assert/strict";
import test from "node:test";

import {RuntimeAlertSink} from "../src/alert-sink.ts";
import {runRewardBotCli} from "../src/cli.ts";

test("a configured alert channel is probed before runtime work starts", async () => {
  const originalFetch = globalThis.fetch;
  const controller = new AbortController();
  const requests: Array<{url: string; init: RequestInit}> = [];
  let scanAttempts = 0;
  globalThis.fetch = (input, init = {}) => {
    requests.push({url: String(input), init});
    controller.abort(new Error("probe observed"));
    return Promise.resolve(new Response(null, {status: 204}));
  };

  const fallback = setTimeout(() => controller.abort(new Error("test timeout")), 100);
  try {
    await runRewardBotCli({
      createRuntimeTasks: () => Promise.resolve({
        scanFinalizedBlocks: () => { scanAttempts += 1; return Promise.resolve(); },
        runRewardCycle: () => Promise.resolve(),
      }),
    }, {
      REWARD_BOT_MODE: "dry-run",
      REWARD_BOT_ALERT_WEBHOOK_URL: "https://alerts.example/hooks/thememes-runtime",
    }, controller.signal);
  } finally {
    clearTimeout(fallback);
    globalThis.fetch = originalFetch;
  }

  assert.equal(requests.length, 1);
  assert.equal(scanAttempts, 0);
  const body = JSON.parse(String(requests[0]!.init.body)) as Record<string, unknown>;
  assert.equal(body.task, "runtime");
  assert.equal(body.status, "starting");
});

test("runtime failures are delivered as redacted bounded webhook alerts", async () => {
  const originalFetch = globalThis.fetch;
  const requests: Array<{url: string; init: RequestInit}> = [];
  const controller = new AbortController();
  const signerSecret = `0x${"ab".repeat(32)}`;
  const rpcSecret = "https://rpc.provider.example/v2/private-token?key=also-private";

  globalThis.fetch = (input, init = {}) => {
    requests.push({url: String(input), init});
    if (requests.length === 2) controller.abort(new Error("alert observed"));
    return Promise.resolve(new Response(null, {status: 204}));
  };

  const fallback = setTimeout(() => controller.abort(new Error("test timeout")), 100);
  try {
    await runRewardBotCli({
      createRuntimeTasks: () => Promise.resolve({
        scanFinalizedBlocks: () => Promise.reject(
          new Error(`route drift ${signerSecret} from ${rpcSecret}`),
        ),
        runRewardCycle: () => Promise.resolve(),
      }),
    }, {
      REWARD_BOT_MODE: "dry-run",
      REWARD_BOT_ALERT_WEBHOOK_URL: "https://alerts.example/hooks/thememes-runtime",
    }, controller.signal);
  } finally {
    clearTimeout(fallback);
    globalThis.fetch = originalFetch;
  }

  assert.equal(requests.length, 2);
  assert.equal(requests[1]!.url, "https://alerts.example/hooks/thememes-runtime");
  assert.equal(requests[1]!.init.method, "POST");
  assert.equal(requests[1]!.init.redirect, "error");
  const body = JSON.parse(String(requests[1]!.init.body)) as Record<string, unknown>;
  assert.equal(body.schema, "thememes.runtime-alert.v1");
  assert.equal(body.chainId, 4663);
  assert.equal(body.task, "holder-scan");
  assert.equal(body.status, "failed");
  assert.equal(String(body.message).includes(signerSecret), false);
  assert.equal(String(body.message).includes("also-private"), false);
  assert.match(String(body.message), /REDACTED/);
});

test("startup composition failures are redacted and delivered before exit", async () => {
  const originalFetch = globalThis.fetch;
  const requests: Array<{url: string; init: RequestInit}> = [];
  const secret = `0x${"cd".repeat(32)}`;
  globalThis.fetch = (input, init = {}) => {
    requests.push({url: String(input), init});
    return Promise.resolve(new Response(null, {status: 204}));
  };

  try {
    await assert.rejects(runRewardBotCli({
      createRuntimeTasks: () => Promise.reject(new Error(`startup failed with ${secret}`)),
    }, {
      REWARD_BOT_MODE: "dry-run",
      REWARD_BOT_ALERT_WEBHOOK_URL: "https://alerts.example/hooks/thememes-runtime",
    }), /startup failed/);
  } finally {
    globalThis.fetch = originalFetch;
  }

  assert.equal(requests.length, 2);
  const body = JSON.parse(String(requests[1]!.init.body)) as Record<string, unknown>;
  assert.equal(body.task, "runtime");
  assert.equal(body.status, "failed");
  assert.equal(String(body.message).includes(secret), false);
  assert.match(String(body.message), /REDACTED/);
});

test("an unavailable alert channel stops the runtime fail-closed", async () => {
  const originalFetch = globalThis.fetch;
  const controller = new AbortController();
  const logs: string[] = [];
  globalThis.fetch = () => Promise.resolve(new Response(null, {status: 503}));

  const running = runRewardBotCli({
    createRuntimeTasks: () => Promise.resolve({
      scanFinalizedBlocks: () => Promise.reject(new Error("deterministic route drift")),
      runRewardCycle: () => Promise.resolve(),
    }),
    log: (message) => logs.push(message),
  }, {
    REWARD_BOT_MODE: "dry-run",
    REWARD_BOT_ALERT_WEBHOOK_URL: "https://alerts.example/hooks/thememes-runtime?token=private-webhook-token",
  }, controller.signal);

  try {
    const stoppedByAlert = await Promise.race([
      running.then(() => true),
      new Promise<false>((resolve) => setTimeout(() => resolve(false), 100)),
    ]);
    if (!stoppedByAlert) controller.abort(new Error("test cleanup"));
    await running;
    assert.equal(stoppedByAlert, true);
    assert(logs.includes("runtime alert delivery failed; live operations stopped"));
    assert.equal(logs.some((message) => message.includes("alerts.example")), false);
    assert.equal(logs.some((message) => message.includes("private-webhook-token")), false);
  } finally {
    controller.abort();
    globalThis.fetch = originalFetch;
  }
});

test("the alert queue is bounded and overflow triggers one fail-closed signal", async () => {
  const originalFetch = globalThis.fetch;
  const releases: Array<() => void> = [];
  let requests = 0;
  let failures = 0;
  const logs: string[] = [];
  globalThis.fetch = () => {
    requests += 1;
    return new Promise<Response>((resolve) => {
      releases.push(() => resolve(new Response(null, {status: 204})));
    });
  };

  const sink = new RuntimeAlertSink(
    "https://alerts.example/hooks/thememes-runtime",
    4663,
    (message) => logs.push(message),
    () => { failures += 1; },
  );
  try {
    for (let index = 0; index < 33; index += 1) {
      sink.emit({task: "holder-scan", status: "failed", attempt: 1, message: `failure ${index}`});
    }
    assert.equal(requests, 32);
    assert.equal(failures, 1);
    assert.deepEqual(logs, ["runtime alert delivery queue is full; live operations stopped"]);
    for (const release of releases) release();
    await sink.close();
  } finally {
    globalThis.fetch = originalFetch;
  }
});
