import { custom, type Address, type EIP1193Provider } from "viem";

export interface InjectedProvider {
  request(args: { method: string; params?: readonly unknown[] | object }): Promise<unknown>;
  on?(event: "accountsChanged" | "chainChanged", listener: (...args: unknown[]) => void): void;
  removeListener?(event: "accountsChanged" | "chainChanged", listener: (...args: unknown[]) => void): void;
}

declare global {
  interface Window {
    ethereum?: InjectedProvider;
  }
}

export function parseChainId(value: unknown): number {
  if (typeof value !== "string" || !/^0x[0-9a-fA-F]+$/.test(value)) throw new Error("Wallet returned an invalid chain ID");
  const parsed = Number.parseInt(value.slice(2), 16);
  if (!Number.isSafeInteger(parsed)) throw new Error("Wallet chain ID is out of range");
  return parsed;
}

export function parseAccount(value: unknown): Address | null {
  if (!Array.isArray(value) || value.length === 0) return null;
  const candidate = value[0];
  if (typeof candidate !== "string" || !/^0x[0-9a-fA-F]{40}$/.test(candidate)) throw new Error("Wallet returned an invalid account");
  return candidate as Address;
}

export async function observeProvider(provider: InjectedProvider, requestAccounts = false) {
  const [accounts, chainHex, blockHex] = await Promise.all([
    provider.request({ method: requestAccounts ? "eth_requestAccounts" : "eth_accounts" }),
    provider.request({ method: "eth_chainId" }),
    provider.request({ method: "eth_blockNumber" }),
  ]);
  if (typeof blockHex !== "string" || !/^0x[0-9a-fA-F]+$/.test(blockHex)) throw new Error("Wallet RPC returned an invalid block");
  return { account: parseAccount(accounts), chainId: parseChainId(chainHex), blockNumber: BigInt(blockHex) };
}

export function asTransport(provider: InjectedProvider) {
  return custom(provider as EIP1193Provider);
}
