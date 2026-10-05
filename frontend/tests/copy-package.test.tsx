/**
 * Story 3.10B: the Copy Package button in the Brief footer. One press (a click or `C`) sends the
 * pending answer edits, freezes the package on the server, writes the returned block to the
 * clipboard, reads `Copied` for 2 s and raises the typed toast naming the CV's host path. The
 * footer shows the latest package version, from the Brief read and from each copy's reply.
 */
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { registerFlush } from "../src/answers/flush";
import { type BriefView, isBriefView } from "../src/api/brief";
import { ApiRequestError, CLIENT_HEADER, CLIENT_VALUE, type Fetcher } from "../src/api/http";
import type { GenerationApi } from "../src/api/jobs";
import type { OfferDetail as Offer } from "../src/api/offers";
import {
  copyPackage,
  copyPackagePath,
  isPackageFrozen,
  type PackageApi,
  type PackageFrozen,
} from "../src/api/package";
import { NO_CLIPBOARD } from "../src/clipboard/copyText";
import { ApplicationBrief } from "../src/components/ApplicationBrief";
import { COPIED_MS, CopyPackageButton } from "../src/components/CopyPackageButton";
import { registerChord } from "../src/keyboard/chords";
import { ToastProvider } from "../src/toast/ToastProvider";
import { briefOf, expectedField, offer } from "./morning-support";
import { type Deferred, deferred } from "./support";

const HOST_PATH = "C:\\Users\\Alex\\ProPulse\\offers\\x\\v1\\Alex Example - CV.docx";
const PAGE = "/offers/5/package";
const BLOCK = "--- First name ---\nAlex\n--- CV file ---\n" + HOST_PATH;

const CV_DOCUMENT = {
  header: { name: "Alex Example", headline: "Architect", location_text: "", contacts: [] },
  summary: ["Architect."],
  experience: [],
  education: [],
  certifications: [],
  languages: [],
};

function hydrated(): Offer {
  return offer(5, {
    hydration: "pasted",
    title: "Solution Architect",
    company: "Acme",
    score: 91,
    score_band: "high",
    rationale: "Strong RAG match.",
    matched: ["RAG"],
    missed: [],
    target_language: "en",
    field_list: {
      ats: "greenhouse",
      recognised: true,
      source: "anticipated",
      registry_version: "1",
      fallback: false,
      fields: [expectedField("First name", { value: "Alex" })],
    },
    job: null,
    answers: [],
  });
}

function adapted(version: number | null = null): BriefView {
  return {
    ...briefOf(hydrated()),
    cv: {
      cv_document: CV_DOCUMENT,
      target_language: "en",
      created_at: "2026-09-30T08:00:00Z",
      tone_violations: [],
      missing_keywords: [],
      section_regularity: { checks: 7, passed: 7, score: 1, failed: [] },
      marker: null,
      package_url: `http://127.0.0.1:8000${PAGE}`,
      package_version: version,
      source: "baseline",
      overridden: false,
      unjudged: false,
    },
    complete: true,
  };
}

function frozen(changes: Partial<PackageFrozen> = {}): PackageFrozen {
  return {
    block: BLOCK,
    host_path: HOST_PATH,
    pdf_host_path: HOST_PATH.replace(".docx", ".pdf"),
    package_version: 1,
    created: true,
    ...changes,
  };
}

function idleGeneration(): GenerationApi {
  const never = (): Promise<never> => new Promise(() => undefined);
  return { start: never, read: never, follow: () => ({ readyState: 1, onmessage: null, onerror: null, addEventListener: () => undefined, close: () => undefined }) };
}

interface Clip {
  writes: string[];
  fail: Error | null;
}

/** A clipboard the test controls; installed after any `userEvent.setup()`. */
function stubClipboard(log: string[] = []): Clip {
  const clip: Clip = { writes: [], fail: null };
  Object.defineProperty(navigator, "clipboard", {
    configurable: true,
    value: {
      writeText: (text: string) => {
        log.push("clipboard");
        if (clip.fail !== null) return Promise.reject(clip.fail);
        clip.writes.push(text);
        return Promise.resolve();
      },
    },
  });
  return clip;
}

interface FakePackage extends PackageApi {
  calls: number[];
}

function fakePackage(answer: () => Promise<PackageFrozen>, log: string[] = []): FakePackage {
  const calls: number[] = [];
  return {
    calls,
    copy: (ref) => {
      calls.push(ref);
      log.push("post");
      return answer();
    },
  };
}

function renderBrief(brief: BriefView, api: PackageApi) {
  const navigate = vi.fn();
  const view = render(
    <ToastProvider>
      <ApplicationBrief
        offer={hydrated()}
        brief={brief}
        briefError={null}
        onReloadBrief={vi.fn()}
        dreamError={null}
        onToggleDream={vi.fn()}
        generation={idleGeneration()}
        navigate={navigate}
        answers={{ save: () => new Promise(() => undefined), clear: () => new Promise(() => undefined) }}
        packageApi={api}
      />
    </ToastProvider>,
  );
  return { ...view, navigate };
}

function footer(): HTMLElement {
  const found = document.querySelector<HTMLElement>("[data-part='brief-footer']");
  if (found === null) throw new Error("no footer");
  return found;
}

function button(): HTMLElement {
  return within(footer()).getByRole("button", { name: /^(Copy Package|Copied)$/ });
}

function version(): string | null {
  return footer().querySelector("[data-part='package-version']")?.textContent ?? null;
}

function toastText(): string {
  return document.querySelector("[data-part='toast-region']")?.textContent ?? "";
}

afterEach(() => {
  vi.useRealTimers();
});

describe("the button", () => {
  it("is vermillion with paper text, ink on hover, square, never disabled, beside the package link", () => {
    renderBrief(adapted(), fakePackage(() => Promise.resolve(frozen())));

    const copy = button();
    expect(copy).toHaveTextContent("Copy Package");
    expect(copy).toHaveClass("bg-accent-signal", "text-surface-base", "hover:bg-text-primary", "rounded-none");
    expect(copy).toHaveClass("focus-visible:outline-offset-2");
    expect(copy).not.toHaveAttribute("disabled");
    expect(copy).toHaveAttribute("aria-keyshortcuts", "C");
    expect(within(footer()).getByRole("link", { name: "Open the package" })).toHaveAttribute("href", PAGE);
    expect(version()).toBeNull();
  });

  it("does not show without an adapted CV", () => {
    renderBrief({ ...adapted(), cv: null }, fakePackage(() => Promise.resolve(frozen())));

    expect(screen.queryByRole("button", { name: "Copy Package" })).toBeNull();
  });
});

describe("a copy", () => {
  it("first copy: flush, POST, block in the clipboard, Copied for 2 s, the toast, v1", async () => {
    vi.useFakeTimers();
    const log: string[] = [];
    const clip = stubClipboard(log);
    const api = fakePackage(() => Promise.resolve(frozen()), log);
    renderBrief(adapted(), api);

    fireEvent.click(button());
    // The whole sequence settles inside act, so the Copied timer is armed now.
    await act(() => vi.advanceTimersByTimeAsync(0));

    expect(button()).toHaveTextContent("Copied");
    expect(api.calls).toEqual([5]);
    expect(clip.writes).toEqual([BLOCK]);
    expect(log).toEqual(["post", "clipboard"]);
    expect(button()).toHaveClass("bg-text-primary");
    expect(button()).not.toHaveClass("bg-accent-signal");
    expect(toastText()).toBe(`Copied to clipboard. CV exported to ${HOST_PATH}`);
    expect(version()).toBe("v1");
    expect(within(footer()).queryByRole("alert")).toBeNull();

    act(() => vi.advanceTimersByTime(COPIED_MS - 10));
    expect(button()).toHaveTextContent("Copied");
    act(() => vi.advanceTimersByTime(20));
    expect(button()).toHaveTextContent("Copy Package");
    expect(button()).toHaveClass("bg-accent-signal");
  });

  it("copy again unchanged: the same toast and Copied, the version kept", async () => {
    const clip = stubClipboard();
    const api = fakePackage(() => Promise.resolve(frozen({ package_version: 3, created: false })));
    renderBrief(adapted(3), api);
    expect(version()).toBe("v3");

    fireEvent.click(button());

    await waitFor(() => expect(button()).toHaveTextContent("Copied"));
    expect(clip.writes).toEqual([BLOCK]);
    expect(toastText()).toBe(`Copied to clipboard. CV exported to ${HOST_PATH}`);
    expect(version()).toBe("v3");
  });

  it("updates the version from each reply", async () => {
    stubClipboard();
    let next = 1;
    const api = fakePackage(() => Promise.resolve(frozen({ package_version: next })));
    renderBrief(adapted(), api);

    fireEvent.click(button());
    await waitFor(() => expect(version()).toBe("v1"));
    next = 2;
    await waitFor(() => expect(button()).not.toHaveAttribute("aria-busy"));
    fireEvent.click(button());
    await waitFor(() => expect(version()).toBe("v2"));
  });

  it("sends a pending edit before the POST, and proceeds when a flush fails", async () => {
    const log: string[] = [];
    stubClipboard(log);
    const pending: Deferred<void> = deferred();
    const unregister = registerFlush(async () => {
      await pending.promise;
      log.push("flushed");
    });
    const unregisterFailing = registerFlush(() => Promise.reject(new Error("save failed")));
    const api = fakePackage(() => Promise.resolve(frozen()), log);
    try {
      renderBrief(adapted(), api);

      fireEvent.click(button());
      await act(async () => {
        await Promise.resolve();
      });
      expect(api.calls).toEqual([]);
      pending.resolve();

      await waitFor(() => expect(button()).toHaveTextContent("Copied"));
      expect(log).toEqual(["flushed", "post", "clipboard"]);
    } finally {
      unregister();
      unregisterFailing();
    }
  });

  it("ignores a second press while the first is in flight: one POST, busy, never disabled", async () => {
    stubClipboard();
    const reply: Deferred<PackageFrozen> = deferred();
    const api = fakePackage(() => reply.promise);
    renderBrief(adapted(), api);

    fireEvent.click(button());
    await waitFor(() => expect(api.calls).toHaveLength(1));
    expect(button()).toHaveAttribute("aria-busy", "true");
    expect(button()).not.toHaveAttribute("disabled");
    fireEvent.click(button());
    fireEvent.keyDown(document.body, { key: "c" });
    await act(async () => {
      await Promise.resolve();
    });
    expect(api.calls).toHaveLength(1);

    reply.resolve(frozen());
    await waitFor(() => expect(button()).toHaveTextContent("Copied"));
    expect(button()).not.toHaveAttribute("aria-busy");
    expect(api.calls).toHaveLength(1);
  });
});

describe("the failures", () => {
  it("a 409 refusal: a banner with the reason, no clipboard write, no toast, still pressable", async () => {
    const clip = stubClipboard();
    const refusal = new ApiRequestError("not_adapted", "the Offer has no current adaptation");
    let refuse = true;
    const api = fakePackage(() => (refuse ? Promise.reject(refusal) : Promise.resolve(frozen())));
    renderBrief(adapted(), api);

    fireEvent.click(button());

    const banner = await within(footer()).findByRole("alert");
    expect(banner).toHaveTextContent("Package not copied: the Offer has no current adaptation.");
    expect(clip.writes).toEqual([]);
    expect(toastText()).toBe("");
    expect(button()).toHaveTextContent("Copy Package");
    expect(button()).not.toHaveAttribute("disabled");
    expect(version()).toBeNull();

    refuse = false;
    fireEvent.click(within(banner).getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(button()).toHaveTextContent("Copied"));
    expect(within(footer()).queryByRole("alert")).toBeNull();
    expect(api.calls).toEqual([5, 5]);
  });

  it.each([
    ["export_failed", "the CV files could not be written"],
    ["store_unavailable", "the encrypted store failed"],
    [
      "generation_running",
      "Offer #5's CV and answers are being generated: wait for the generation to finish, then copy the package",
    ],
    [
      "answers_stale",
      "Offer #5's answers were drafted for another language or other questions: regenerate the answers, or edit them, then copy the package",
    ],
  ])("a %s refusal shows its reason", async (code, message) => {
    stubClipboard();
    renderBrief(adapted(), fakePackage(() => Promise.reject(new ApiRequestError(code, message))));

    fireEvent.click(button());

    expect(await within(footer()).findByRole("alert")).toHaveTextContent(`Package not copied: ${message}.`);
  });

  it("a denied clipboard: a banner, no Copied, no toast, the version updated", async () => {
    const clip = stubClipboard();
    clip.fail = new Error("Write permission denied");
    renderBrief(adapted(1), fakePackage(() => Promise.resolve(frozen({ package_version: 2 }))));

    fireEvent.click(button());

    const banner = await within(footer()).findByRole("alert");
    expect(banner).toHaveTextContent(
      "Package v2 frozen, but not copied to the clipboard: Write permission denied.",
    );
    expect(button()).toHaveTextContent("Copy Package");
    expect(toastText()).toBe("");
    expect(version()).toBe("v2");
  });

  it("retry after a clipboard failure writes the kept block: one POST in total, Copied, the toast", async () => {
    const log: string[] = [];
    const clip = stubClipboard(log);
    clip.fail = new Error("Document is not focused");
    const flushed: string[] = [];
    const unregister = registerFlush(() => {
      flushed.push("flush");
      return Promise.resolve();
    });
    const api = fakePackage(() => Promise.resolve(frozen({ package_version: 2 })), log);
    try {
      renderBrief(adapted(1), api);
      fireEvent.click(button());
      const banner = await within(footer()).findByRole("alert");
      clip.fail = null;

      fireEvent.click(within(banner).getByRole("button", { name: "Retry" }));

      await waitFor(() => expect(button()).toHaveTextContent("Copied"));
      expect(api.calls).toEqual([5]);
      expect(flushed).toEqual(["flush"]);
      expect(log).toEqual(["post", "clipboard", "clipboard"]);
      expect(clip.writes).toEqual([BLOCK]);
      expect(toastText()).toBe(`Copied to clipboard. CV exported to ${HOST_PATH}`);
      expect(within(footer()).queryByRole("alert")).toBeNull();
      expect(version()).toBe("v2");

      // A normal press after that runs the whole sequence again.
      await waitFor(() => expect(button()).not.toHaveAttribute("aria-busy"));
      fireEvent.click(button());
      await waitFor(() => expect(api.calls).toEqual([5, 5]));
    } finally {
      unregister();
    }
  });

  it("a new press clears the previous banner while it runs", async () => {
    stubClipboard();
    const reply: Deferred<PackageFrozen> = deferred();
    let first = true;
    const api = fakePackage(() => {
      if (first) {
        first = false;
        return Promise.reject(new ApiRequestError("not_adapted", "the Offer has no current adaptation"));
      }
      return reply.promise;
    });
    renderBrief(adapted(), api);
    fireEvent.click(button());
    await within(footer()).findByRole("alert");

    fireEvent.click(button());

    await waitFor(() => expect(within(footer()).queryByRole("alert")).toBeNull());
    expect(button()).toHaveAttribute("aria-busy", "true");
    reply.resolve(frozen());
    await waitFor(() => expect(button()).toHaveTextContent("Copied"));
  });

  it("a failure within 2 s of a success ends Copied: never beside a banner", async () => {
    stubClipboard();
    let refuse = false;
    const api = fakePackage(() =>
      refuse ? Promise.reject(new ApiRequestError("store_unavailable", "the encrypted store failed")) : Promise.resolve(frozen()),
    );
    renderBrief(adapted(), api);
    fireEvent.click(button());
    await waitFor(() => expect(button()).toHaveTextContent("Copied"));
    await waitFor(() => expect(button()).not.toHaveAttribute("aria-busy"));
    refuse = true;

    fireEvent.click(button());

    await within(footer()).findByRole("alert");
    expect(button()).toHaveTextContent("Copy Package");
    expect(button()).toHaveClass("bg-accent-signal");
  });

  it("no clipboard at all names it", async () => {
    Object.defineProperty(navigator, "clipboard", { configurable: true, value: undefined });
    renderBrief(adapted(), fakePackage(() => Promise.resolve(frozen())));

    fireEvent.click(button());

    expect(await within(footer()).findByRole("alert")).toHaveTextContent(NO_CLIPBOARD);
  });
});

describe("the C key", () => {
  it.each(["c", "C"])("%s on the page body presses it", async (key) => {
    const clip = stubClipboard();
    const api = fakePackage(() => Promise.resolve(frozen()));
    renderBrief(adapted(), api);

    fireEvent.keyDown(document.body, { key });

    await waitFor(() => expect(button()).toHaveTextContent("Copied"));
    expect(clip.writes).toEqual([BLOCK]);
  });

  it("is ignored in a text entry, with a modifier, and while a chord's first key is pending", async () => {
    const user = userEvent.setup();
    stubClipboard();
    const api = fakePackage(() => Promise.resolve(frozen()));
    const unregister = registerChord("g d", () => undefined);
    try {
      renderBrief(adapted(), api);
      const input = document.createElement("input");
      const area = document.createElement("textarea");
      const editable = document.createElement("div");
      editable.setAttribute("contenteditable", "true");
      document.body.append(input, area, editable);

      for (const target of [input, area, editable]) {
        fireEvent.keyDown(target, { key: "c" });
      }
      fireEvent.keyDown(document.body, { key: "c", ctrlKey: true });
      fireEvent.keyDown(document.body, { key: "c", metaKey: true });
      fireEvent.keyDown(document.body, { key: "c", altKey: true });
      await user.keyboard("gc");
      await act(async () => {
        await Promise.resolve();
      });

      expect(api.calls).toEqual([]);
      input.remove();
      area.remove();
      editable.remove();
    } finally {
      unregister();
    }
  });

  it("ignores a key auto-repeat: one freeze for a held C", async () => {
    stubClipboard();
    const api = fakePackage(() => Promise.resolve(frozen()));
    renderBrief(adapted(), api);

    fireEvent.keyDown(document.body, { key: "c" });
    await waitFor(() => expect(button()).toHaveTextContent("Copied"));
    await waitFor(() => expect(button()).not.toHaveAttribute("aria-busy"));
    fireEvent.keyDown(document.body, { key: "c", repeat: true });
    fireEvent.keyDown(document.body, { key: "c", repeat: true });
    await act(async () => {
      await Promise.resolve();
    });

    expect(api.calls).toEqual([5]);
  });

  it("ignores a synthetic keydown without a key (autofill), without throwing", async () => {
    // The button alone: the field panel's own `F` listener is not under test here.
    const press = vi.fn();
    render(
      <CopyPackageButton
        copy={{ press, retry: press, busy: false, copied: false, error: null, version: null }}
      />,
    );
    const errors: unknown[] = [];
    const onError = (event: ErrorEvent): void => {
      errors.push(event.error);
    };
    window.addEventListener("error", onError);
    try {
      const event = new Event("keydown", { bubbles: true, cancelable: true });
      document.body.dispatchEvent(event);
    } finally {
      window.removeEventListener("error", onError);
    }
    await act(async () => {
      await Promise.resolve();
    });

    expect(errors).toEqual([]);
    expect(press).not.toHaveBeenCalled();
  });

  it("does not act once the footer is gone", () => {
    const api = fakePackage(() => Promise.resolve(frozen()));
    const { unmount } = renderBrief(adapted(), api);
    unmount();

    fireEvent.keyDown(document.body, { key: "c" });

    expect(api.calls).toEqual([]);
  });
});

describe("the version on reload", () => {
  it("shows the version the Brief read names", () => {
    renderBrief(adapted(4), fakePackage(() => Promise.resolve(frozen())));

    expect(version()).toBe("v4");
  });

  it("keeps the newer of a reply and a later read", async () => {
    stubClipboard();
    const api = fakePackage(() => Promise.resolve(frozen({ package_version: 2 })));
    const tree = (brief: BriefView) => (
      <ToastProvider>
        <ApplicationBrief
          offer={hydrated()}
          brief={brief}
          briefError={null}
          onReloadBrief={vi.fn()}
          dreamError={null}
          onToggleDream={vi.fn()}
          generation={idleGeneration()}
          packageApi={api}
        />
      </ToastProvider>
    );
    const { rerender } = render(tree(adapted(1)));

    fireEvent.click(button());
    await waitFor(() => expect(version()).toBe("v2"));
    rerender(tree(adapted(1)));
    expect(version()).toBe("v2");
    rerender(tree(adapted(5)));
    expect(version()).toBe("v5");
  });

  it("shows no version when the snapshot read failed, the Brief still rendered", () => {
    renderBrief(adapted(null), fakePackage(() => Promise.resolve(frozen())));

    expect(version()).toBeNull();
    expect(screen.getByRole("region", { name: "Solution Architect" })).toBeInTheDocument();
  });
});

// ------------------------------------------------------------------------ the client
function answering(status: number, body: unknown): { fetcher: Fetcher; sent: [string, RequestInit | undefined][] } {
  const sent: [string, RequestInit | undefined][] = [];
  const fetcher: Fetcher = (input, init) => {
    sent.push([input, init]);
    return Promise.resolve(
      new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }),
    );
  };
  return { fetcher, sent };
}

const OK = { ok: true, error: null, meta: {} };

describe("the Copy Package client", () => {
  it("POSTs to the package route with the client header and checks the answer", async () => {
    const { fetcher, sent } = answering(200, { ...OK, data: frozen() });

    await expect(copyPackage(5, fetcher)).resolves.toEqual(frozen());
    expect(sent).toHaveLength(1);
    const [path, init] = sent[0] ?? ["", undefined];
    expect(path).toBe("/api/offers/5/package");
    expect(init?.method).toBe("POST");
    expect((init?.headers as Record<string, string>)[CLIENT_HEADER]).toBe(CLIENT_VALUE);
    expect(copyPackagePath(41)).toBe("/api/offers/41/package");
  });

  it.each([
    ["no record", "x"],
    ["an empty block", { ...frozen(), block: "" }],
    ["version 0", { ...frozen(), package_version: 0 }],
    ["a created flag that is not a boolean", { ...frozen(), created: "yes" }],
    ["no pdf path", { ...frozen(), pdf_host_path: undefined }],
  ])("refuses %s", async (_, data) => {
    await expect(copyPackage(5, answering(200, { ...OK, data }).fetcher)).rejects.toMatchObject({
      code: "unreadable",
    });
    expect(isPackageFrozen(data)).toBe(false);
  });

  it("passes a 409 refusal through", async () => {
    const refusal = {
      ok: false,
      data: null,
      error: { code: "not_adapted", message: "the Offer has no current adaptation" },
      meta: {},
    };

    await expect(copyPackage(5, answering(409, refusal).fetcher)).rejects.toMatchObject({
      code: "not_adapted",
      message: "the Offer has no current adaptation",
    });
  });

  it("reads a Brief's package version, and refuses one below 1", () => {
    expect(isBriefView(adapted(3))).toBe(true);
    expect(isBriefView(adapted(null))).toBe(true);
    const bare = adapted();
    const cv: Record<string, unknown> = { ...bare.cv };
    delete cv["package_version"];
    expect(isBriefView({ ...bare, cv })).toBe(true);
    expect(isBriefView(adapted(0))).toBe(false);
    expect(isBriefView({ ...bare, cv: { ...bare.cv, package_version: 1.5 } })).toBe(false);
  });
});
