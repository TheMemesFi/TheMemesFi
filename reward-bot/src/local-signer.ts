import {constants as fsConstants} from "node:fs";
import {lstat, open, realpath} from "node:fs/promises";
import {isAbsolute, relative} from "node:path";

import {getAddress, keccak256, type Hex} from "viem";
import {privateKeyToAccount} from "viem/accounts";

import {
  assertAuthorizedRuntimeTransaction,
  type RuntimeCallAuthorization,
  type RuntimeConfig,
  type RuntimeTransactionRequest,
} from "./runtime-config.ts";
import type {Address, Hex32} from "./types.ts";

export interface LocalSignerOptions {
  readonly signerKeyFile: string;
  readonly expectedOperator: Address;
  readonly repositoryRoot: string;
}

export interface GuardedLocalSigner {
  readonly address: Address;
  signAuthorizedTransaction(
    config: RuntimeConfig,
    request: RuntimeTransactionRequest,
    authorization: RuntimeCallAuthorization,
  ): Promise<SignedTransactionEnvelope>;
  broadcastSerializedTransaction(
    signed: SignedTransactionEnvelope,
    broadcaster: RawTransactionBroadcaster,
    signal?: AbortSignal,
  ): Promise<Hex32>;
}

export interface SignedTransactionEnvelope {
  readonly transactionHash: Hex32;
  /** Exact raw bytes persisted before broadcast and reused after an ambiguous crash. */
  readonly serializedTransaction: Hex;
}

export interface RawTransactionBroadcaster {
  sendRawTransaction(serializedTransaction: Hex, signal?: AbortSignal): Promise<Hex32>;
}

function isInside(parent: string, candidate: string): boolean {
  const path = relative(parent, candidate);
  return path === "" || (!path.startsWith("..") && !isAbsolute(path));
}

function assertSecureFileMetadata(
  metadata: {mode: number; size: number; uid: number; nlink: number; isFile(): boolean},
): void {
  if (!metadata.isFile()) throw new Error("operator signer secret must be a regular file");
  if ((metadata.mode & 0o777) !== 0o600) throw new Error("operator signer secret must have exact file mode 0600");
  if (metadata.size !== 66) throw new Error("operator signer secret must contain exactly one 32-byte 0x-prefixed key");
  if (metadata.nlink !== 1) throw new Error("operator signer secret cannot be hard-linked");
  const uid = process.getuid?.();
  if (uid !== undefined && metadata.uid !== uid) throw new Error("operator signer secret must be owned by the runtime user");
}

/**
 * Loads one dedicated operator key without accepting env values, symlinks, repo files,
 * loose permissions, trailing newlines or an address mismatch.
 */
export async function loadGuardedLocalSigner(options: LocalSignerOptions): Promise<GuardedLocalSigner> {
  if (!isAbsolute(options.signerKeyFile)) throw new Error("operator signer secret path must be absolute");

  try {
    const pathMetadata = await lstat(options.signerKeyFile);
    if (pathMetadata.isSymbolicLink()) throw new Error("symlink");
  } catch {
    throw new Error("operator signer secret cannot be a symlink and must already exist");
  }

  let repositoryRoot: string;
  let secretPath: string;
  try {
    [repositoryRoot, secretPath] = await Promise.all([
      realpath(options.repositoryRoot),
      realpath(options.signerKeyFile),
    ]);
  } catch {
    throw new Error("operator signer secret or repository boundary is unavailable");
  }
  if (isInside(repositoryRoot, secretPath)) {
    throw new Error("operator signer secret must be outside the repository");
  }

  let handle;
  try {
    handle = await open(options.signerKeyFile, fsConstants.O_RDONLY | fsConstants.O_NOFOLLOW);
  } catch {
    throw new Error("operator signer secret cannot be opened securely");
  }

  let raw: string;
  try {
    const metadata = await handle.stat();
    assertSecureFileMetadata(metadata);
    raw = await handle.readFile({encoding: "ascii"});
  } finally {
    await handle.close();
  }
  if (!/^0x[0-9a-fA-F]{64}$/.test(raw)) {
    throw new Error("operator signer secret must contain exactly one 32-byte 0x-prefixed key");
  }

  let account;
  try {
    account = privateKeyToAccount(raw as Hex);
  } catch {
    throw new Error("operator signer secret is not a valid secp256k1 private key");
  }
  const expected = getAddress(options.expectedOperator) as Address;
  const actual = getAddress(account.address) as Address;
  if (actual !== expected) throw new Error("operator signer address does not match runtime configuration");

  return Object.freeze({
    address: actual,
    async signAuthorizedTransaction(
      config: RuntimeConfig,
      request: RuntimeTransactionRequest,
      authorization: RuntimeCallAuthorization,
    ): Promise<SignedTransactionEnvelope> {
      if (config.operator !== actual) throw new Error("runtime operator changed after signer initialization");
      assertAuthorizedRuntimeTransaction(config, request, authorization);
      const serializedTransaction = await account.signTransaction({
        type: "eip1559",
        chainId: request.chainId,
        nonce: request.nonce,
        to: request.to,
        data: request.data,
        value: request.value,
        gas: request.gas,
        maxFeePerGas: request.maxFeePerGas,
        maxPriorityFeePerGas: request.maxPriorityFeePerGas,
      });
      return Object.freeze({
        transactionHash: keccak256(serializedTransaction) as Hex32,
        serializedTransaction,
      });
    },
    async broadcastSerializedTransaction(
      signed: SignedTransactionEnvelope,
      broadcaster: RawTransactionBroadcaster,
      signal?: AbortSignal,
    ): Promise<Hex32> {
      const localHash = keccak256(signed.serializedTransaction) as Hex32;
      if (localHash.toLowerCase() !== signed.transactionHash.toLowerCase()) {
        throw new Error("serialized transaction hash does not match its persisted journal intent");
      }
      const remoteHash = await broadcaster.sendRawTransaction(signed.serializedTransaction, signal);
      if (remoteHash.toLowerCase() !== localHash.toLowerCase()) {
        throw new Error("RPC returned a transaction hash that does not match the exact serialized bytes");
      }
      return localHash;
    },
  });
}
