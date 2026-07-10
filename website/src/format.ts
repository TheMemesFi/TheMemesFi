import type { Address } from "viem";

export function formatTokenAmount(value: bigint, decimals = 18, maximumFractionDigits = 4): string {
  const negative = value < 0n;
  const absolute = negative ? -value : value;
  const raw = absolute.toString().padStart(decimals + 1, "0");
  const integer = decimals === 0 ? raw : raw.slice(0, -decimals);
  const fraction = decimals === 0 ? "" : raw.slice(-decimals).slice(0, maximumFractionDigits).replace(/0+$/, "");
  return `${negative ? "−" : ""}${BigInt(integer).toLocaleString("en-US")}${fraction ? `.${fraction}` : ""}`;
}

export function formatBps(value: number): string {
  const sign = value > 0 ? "+" : value < 0 ? "−" : "";
  return `${sign}${(Math.abs(value) / 100).toFixed(2)}%`;
}

export function formatWeightBps(value: number): string {
  return `${(value / 100).toFixed(2)}%`;
}

export function shortAddress(value: Address | string): string {
  return value.length <= 13 ? value : `${value.slice(0, 6)}…${value.slice(-4)}`;
}

export function shortHash(value: string): string {
  return value.length <= 17 ? value : `${value.slice(0, 10)}…${value.slice(-6)}`;
}

export function formatTimestamp(milliseconds: number): string {
  return new Intl.DateTimeFormat("en", {
    year: "numeric",
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
    second: "2-digit",
    timeZoneName: "short",
  }).format(new Date(milliseconds));
}

export function formatDuration(seconds: bigint): string {
  const safe = Number(seconds > BigInt(Number.MAX_SAFE_INTEGER) ? BigInt(Number.MAX_SAFE_INTEGER) : seconds);
  const days = Math.floor(safe / 86_400);
  const hours = Math.floor((safe % 86_400) / 3_600);
  const minutes = Math.floor((safe % 3_600) / 60);
  if (days > 0) return `${days}d ${hours}h`;
  if (hours > 0) return `${hours}h ${minutes}m`;
  return `${minutes}m`;
}
