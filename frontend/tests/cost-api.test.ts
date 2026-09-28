import { describe, expect, it, vi } from "vitest";

import { COST_PATH, readCost } from "../src/api/cost";
import {
  ApiRequestError,
  COST_CAP_EXCEEDED,
  type Fetcher,
  onCostCapRefusal,
  requestData,
  readInit,
} from "../src/api/http";
import { costName, formatEur } from "../src/copy/cost";

function json(status: number, body: unknown): Fetcher {
  return vi.fn(() =>
    Promise.resolve(
      new Response(JSON.stringify(body), {
        status,
        headers: { "Content-Type": "application/json" },
      }),
    ),
  );
}

function ok(data: unknown): Fetcher {
  return json(200, { ok: true, data, error: null, meta: {} });
}

function refused(code: string, status = 503): Fetcher {
  return json(status, { ok: false, data: null, error: { code, message: "no" }, meta: {} });
}

const READING = {
  month: "2026-09",
  spent_micro_eur: 2_340_000,
  cap_micro_eur: 10_000_000,
  state: "ok",
};

describe("formatEur", () => {
  it.each([
    [0, "€0.00"],
    [2_340_000, "€2.34"],
    [2_344_999, "€2.34"],
    [2_345_000, "€2.35"],
    [5_000, "€0.01"],
    [4_999, "€0.00"],
    [10_000_000, "€10.00"],
    [123_456_789_000, "€123456.79"],
  ])("formats %i micro-euros as %s, half up", (micro, shown) => {
    expect(formatEur(micro)).toBe(shown);
  });
});

describe("the accessible name", () => {
  it.each([
    ["ok", "€2.34 of €10.00 this month"],
    ["approaching", "€2.34 of €10.00 this month, approaching the cap"],
    ["at_cap", "€2.34 of €10.00 this month, cap reached"],
    ["blocked", "€2.34 of €10.00 this month, hosted model calls paused"],
  ] as const)("names the %s state in words", (state, name) => {
    expect(costName("€2.34", "€10.00", state)).toBe(name);
  });
});

describe("readCost", () => {
  it("reads the envelope's reading with a plain GET", async () => {
    const fetcher = ok(READING);

    await expect(readCost(fetcher)).resolves.toEqual(READING);
    expect(fetcher).toHaveBeenCalledWith(COST_PATH, expect.objectContaining({ method: "GET" }));
  });

  it.each([
    ["an unknown state", { ...READING, state: "melting" }],
    ["a fractional amount", { ...READING, spent_micro_eur: 1.5 }],
    ["a negative cap", { ...READING, cap_micro_eur: -1 }],
    ["a missing month", { ...READING, month: undefined }],
    ["no object", null],
  ])("refuses %s as unreadable", async (_, data) => {
    await expect(readCost(ok(data))).rejects.toMatchObject({ code: "unreadable" });
  });
});

describe("the refusal hook", () => {
  it("announces a cost_cap_exceeded refusal, then still throws it to the caller", async () => {
    const heard: ApiRequestError[] = [];
    const stop = onCostCapRefusal((error) => heard.push(error));

    await expect(requestData(refused(COST_CAP_EXCEEDED), "/api/x", readInit())).rejects.toThrow(
      ApiRequestError,
    );
    stop();

    expect(heard.map((error) => error.code)).toEqual([COST_CAP_EXCEEDED]);
  });

  it("stays silent for other refusals and after unsubscribing", async () => {
    const listener = vi.fn();
    const stop = onCostCapRefusal(listener);
    await expect(requestData(refused("watcher_busy", 409), "/api/x", readInit())).rejects.toThrow();
    stop();
    await expect(requestData(refused(COST_CAP_EXCEEDED), "/api/x", readInit())).rejects.toThrow();

    expect(listener).not.toHaveBeenCalled();
  });

  it("keeps the caller's error when a listener throws", async () => {
    const stop = onCostCapRefusal(() => {
      throw new Error("listener broke");
    });

    await expect(
      requestData(refused(COST_CAP_EXCEEDED), "/api/x", readInit()),
    ).rejects.toMatchObject({ code: COST_CAP_EXCEEDED });
    stop();
  });
});
