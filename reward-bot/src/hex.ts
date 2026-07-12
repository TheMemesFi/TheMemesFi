import type {Address, Hex32} from "./types.ts";

export const ZERO_ADDRESS: Address = "0x0000000000000000000000000000000000000000";
export const TRANSFER_TOPIC: Hex32 =
  "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef";

export function normalizeAddress(value: unknown, label = "address"): Address {
  if (typeof value !== "string" || !/^0x[0-9a-fA-F]{40}$/.test(value)) {
    throw new Error(`${label} must be a 20-byte hex address`);
  }
  return value.toLowerCase() as Address;
}

export function assertHex32(value: unknown, label: string): Hex32 {
  if (typeof value !== "string" || !/^0x[0-9a-fA-F]{64}$/.test(value)) {
    throw new Error(`${label} must be 32-byte hex`);
  }
  return value.toLowerCase() as Hex32;
}

export function parseQuantity(value: unknown, label: string): bigint {
  if (typeof value !== "string" || !/^0x(?:0|[1-9a-fA-F][0-9a-fA-F]*)$/.test(value)) {
    throw new Error(`${label} must be a canonical hex quantity`);
  }
  return BigInt(value);
}

export function toQuantity(value: bigint): `0x${string}` {
  if (value < 0n) throw new Error("quantity cannot be negative");
  return `0x${value.toString(16)}`;
}

export function parseWord(value: unknown, label: string): bigint {
  if (typeof value !== "string" || !/^0x[0-9a-fA-F]{64}$/.test(value)) {
    throw new Error(`${label} must be one ABI word`);
  }
  return BigInt(value);
}

export function addressFromTopic(value: unknown, label: string): Address {
  const topic = assertHex32(value, label);
  if (!/^0x0{24}[0-9a-f]{40}$/.test(topic)) {
    throw new Error(`${label} is not a canonically padded address topic`);
  }
  return `0x${topic.slice(26)}` as Address;
}

export function compareAddress(left: Address, right: Address): number {
  return left < right ? -1 : left > right ? 1 : 0;
}
