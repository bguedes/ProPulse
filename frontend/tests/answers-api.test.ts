/**
 * Story 3.8B: the answers client (`PUT`/`DELETE /api/offers/{ref}/answers/{field}`), the check
 * of the Offer detail's `answers`, and the flush registry.
 */
import { afterEach, describe, expect, it, vi } from "vitest";

import {
  answerPath,
  answersApi,
  type AnswerView,
  deleteAnswer,
  isAnswerList,
  isAnswerView,
  putAnswer,
  SERVER_ANSWERS,
} from "../src/api/answers";
import { ApiRequestError, type Fetcher } from "../src/api/http";
import { readOffer } from "../src/api/offers";
import { flushAll, registerFlush } from "../src/answers/flush";
import { offer } from "./morning-support";
import { deferred } from "./support";

const FIELD = "Cover letter / motivation";

function view(changes: Partial<AnswerView> = {}): AnswerView {
  return {
    field: FIELD,
    char_budget: 2000,
    draft: "A draft.",
    edited: false,
    text: "A draft.",
    over_budget: false,
    tone_violations: [],
    language_mismatch: null,
    draft_changed: false,
    invented_claims: [],
    claim_check: "passed",
    asked: true,
    stale: false,
    question_changed: false,
    ...changes,
  };
}

function answering(data: unknown, calls: [string, RequestInit | undefined][]): Fetcher {
  return async (input, init) => {
    calls.push([input, init]);
    return new Response(JSON.stringify({ ok: true, data, error: null, meta: {} }), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  };
}

function headerOf(init: RequestInit | undefined, name: string): string | undefined {
  return (init?.headers as Record<string, string> | undefined)?.[name];
}

describe("the answers client", () => {
  it("encodes the whole field into the path, a slash included", () => {
    expect(answerPath(5, FIELD)).toBe("/api/offers/5/answers/Cover%20letter%20%2F%20motivation");
    expect(answerPath(12, "Why us?")).toBe("/api/offers/12/answers/Why%20us%3F");
  });

  it("puts the text with the client header, keepalive only when asked", async () => {
    const calls: [string, RequestInit | undefined][] = [];
    const stored = view({ edited: true, text: "Mine." });
    const fetcher = answering(stored, calls);

    await expect(putAnswer(5, FIELD, "Mine.", fetcher)).resolves.toEqual(stored);
    await putAnswer(5, FIELD, "Mine.", fetcher, true);

    const [first, second] = calls;
    expect(first?.[0]).toBe(answerPath(5, FIELD));
    expect(first?.[1]?.method).toBe("PUT");
    expect(headerOf(first?.[1], "X-ProPulse-Client")).toBe("app");
    expect(JSON.parse(String(first?.[1]?.body))).toEqual({ text: "Mine." });
    expect(first?.[1]?.keepalive).toBeUndefined();
    expect(second?.[1]?.keepalive).toBe(true);
  });

  it("deletes with the client header and no body", async () => {
    const calls: [string, RequestInit | undefined][] = [];
    await expect(deleteAnswer(5, FIELD, answering(view(), calls))).resolves.toEqual(view());
    expect(calls[0]?.[1]?.method).toBe("DELETE");
    expect(calls[0]?.[1]?.body).toBeUndefined();
    expect(headerOf(calls[0]?.[1], "X-ProPulse-Client")).toBe("app");
  });

  it("refuses an answer that is not a view", async () => {
    const calls: [string, RequestInit | undefined][] = [];
    const error = await putAnswer(5, FIELD, "x", answering({ field: FIELD }, calls)).catch(
      (err: unknown) => err,
    );
    expect(error).toBeInstanceOf(ApiRequestError);
    expect((error as ApiRequestError).code).toBe("unreadable");
    await expect(deleteAnswer(5, FIELD, answering(null, calls))).rejects.toThrow(ApiRequestError);
  });

  it("routes the api object through the given fetcher", async () => {
    const calls: [string, RequestInit | undefined][] = [];
    const api = answersApi(answering(view(), calls));
    await api.save(5, FIELD, "Mine.", true);
    await api.clear(5, FIELD);
    expect(calls.map(([path, init]) => `${init?.method} ${path}`)).toEqual([
      `PUT ${answerPath(5, FIELD)}`,
      `DELETE ${answerPath(5, FIELD)}`,
    ]);
  });

  it("sends the server api through the page's fetch", async () => {
    const calls: [string, RequestInit | undefined][] = [];
    const fetcher = answering(view(), calls);
    vi.stubGlobal("fetch", fetcher);
    await SERVER_ANSWERS.save(5, FIELD, "Mine.", false);
    await SERVER_ANSWERS.clear(5, FIELD);
    expect(calls).toHaveLength(2);
  });
});

describe("the view check", () => {
  it("accepts a view, its optional fields absent or null", () => {
    expect(isAnswerView(view())).toBe(true);
    const { draft: _, language_mismatch: __, ...bare } = view();
    expect(isAnswerView(bare)).toBe(true);
    expect(
      isAnswerView(
        view({
          tone_violations: [{ rule: "banned_phrase", phrase: "passionate", detail: "" }],
          language_mismatch: "fr",
        }),
      ),
    ).toBe(true);
    expect(
      isAnswerView(
        view({ claim_check: "flagged", invented_claims: [{ text: "I ran AWS.", reason: "no_source" }] }),
      ),
    ).toBe(true);
    const { claim_check: ___, ...unchecked } = view();
    expect(isAnswerView(unchecked)).toBe(true);
    expect(isAnswerView(view({ claim_check: null }))).toBe(true);
  });

  it.each([
    ["not a record", []],
    ["a blank field", view({ field: "" })],
    ["a zero budget", view({ char_budget: 0 })],
    ["a numeric draft", { ...view(), draft: 3 }],
    ["an unknown tone rule", { ...view(), tone_violations: [{ rule: "shouting", phrase: "x" }] }],
    ["a violation detail not a string", { ...view(), tone_violations: [{ rule: "em_dash", phrase: "x", detail: 1 }] }],
    ["an unknown language", { ...view(), language_mismatch: "de" }],
    ["no asked flag", { ...view(), asked: undefined }],
    ["no stale flag", { ...view(), stale: "no" }],
    ["no invented claims", { ...view(), invented_claims: undefined }],
    ["an invented claim without text", { ...view(), invented_claims: [{ reason: "no_source" }] }],
    ["an unknown claim reason", { ...view(), invented_claims: [{ text: "x", reason: "made_up" }] }],
    ["an unknown claim check", { ...view(), claim_check: "maybe" }],
  ])("refuses %s", (_, value) => {
    expect(isAnswerView(value)).toBe(false);
  });

  it("accepts a list, null or absence as a detail's answers", () => {
    expect(isAnswerList(undefined)).toBe(true);
    expect(isAnswerList(null)).toBe(true);
    expect(isAnswerList([])).toBe(true);
    expect(isAnswerList([view()])).toBe(true);
    expect(isAnswerList([view(), { field: "x" }])).toBe(false);
    expect(isAnswerList("none")).toBe(false);
  });

  it("makes an Offer detail with malformed answers unreadable", async () => {
    const calls: [string, RequestInit | undefined][] = [];
    const good = offer(5, { hydration: "pasted", answers: [view()] });
    await expect(readOffer(5, answering(good, calls))).resolves.toEqual(good);
    const bad = { ...good, answers: [{ ...view(), edited: "yes" }] };
    await expect(readOffer(5, answering(bad, calls))).rejects.toThrow(ApiRequestError);
  });
});

describe("the flush registry", () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it("runs every registered flush at once and resolves when all have settled", async () => {
    const first = deferred<void>();
    const second = deferred<void>();
    const started: string[] = [];
    const offFirst = registerFlush(() => {
      started.push("first");
      return first.promise;
    });
    const offSecond = registerFlush(() => {
      started.push("second");
      return second.promise;
    });
    let done = false;
    const all = flushAll().then(() => {
      done = true;
    });
    await Promise.resolve();
    await Promise.resolve();
    expect(started).toEqual(["first", "second"]);
    first.resolve();
    await Promise.resolve();
    expect(done).toBe(false);
    second.reject(new Error("the save failed"));
    await all;
    expect(done).toBe(true);
    offFirst();
    offSecond();
  });

  it("forgets a flush once unregistered, and resolves with none", async () => {
    const flush = vi.fn(() => Promise.resolve());
    const off = registerFlush(flush);
    off();
    await flushAll();
    expect(flush).not.toHaveBeenCalled();
  });

  it("never rejects, even when a flush throws", async () => {
    const off = registerFlush(() => {
      throw new Error("broken");
    });
    await expect(flushAll()).resolves.toBeUndefined();
    off();
  });
});
