import { describe, expect, it } from "vitest";

import { formatBps, formatTimestamp, formatTokenAmount, formatWeightBps, shortAddress } from "../src/format";

describe("display formatting", () => {
  it("formats token base units without floating-point conversion", () => {
    expect(formatTokenAmount(1_234_567_890_000_000_000n, 18, 4)).toBe("1.2345");
    expect(formatTokenAmount(12_345n, 6, 4)).toBe("0.0123");
  });

  it("formats signed basis points", () => {
    expect(formatBps(125)).toBe("+1.25%");
    expect(formatBps(-75)).toBe("−0.75%");
    expect(formatBps(0)).toBe("0.00%");
    expect(formatWeightBps(2_000)).toBe("20.00%");
  });

  it("middle-truncates addresses", () => {
    expect(shortAddress("0x1111111111111111111111111111111111111111")).toBe("0x1111…1111");
  });

  it("formats quote evidence timestamps without an invalid Intl option combination", () => {
    expect(() => formatTimestamp(1_800_000_000_000)).not.toThrow();
    expect(formatTimestamp(1_800_000_000_000)).toMatch(/2027/);
  });
});
