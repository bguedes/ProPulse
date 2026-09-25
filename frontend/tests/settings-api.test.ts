import { describe, expect, it, vi } from "vitest";

import {
  type Fetcher,
  readUiSettings,
  saveTheme,
  SETTINGS_UI_PATH,
  SettingsError,
} from "../src/api/settings";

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

describe("GET /api/settings/ui", () => {
  it.each(["daylight", "lamplight", null])("reads theme %j", async (theme) => {
    const fetcher = answer(200, { ...OK, data: { theme } });

    await expect(readUiSettings(fetcher)).resolves.toEqual({ theme });
    expect(fetcher).toHaveBeenCalledWith(SETTINGS_UI_PATH, expect.objectContaining({ method: "GET" }));
  });

  it("refuses a theme it does not know", async () => {
    await expect(readUiSettings(answer(200, { ...OK, data: { theme: "sepia" } }))).rejects.toThrow(
      SettingsError,
    );
  });

  it("names the server's error", async () => {
    const body = { ok: false, data: null, error: { code: "store_unavailable", message: "m" }, meta: {} };

    await expect(readUiSettings(answer(500, body))).rejects.toMatchObject({
      code: "store_unavailable",
      message: "m",
    });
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
