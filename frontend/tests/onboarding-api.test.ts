import { afterEach, describe, expect, it, vi } from "vitest";

import {
  CV_IMPORT_PATH,
  CV_IMPORT_TIMEOUT_MS,
  confirmImport,
  discardImport,
  startImport,
} from "../src/api/cv";
import { GATE_PATH, readGate } from "../src/api/gate";
import { ApiRequestError, type Fetcher, REQUEST_TIMEOUT_MS } from "../src/api/http";
import { saveWelcomed, WELCOMED_PATH } from "../src/api/settings";
import { hostedPolicy, hostedRoute, waitingFor } from "../src/copy/onboarding";

type Call = Parameters<Fetcher>;

afterEach(() => {
  vi.useRealTimers();
});

function answering(status: number, body: unknown) {
  return vi.fn<Fetcher>(() =>
    Promise.resolve(
      new Response(JSON.stringify(body), {
        status,
        headers: { "Content-Type": "application/json" },
      }),
    ),
  );
}

function ok(data: unknown) {
  return answering(200, { ok: true, data, error: null, meta: {} });
}

const GATE = {
  green: false,
  checks: [
    { precondition: "keychain", outcome: "pass", resolved: "key", remedy: null },
    { precondition: "local_inference", outcome: "fail", resolved: "http://x:1234", remedy: "start it" },
    { precondition: "cv_location", outcome: "blocked", resolved: "not checked", remedy: null },
  ],
  hosted: [
    {
      role: "SCORER",
      provider: "anthropic",
      endpoint: null,
      model: "claude-x",
      data_policy: "policy",
      fallback: false,
      provider_label: "Anthropic",
    },
  ],
  first_run: { cv_version: null, welcomed: false },
};

function headers(call: Call | undefined): Record<string, string> {
  return (call?.[1]?.headers ?? {}) as Record<string, string>;
}

describe("readGate", () => {
  it("reads the gate report", async () => {
    const fetcher = ok(GATE);

    const gate = await readGate(fetcher);

    expect(gate).toEqual(GATE);
    expect(fetcher.mock.calls[0]?.[0]).toBe(GATE_PATH);
    expect(fetcher.mock.calls[0]?.[1]?.method).toBe("GET");
  });

  it("accepts a report without first-run data", async () => {
    await expect(readGate(ok({ ...GATE, first_run: null }))).resolves.toMatchObject({
      first_run: null,
    });
  });

  it.each([
    ["an unknown precondition", { ...GATE, checks: [{ ...GATE.checks[0], precondition: "disk" }] }],
    ["an unknown outcome", { ...GATE, checks: [{ ...GATE.checks[0], outcome: "maybe" }] }],
    ["no checks", { ...GATE, checks: null }],
    ["a hosted line without its label", { ...GATE, hosted: [{ role: "SCORER" }] }],
    ["a non-integer version", { ...GATE, first_run: { cv_version: 1.5, welcomed: false } }],
    ["no green flag", { ...GATE, green: "no" }],
  ])("makes %s unreadable", async (_, data) => {
    await expect(readGate(ok(data))).rejects.toMatchObject({ code: "unreadable" });
  });

  it("carries the server's refusal", async () => {
    const fetcher = answering(500, {
      ok: false,
      data: null,
      error: { code: "boom", message: "the app failed" },
      meta: {},
    });

    await expect(readGate(fetcher)).rejects.toEqual(new ApiRequestError("boom", "the app failed"));
  });
});

describe("the CV import requests", () => {
  const DRAFT = {
    draft_id: "0190a0cf-41d9-7c3e-b854-acebc96fc3d0",
    summary: {
      summary_sentences: 1,
      experience: [],
      education: 0,
      certifications: 0,
      languages: 2,
      voice_samples: 0,
      claim_count: 8,
      source_coverage_percent: 100,
    },
  };

  it("imports with the app's header and no body", async () => {
    const fetcher = ok(DRAFT);

    await expect(startImport(fetcher)).resolves.toEqual(DRAFT);

    const call = fetcher.mock.calls[0];
    expect(call?.[0]).toBe(CV_IMPORT_PATH);
    expect(call?.[1]?.method).toBe("POST");
    expect(headers(call)["X-ProPulse-Client"]).toBe("app");
    expect(call?.[1]?.body).toBeUndefined();
  });

  it("gives the CV import 30 minutes", async () => {
    vi.useFakeTimers();
    const signals: AbortSignal[] = [];
    const hanging: Fetcher = (_input, init) => {
      if (init?.signal) signals.push(init.signal);
      return new Promise<Response>(() => undefined);
    };
    const settled = startImport(hanging).catch((err: unknown) => err);

    await vi.advanceTimersByTimeAsync(REQUEST_TIMEOUT_MS * 2);
    expect(signals[0]?.aborted).toBe(false);
    await vi.advanceTimersByTimeAsync(CV_IMPORT_TIMEOUT_MS);

    expect(CV_IMPORT_TIMEOUT_MS).toBe(30 * 60 * 1000);
    expect(((await settled) as ApiRequestError).code).toBe("timeout");
    expect(signals[0]?.aborted).toBe(true);
  });

  it("carries an unfaithful import's offending strings on the error", async () => {
    const fetcher = answering(422, {
      ok: false,
      data: null,
      error: {
        code: "cv_not_faithful",
        message: "the import named what the CV does not say",
        detail: ["Kubernetes", "Acme Corp"],
      },
      meta: {},
    });

    const refused = await startImport(fetcher).catch((err: unknown) => err);

    expect(refused).toBeInstanceOf(ApiRequestError);
    expect((refused as ApiRequestError).code).toBe("cv_not_faithful");
    expect((refused as ApiRequestError).detail).toEqual(["Kubernetes", "Acme Corp"]);
  });

  it("gives an error without detail, or with a malformed one, no detail", async () => {
    for (const detail of [undefined, null, "Kubernetes", [1, "x"]]) {
      const error = { code: "document_unreadable", message: "unreadable", detail };
      const refused = await startImport(
        answering(422, { ok: false, data: null, error, meta: {} }),
      ).catch((err: unknown) => err);

      expect((refused as ApiRequestError).detail).toEqual([]);
    }
  });

  it("makes a draft without its summary unreadable", async () => {
    await expect(startImport(ok({ draft_id: "x" }))).rejects.toMatchObject({ code: "unreadable" });
  });

  it("confirms and discards the named draft", async () => {
    const confirmed = ok({ status: "created", version: 2, claim_count: 8, source_deleted: true });
    const discarded = ok(null);

    await expect(confirmImport(DRAFT.draft_id, confirmed)).resolves.toMatchObject({ version: 2 });
    await discardImport(DRAFT.draft_id, discarded);

    expect(confirmed.mock.calls[0]?.[0]).toBe(`${CV_IMPORT_PATH}/${DRAFT.draft_id}/confirm`);
    expect(confirmed.mock.calls[0]?.[1]?.method).toBe("POST");
    expect(discarded.mock.calls[0]?.[0]).toBe(`${CV_IMPORT_PATH}/${DRAFT.draft_id}`);
    expect(discarded.mock.calls[0]?.[1]?.method).toBe("DELETE");
    expect(headers(discarded.mock.calls[0])["X-ProPulse-Client"]).toBe("app");
  });

  it("makes a confirmation without a version unreadable", async () => {
    await expect(confirmImport("x", ok({ status: "created" }))).rejects.toMatchObject({
      code: "unreadable",
    });
  });
});

describe("saveWelcomed", () => {
  it("puts the flag with the app's header", async () => {
    const fetcher = ok({ welcomed: true });

    await saveWelcomed(fetcher);

    expect(fetcher.mock.calls[0]?.[0]).toBe(WELCOMED_PATH);
    expect(fetcher.mock.calls[0]?.[1]?.method).toBe("PUT");
    expect(headers(fetcher.mock.calls[0])["X-ProPulse-Client"]).toBe("app");
  });
});

describe("the onboarding copy", () => {
  it("words a hosted route as the gate page does", () => {
    const line = GATE.hosted[0] as Parameters<typeof hostedRoute>[0];

    expect(hostedRoute(line) + hostedPolicy(line)).toBe("SCORER → Anthropic · claude-x — policy");
    expect(hostedRoute({ ...line, fallback: true })).toBe("SCORER → Anthropic · claude-x (fallback)");
  });

  it("names the panel waited for", () => {
    expect(waitingFor("keychain")).toBe("Waiting for keychain");
    expect(waitingFor("local_inference")).toBe("Waiting for local model");
  });
});
