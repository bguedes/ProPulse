import { act, renderHook } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import {
  ApiRequestError,
  COST_CAP_EXCEEDED,
  type Fetcher,
  onCostCapRefusal,
  REQUEST_TIMEOUT_MS,
} from "../src/api/http";
import { readUiSettings, saveTheme, SETTINGS_UI_PATH } from "../src/api/settings";
import { type SettingsApi, useTheme } from "../src/theme/useTheme";

function answer(status: number, body: unknown): Fetcher {
  return vi.fn(() =>
    Promise.resolve(
      new Response(JSON.stringify(body), {
        status,
        headers: { "Content-Type": "application/json" },
      }),
    ),
  );
}

const OK = { ok: true, error: null, meta: {} };

function json(body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { "Content-Type": "application/json" },
  });
}

afterEach(() => {
  vi.useRealTimers();
});

describe("GET /api/settings/ui", () => {
  it.each(["daylight", "lamplight", null])("reads theme %j", async (theme) => {
    const fetcher = answer(200, { ...OK, data: { theme } });

    await expect(readUiSettings(fetcher)).resolves.toEqual({ theme });
    expect(fetcher).toHaveBeenCalledWith(SETTINGS_UI_PATH, expect.objectContaining({ method: "GET" }));
  });

  it("refuses a theme it does not know", async () => {
    const err: unknown = await readUiSettings(answer(200, { ...OK, data: { theme: "sepia" } })).catch(
      (error: unknown) => error,
    );

    expect(err).toBeInstanceOf(ApiRequestError);
    expect(err).toMatchObject({ code: "unreadable" });
  });

  it("names the server's error", async () => {
    const body = { ok: false, data: null, error: { code: "store_unavailable", message: "m" }, meta: {} };

    const err: unknown = await readUiSettings(answer(500, body)).catch((error: unknown) => error);

    expect(err).toBeInstanceOf(ApiRequestError);
    expect(err).toMatchObject({ code: "store_unavailable", message: "m" });
  });

  it("says when the app did not answer", async () => {
    const fetcher: Fetcher = () => Promise.reject(new TypeError("Failed to fetch"));

    await expect(readUiSettings(fetcher)).rejects.toMatchObject({
      code: "unreachable",
      message: "the app did not answer",
    });
  });

  it("says when the answer is not JSON", async () => {
    const fetcher: Fetcher = () => Promise.resolve(new Response("<html>", { status: 503 }));

    await expect(readUiSettings(fetcher)).rejects.toMatchObject({ code: "unreadable" });
  });
});

describe("PUT /api/settings/ui", () => {
  it("sends the pick with the app's client header", async () => {
    const fetcher = answer(200, { ...OK, data: { theme: "lamplight" } });

    await expect(saveTheme("lamplight", fetcher)).resolves.toEqual({ theme: "lamplight" });

    const [path, init] = vi.mocked(fetcher).mock.calls[0] ?? [];
    expect(path).toBe("/api/settings/ui");
    expect(init?.method).toBe("PUT");
    expect(init?.body).toBe('{"theme":"lamplight"}');
    expect(init?.headers).toMatchObject({
      "X-ProPulse-Client": "app",
      "Content-Type": "application/json",
    });
  });

  it("rejects with the refusal's message", async () => {
    const body = { ok: false, data: null, error: { code: "forbidden", message: "no" }, meta: {} };

    await expect(saveTheme("daylight", answer(403, body))).rejects.toMatchObject({
      code: "forbidden",
      message: "no",
    });
  });

  it("refuses an answer without the stored pick", async () => {
    await expect(saveTheme("daylight", answer(200, { ...OK, data: null }))).rejects.toMatchObject({
      code: "unreadable",
    });
  });
});

describe("the shared request path", () => {
  it("rejects a hung theme save at the deadline", async () => {
    vi.useFakeTimers();
    const settled = saveTheme("lamplight", () => new Promise<Response>(() => undefined)).catch(
      (err: unknown) => err,
    );

    await vi.advanceTimersByTimeAsync(REQUEST_TIMEOUT_MS);

    const err = await settled;
    expect(err).toBeInstanceOf(ApiRequestError);
    expect(err).toMatchObject({ code: "timeout", message: "the app did not answer in time" });
  });

  it("sends the next queued theme save once a hung one reaches its deadline", async () => {
    vi.useFakeTimers();
    const puts: string[] = [];
    const signals: (AbortSignal | null | undefined)[] = [];
    const fetcher: Fetcher = (_input, init) => {
      if (init?.method === "GET") return Promise.resolve(json({ ...OK, data: { theme: null } }));
      puts.push(String(init?.body));
      signals.push(init?.signal);
      if (puts.length === 1) return new Promise<Response>(() => undefined);
      return Promise.resolve(json({ ...OK, data: JSON.parse(String(init?.body)) as unknown }));
    };
    const api: SettingsApi = {
      read: () => readUiSettings(fetcher),
      save: (theme) => saveTheme(theme, fetcher),
    };
    const { result } = renderHook(() => useTheme(api));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });

    act(() => result.current.toggle());
    const first = JSON.stringify({ theme: result.current.mode });
    act(() => result.current.toggle());
    const second = JSON.stringify({ theme: result.current.mode });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(REQUEST_TIMEOUT_MS - 1);
    });
    expect(puts).toHaveLength(1);
    expect(signals[0]?.aborted).toBe(false);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1);
    });

    expect(signals[0]?.aborted).toBe(true);
    expect(puts).toEqual([first, second]);
    expect(second).not.toBe(first);
    expect(result.current.error).toBeNull();
  });

  it("announces a cost-cap refusal of a settings request, then still throws it", async () => {
    const heard: ApiRequestError[] = [];
    const stop = onCostCapRefusal((error) => heard.push(error));
    const body = { ok: false, data: null, error: { code: COST_CAP_EXCEEDED, message: "cap" }, meta: {} };

    try {
      await expect(saveTheme("daylight", answer(503, body))).rejects.toMatchObject({
        code: COST_CAP_EXCEEDED,
        message: "cap",
      });
      await expect(readUiSettings(answer(503, body))).rejects.toBeInstanceOf(ApiRequestError);
    } finally {
      stop();
    }

    expect(heard.map((error) => error.code)).toEqual([COST_CAP_EXCEEDED, COST_CAP_EXCEEDED]);
  });
});
