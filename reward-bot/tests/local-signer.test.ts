import assert from "node:assert/strict";
import {chmod, mkdir, mkdtemp, rm, symlink, writeFile} from "node:fs/promises";
import {tmpdir} from "node:os";
import {join} from "node:path";
import test from "node:test";

import {encodeFunctionData, getAddress, keccak256, parseAbi, type Hex} from "viem";
import {privateKeyToAccount} from "viem/accounts";

import {
  loadGuardedLocalSigner,
  type RawTransactionBroadcaster,
} from "../src/local-signer.ts";
import {
  LIVE_MAINNET_ACK,
  parseRuntimeConfig,
  type RuntimeTransactionRequest,
} from "../src/runtime-config.ts";
import {readRouteConfigFile} from "../src/route-config.ts";
import type {Address, Hex32} from "../src/types.ts";

const APPROVE_ABI = parseAbi(["function approve(address spender, uint256 amount) returns (bool)"]);
const PRIVATE_KEY = `0x${"0".repeat(63)}1` as Hex;
const ACCOUNT = privateKeyToAccount(PRIVATE_KEY);
const OPERATOR = getAddress(ACCOUNT.address) as Address;
const METF = getAddress("0x2000000000000000000000000000000000000002") as Address;
const PAYOUT = getAddress("0x3000000000000000000000000000000000000003") as Address;
const POOL = getAddress("0x5000000000000000000000000000000000000005") as Address;
const CODE_HASH = `0x${"12".repeat(32)}` as Hex32;
const routeConfig = await readRouteConfigFile(new URL("../config/routes.mainnet.json", import.meta.url));

async function fixture(mode = 0o600, contents = PRIVATE_KEY): Promise<{
  root: string;
  repository: string;
  secret: string;
}> {
  const root = await mkdtemp(join(tmpdir(), "thememes-signer-test-"));
  const repository = join(root, "repository");
  const secrets = join(root, "secrets");
  await mkdir(repository);
  await mkdir(secrets);
  const secret = join(secrets, "operator.key");
  await writeFile(secret, contents, {encoding: "ascii", mode});
  await chmod(secret, mode);
  return {root, repository, secret};
}

function runtime(secret: string) {
  return parseRuntimeConfig({
    REWARD_BOT_MODE: "live",
    REWARD_BOT_LIVE_ACK: LIVE_MAINNET_ACK,
    REWARD_BOT_PRIMARY_RPC_URL: "https://provider-one.example/rpc",
    REWARD_BOT_SECONDARY_RPC_URL: "https://provider-two.example/rpc",
    REWARD_BOT_OPERATOR_ADDRESS: OPERATOR,
    REWARD_BOT_METF_TOKEN: METF,
    REWARD_BOT_METF_CREATION_BLOCK: "100",
    REWARD_BOT_BATCH_PAYOUT: PAYOUT,
    REWARD_BOT_BATCH_PAYOUT_CODE_HASH: CODE_HASH,
    REWARD_BOT_METF_POOL_ADDRESSES: POOL,
    REWARD_BOT_SIGNER_KEY_FILE: secret,
    REWARD_BOT_STATE_DIRECTORY: "/var/lib/thememes/reward-bot-state",
    REWARD_BOT_ALERT_WEBHOOK_URL: "https://alerts.example/hooks/thememes-runtime",
    REWARD_BOT_MAX_NATIVE_VALUE_WEI: "10000000000000000",
    REWARD_BOT_MAX_WETH_INPUT_PER_TX_WEI: "10000000000000000",
    REWARD_BOT_MAX_GAS: "3000000",
    REWARD_BOT_MAX_FEE_PER_GAS_WEI: "50000000000",
    REWARD_BOT_MAX_PRIORITY_FEE_PER_GAS_WEI: "2000000000",
  }, routeConfig, "/unused/repository-root");
}

test("guarded signer derives the configured operator and returns journalable exact raw bytes", async () => {
  const files = await fixture();
  try {
    const config = runtime(files.secret);
    const signer = await loadGuardedLocalSigner({
      signerKeyFile: files.secret,
      expectedOperator: OPERATOR,
      repositoryRoot: files.repository,
    });
    assert.equal(signer.address, OPERATOR);

    const rewardToken = routeConfig.routes[0]!.token;
    const data = encodeFunctionData({abi: APPROVE_ABI, functionName: "approve", args: [PAYOUT, 500n]});
    const transaction: RuntimeTransactionRequest = {
      chainId: 4663,
      to: rewardToken,
      data,
      value: 0n,
      gas: 100_000n,
      maxFeePerGas: 10_000_000_000n,
      maxPriorityFeePerGas: 1_000_000_000n,
      nonce: 0,
    };
    const signed = await signer.signAuthorizedTransaction(
      {...config, repositoryRoot: files.repository},
      transaction,
      {nowSeconds: 1_000n, maximumTokenAmount: 500n, expectedCalldataHash: keccak256(data)},
    );
    assert.match(signed.serializedTransaction, /^0x[0-9a-f]+$/i);
    assert.equal(signed.transactionHash, keccak256(signed.serializedTransaction));
    assert.equal(signed.serializedTransaction.includes(PRIVATE_KEY.slice(2)), false);

    let broadcastBytes: Hex | null = null;
    const broadcaster: RawTransactionBroadcaster = {
      sendRawTransaction(serializedTransaction) {
        broadcastBytes = serializedTransaction;
        return Promise.resolve(keccak256(serializedTransaction));
      },
    };
    const broadcastHash = await signer.broadcastSerializedTransaction(signed, broadcaster);
    assert.equal(broadcastBytes, signed.serializedTransaction);
    assert.equal(broadcastHash, signed.transactionHash);
  } finally {
    await rm(files.root, {recursive: true, force: true});
  }
});

test("signer rejects loose mode, trailing newline, repository placement, symlink and address mismatch", async () => {
  const loose = await fixture(0o644);
  const newline = await fixture(0o600, `${PRIVATE_KEY}\n`);
  const inside = await fixture();
  const linked = await fixture();
  try {
    await assert.rejects(() => loadGuardedLocalSigner({
      signerKeyFile: loose.secret,
      expectedOperator: OPERATOR,
      repositoryRoot: loose.repository,
    }), /0600/);
    await assert.rejects(() => loadGuardedLocalSigner({
      signerKeyFile: newline.secret,
      expectedOperator: OPERATOR,
      repositoryRoot: newline.repository,
    }), /exactly one/);

    const insideSecret = join(inside.repository, "operator.key");
    await writeFile(insideSecret, PRIVATE_KEY, {encoding: "ascii", mode: 0o600});
    await assert.rejects(() => loadGuardedLocalSigner({
      signerKeyFile: insideSecret,
      expectedOperator: OPERATOR,
      repositoryRoot: inside.repository,
    }), /outside/);

    const linkPath = join(linked.root, "linked.key");
    await symlink(linked.secret, linkPath);
    await assert.rejects(() => loadGuardedLocalSigner({
      signerKeyFile: linkPath,
      expectedOperator: OPERATOR,
      repositoryRoot: linked.repository,
    }), /symlink/);

    await assert.rejects(() => loadGuardedLocalSigner({
      signerKeyFile: linked.secret,
      expectedOperator: METF,
      repositoryRoot: linked.repository,
    }), /does not match/);
  } finally {
    await Promise.all([loose, newline, inside, linked].map((entry) => rm(entry.root, {recursive: true, force: true})));
  }
});

test("broadcast refuses bytes/hash or RPC-hash disagreement without touching a network", async () => {
  const files = await fixture();
  try {
    const signer = await loadGuardedLocalSigner({
      signerKeyFile: files.secret,
      expectedOperator: OPERATOR,
      repositoryRoot: files.repository,
    });
    const serializedTransaction = "0x02" as Hex;
    await assert.rejects(() => signer.broadcastSerializedTransaction({
      serializedTransaction,
      transactionHash: CODE_HASH,
    }, {
      sendRawTransaction: () => Promise.resolve(CODE_HASH),
    }), /persisted journal intent/);

    const localHash = keccak256(serializedTransaction) as Hex32;
    await assert.rejects(() => signer.broadcastSerializedTransaction({
      serializedTransaction,
      transactionHash: localHash,
    }, {
      sendRawTransaction: () => Promise.resolve(CODE_HASH),
    }), /RPC returned/);
  } finally {
    await rm(files.root, {recursive: true, force: true});
  }
});
