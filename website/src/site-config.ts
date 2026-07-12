export interface RewardLabel {
  readonly symbol: string;
  readonly short: string;
}

function optionalUrl(value: string | undefined): string | null {
  const candidate = value?.trim();
  if (!candidate) return null;
  try {
    const parsed = new URL(candidate);
    return parsed.protocol === "https:" ? parsed.toString() : null;
  } catch {
    return null;
  }
}

export const X_URL = optionalUrl(import.meta.env.VITE_X_URL) ?? "https://x.com/TheMemesFi";
export const COIN_URL = optionalUrl(import.meta.env.VITE_COIN_URL);

export const CURRENT_REWARDS: readonly RewardLabel[] = Object.freeze([
  { symbol: "CASHCAT", short: "CC" },
  { symbol: "WALLET", short: "WA" },
  { symbol: "HOODRAT", short: "HR" },
  { symbol: "MARIAN", short: "MA" },
  { symbol: "INDEX", short: "IX" },
  { symbol: "GME", short: "GM" },
  { symbol: "TENDIES", short: "TN" },
  { symbol: "530A", short: "53" },
  { symbol: "WORTH", short: "WO" },
  { symbol: "JUGGERNAUT", short: "JG" },
]);
