import { describe, expect, it } from "vitest";

import { duration, formatDateTime, formatDay, money, percent } from "./format";

describe("format", () => {
  it("shows times in London, including summer time", () => {
    expect(formatDateTime("2026-07-01T23:30:00Z")).toBe("2 Jul 2026, 00:30");
    expect(formatDateTime("2026-12-01T23:30:00Z")).toBe("1 Dec 2026, 23:30");
    expect(formatDateTime(null)).toBe("—");
  });

  it("never shifts a calendar day", () => {
    expect(formatDay("2026-12-07")).toBe("7 Dec 2026");
  });

  it("prints small LLM costs with more digits", () => {
    expect(money(0)).toBe("$0.00");
    expect(money(0.0052)).toBe("$0.0052");
    expect(money(0.745)).toBe("$0.74");
  });

  it("formats rates and durations", () => {
    expect(percent(0.647)).toBe("65%");
    expect(percent(null)).toBe("—");
    expect(duration(75)).toBe("1 min 15 s");
    expect(duration(null)).toBe("—");
  });
});
