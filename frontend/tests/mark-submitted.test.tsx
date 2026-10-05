/**
 * Story 3.11: `Mark as submitted` in the Brief footer. A first press (a click or `M`) arms the
 * ghost button as `Confirm submitted` for 3 s; a second press inside that window sends the named
 * action. After a mark, and on any later read, the footer reads `Submitted · v<N> · <date>` in
 * place of the button, and Copy Package stays. A refusal is an inline banner with its reason.
 *
 * Epic 3 retro (S3, S4): the footer needs no current CV once a version is frozen, and the mark
 * sends the version the footer shows as last copied; `package_changed` reloads the Brief.
 */
import { act, fireEvent, render, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import {
  type ApplicationApi,
  type BriefApplication,
  isBriefApplication,
  isMarkable,
  isMarkedSubmitted,
  type MarkedSubmitted,
  markSubmitted,
  markSubmittedPath,
} from "../src/api/application";
import { type BriefView, isBriefView } from "../src/api/brief";
import { ApiRequestError, CLIENT_HEADER, CLIENT_VALUE, type Fetcher } from "../src/api/http";
import type { GenerationApi } from "../src/api/jobs";
import type { OfferDetail as Offer } from "../src/api/offers";
import type { PackageApi, PackageFrozen } from "../src/api/package";
import { ApplicationBrief } from "../src/components/ApplicationBrief";
import { localDate } from "../src/components/localDate";
import { GHOST_BUTTON_CLASSES } from "../src/components/GhostButton";
import { CONFIRM_MS, MarkSubmittedButton } from "../src/components/MarkSubmittedButton";
import { registerChord } from "../src/keyboard/chords";
import { ToastProvider } from "../src/toast/ToastProvider";
import { briefOf, expectedField, offer } from "./morning-support";
import { type Deferred, deferred } from "./support";

const PAGE = "/offers/5/package";
const AT = "2026-09-30T10:15:00.000Z";
const THIS_YEAR = new Date().getUTCFullYear();
const DAY = THIS_YEAR === 2026 ? "30 September" : "30 September 2026";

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

function briefWith(application: BriefApplication | null, version: number | null = 2): BriefView {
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
    application,
  };
}

const IDENTIFIED: BriefApplication = { status: "identified", submitted: null };

function marked(changes: Partial<MarkedSubmitted> = {}): MarkedSubmitted {
  return { status: "submitted_manually", from_status: "identified", package_version: 2, at: AT, ...changes };
}

function idleGeneration(): GenerationApi {
  const never = (): Promise<never> => new Promise(() => undefined);
  return { start: never, read: never, follow: () => ({ readyState: 1, onmessage: null, onerror: null, addEventListener: () => undefined, close: () => undefined }) };
}

const NO_COPY: PackageApi = { copy: () => new Promise(() => undefined) };

interface FakeApplication extends ApplicationApi {
  calls: number[];
  versions: number[];
}

function fakeApplication(answer: () => Promise<MarkedSubmitted> = () => Promise.resolve(marked())): FakeApplication {
  const calls: number[] = [];
  const versions: number[] = [];
  return {
    calls,
    versions,
    markSubmitted: (ref, version) => {
      calls.push(ref);
      versions.push(version);
      return answer();
    },
  };
}

function renderBrief(
  brief: BriefView,
  api: ApplicationApi = fakeApplication(),
  { packageApi = NO_COPY, onReloadBrief = vi.fn() }: { packageApi?: PackageApi; onReloadBrief?: () => void } = {},
) {
  return render(
    <ToastProvider>
      <ApplicationBrief
        offer={hydrated()}
        brief={brief}
        briefError={null}
        onReloadBrief={onReloadBrief}
        dreamError={null}
        onToggleDream={vi.fn()}
        generation={idleGeneration()}
        navigate={vi.fn()}
        answers={{ save: () => new Promise(() => undefined), clear: () => new Promise(() => undefined) }}
        packageApi={packageApi}
        applicationApi={api}
      />
    </ToastProvider>,
  );
}

function footer(): HTMLElement {
  const found = document.querySelector<HTMLElement>("[data-part='brief-footer']");
  if (found === null) throw new Error("no footer");
  return found;
}

function markButton(): HTMLElement | null {
  return footer().querySelector<HTMLElement>("[data-part='mark-submitted']");
}

function theMarkButton(): HTMLElement {
  const found = markButton();
  if (found === null) throw new Error("no Mark as submitted");
  return found;
}

function submittedLine(): string | null {
  return footer().querySelector("[data-part='submitted']")?.textContent ?? null;
}

async function settle(): Promise<void> {
  await act(async () => {
    await Promise.resolve();
  });
}

afterEach(() => {
  vi.useRealTimers();
});

describe("the button", () => {
  it("is a ghost button with the M shortcut, beside Copy Package, once a package is frozen", () => {
    renderBrief(briefWith(IDENTIFIED));

    const button = theMarkButton();
    expect(button).toHaveAccessibleName("Mark as submitted");
    expect(button.className).toBe(GHOST_BUTTON_CLASSES);
    expect(button).toHaveAttribute("aria-keyshortcuts", "M");
    expect(button).not.toHaveAttribute("disabled");
    expect(within(footer()).getAllByRole("button").map((b) => b.textContent)).toEqual([
      "Copy Package",
      "Pré-remplir le formulaire",
      "Mark as submitted",
    ]);
  });

  it("shows for a package_ready Application too", () => {
    renderBrief(briefWith({ status: "package_ready", submitted: null }));

    expect(markButton()).not.toBeNull();
  });

  it.each([
    ["never copied", briefWith(IDENTIFIED, null)],
    ["no Application read", briefWith(null)],
    ["a status past submission", briefWith({ status: "interview", submitted: null })],
  ])("does not show when %s", (_, brief) => {
    renderBrief(brief);

    expect(markButton()).toBeNull();
    expect(submittedLine()).toBeNull();
  });
});

describe("a mark", () => {
  it("first press arms Confirm submitted and sends nothing; the second marks: v2 and the date", async () => {
    const api = fakeApplication();
    renderBrief(briefWith(IDENTIFIED), api);

    fireEvent.click(theMarkButton());
    expect(theMarkButton()).toHaveTextContent("Confirm submitted");
    await settle();
    expect(api.calls).toEqual([]);

    fireEvent.click(theMarkButton());

    await waitFor(() => expect(submittedLine()).toBe(`Submitted · v2 · ${DAY}`));
    expect(api.calls).toEqual([5]);
    expect(api.versions).toEqual([2]);
    expect(markButton()).toBeNull();
    expect(within(footer()).getByRole("button", { name: "Copy Package" })).toBeInTheDocument();
    expect(within(footer()).queryByRole("alert")).toBeNull();
    expect(document.querySelector("[data-part='toast-region']")?.textContent ?? "").toBe("");
  });

  it("reverts after 3 s and sends nothing", async () => {
    vi.useFakeTimers();
    const api = fakeApplication();
    renderBrief(briefWith(IDENTIFIED), api);

    fireEvent.click(theMarkButton());
    act(() => vi.advanceTimersByTime(CONFIRM_MS - 10));
    expect(theMarkButton()).toHaveTextContent("Confirm submitted");
    act(() => vi.advanceTimersByTime(20));

    expect(theMarkButton()).toHaveTextContent("Mark as submitted");
    expect(api.calls).toEqual([]);
    fireEvent.click(theMarkButton());
    expect(theMarkButton()).toHaveTextContent("Confirm submitted");
    expect(api.calls).toEqual([]);
  });

  it("reverts on Escape and sends nothing", async () => {
    const api = fakeApplication();
    renderBrief(briefWith(IDENTIFIED), api);

    fireEvent.click(theMarkButton());
    fireEvent.keyDown(document.body, { key: "Escape" });

    expect(theMarkButton()).toHaveTextContent("Mark as submitted");
    await settle();
    expect(api.calls).toEqual([]);
  });

  it("ignores a press while the mark is in flight: one POST, busy, never disabled", async () => {
    const reply: Deferred<MarkedSubmitted> = deferred();
    const api = fakeApplication(() => reply.promise);
    renderBrief(briefWith(IDENTIFIED), api);

    fireEvent.click(theMarkButton());
    fireEvent.click(theMarkButton());
    await waitFor(() => expect(api.calls).toHaveLength(1));
    expect(theMarkButton()).toHaveAttribute("aria-busy", "true");
    expect(theMarkButton()).not.toHaveAttribute("disabled");
    fireEvent.click(theMarkButton());
    fireEvent.click(theMarkButton());
    await settle();
    expect(api.calls).toHaveLength(1);

    reply.resolve(marked());
    await waitFor(() => expect(submittedLine()).not.toBeNull());
    expect(api.calls).toHaveLength(1);
  });
});

describe("the refusals", () => {
  it.each([
    ["not_frozen", "no package of this Application is frozen: run Copy Package before marking it submitted"],
    ["illegal_transition", "it is already marked as submitted"],
  ])("a 409 %s: a banner with the reason, the button stays", async (code, message) => {
    const api = fakeApplication(() => Promise.reject(new ApiRequestError(code, message)));
    renderBrief(briefWith(IDENTIFIED), api);

    fireEvent.click(theMarkButton());
    fireEvent.click(theMarkButton());

    const banner = await within(footer()).findByRole("alert");
    expect(banner).toHaveTextContent(`Application not marked as submitted: ${message}.`);
    expect(theMarkButton()).toHaveTextContent("Mark as submitted");
    expect(submittedLine()).toBeNull();
  });

  it("a new mark clears the previous banner while it runs", async () => {
    let refuse = true;
    const reply: Deferred<MarkedSubmitted> = deferred();
    const api = fakeApplication(() =>
      refuse ? Promise.reject(new ApiRequestError("store_unavailable", "the store failed")) : reply.promise,
    );
    renderBrief(briefWith(IDENTIFIED), api);
    fireEvent.click(theMarkButton());
    fireEvent.click(theMarkButton());
    await within(footer()).findByRole("alert");

    refuse = false;
    fireEvent.click(theMarkButton());
    fireEvent.click(theMarkButton());

    await waitFor(() => expect(within(footer()).queryByRole("alert")).toBeNull());
    reply.resolve(marked({ package_version: 3 }));
    await waitFor(() => expect(submittedLine()).toBe(`Submitted · v3 · ${DAY}`));
  });
});

describe("the M key", () => {
  it.each(["m", "M"])("%s arms, a second %s marks", async (key) => {
    const api = fakeApplication();
    renderBrief(briefWith(IDENTIFIED), api);

    fireEvent.keyDown(document.body, { key });
    expect(theMarkButton()).toHaveTextContent("Confirm submitted");
    await settle();
    expect(api.calls).toEqual([]);
    fireEvent.keyDown(document.body, { key });

    await waitFor(() => expect(submittedLine()).not.toBeNull());
    expect(api.calls).toEqual([5]);
  });

  it("is ignored in a text entry, with a modifier, on repeat and while a chord's first key is pending", async () => {
    const user = userEvent.setup();
    const api = fakeApplication();
    const unregister = registerChord("g d", () => undefined);
    try {
      renderBrief(briefWith(IDENTIFIED), api);
      const input = document.createElement("input");
      const area = document.createElement("textarea");
      const editable = document.createElement("div");
      editable.setAttribute("contenteditable", "true");
      document.body.append(input, area, editable);

      for (const target of [input, area, editable]) {
        fireEvent.keyDown(target, { key: "m" });
      }
      fireEvent.keyDown(document.body, { key: "m", ctrlKey: true });
      fireEvent.keyDown(document.body, { key: "m", metaKey: true });
      fireEvent.keyDown(document.body, { key: "m", altKey: true });
      fireEvent.keyDown(document.body, { key: "m", repeat: true });
      await user.keyboard("gm");
      await settle();

      expect(theMarkButton()).toHaveTextContent("Mark as submitted");
      expect(api.calls).toEqual([]);
      input.remove();
      area.remove();
      editable.remove();
    } finally {
      unregister();
    }
  });

  it("a held M does not confirm itself", async () => {
    const api = fakeApplication();
    renderBrief(briefWith(IDENTIFIED), api);

    fireEvent.keyDown(document.body, { key: "m" });
    fireEvent.keyDown(document.body, { key: "m", repeat: true });
    await settle();

    expect(theMarkButton()).toHaveTextContent("Confirm submitted");
    expect(api.calls).toEqual([]);
  });

  it("ignores a synthetic keydown without a key (autofill), without throwing", async () => {
    // The button alone: the field panel's own `F` listener is not under test here.
    const press = vi.fn();
    const cancel = vi.fn();
    render(
      <MarkSubmittedButton mark={{ press, cancel, armed: false, busy: false, error: null, submitted: null }} />,
    );
    const errors: unknown[] = [];
    const onError = (event: ErrorEvent): void => {
      errors.push(event.error);
    };
    window.addEventListener("error", onError);
    try {
      document.body.dispatchEvent(new Event("keydown", { bubbles: true, cancelable: true }));
      fireEvent.keyDown(document.body, { key: "Escape" });
    } finally {
      window.removeEventListener("error", onError);
    }
    await settle();

    expect(errors).toEqual([]);
    expect(press).not.toHaveBeenCalled();
    expect(cancel).not.toHaveBeenCalled(); // Escape does nothing while unarmed
  });

  it("does not act once the footer is gone", async () => {
    const api = fakeApplication();
    const { unmount } = renderBrief(briefWith(IDENTIFIED), api);
    unmount();

    fireEvent.keyDown(document.body, { key: "m" });
    fireEvent.keyDown(document.body, { key: "m" });
    await settle();

    expect(api.calls).toEqual([]);
  });

  it("does nothing once the Application is marked", async () => {
    const api = fakeApplication();
    renderBrief(briefWith({ status: "submitted_manually", submitted: { package_version: 1, at: AT } }), api);

    fireEvent.keyDown(document.body, { key: "m" });
    fireEvent.keyDown(document.body, { key: "m" });
    await settle();

    expect(api.calls).toEqual([]);
  });
});

describe("on reload", () => {
  it("a marked Application shows the submitted line and no button, Copy Package kept", () => {
    renderBrief(briefWith({ status: "submitted_manually", submitted: { package_version: 1, at: AT } }));

    expect(submittedLine()).toBe(`Submitted · v1 · ${DAY}`);
    expect(markButton()).toBeNull();
    expect(within(footer()).getByRole("button", { name: "Copy Package" })).toBeInTheDocument();
  });
});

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

describe("the Mark as submitted client", () => {
  it("POSTs the named action with the client header and the version pasted, and checks the answer", async () => {
    const { fetcher, sent } = answering(200, { ...OK, data: marked() });

    await expect(markSubmitted(5, 2, fetcher)).resolves.toEqual(marked());
    const [path, init] = sent[0] ?? ["", undefined];
    expect(path).toBe("/api/offers/5/application/mark-submitted");
    expect(init?.method).toBe("POST");
    expect(JSON.parse(String(init?.body))).toEqual({ package_version: 2 });
    expect((init?.headers as Record<string, string>)[CLIENT_HEADER]).toBe(CLIENT_VALUE);
    expect(markSubmittedPath(41)).toBe("/api/offers/41/application/mark-submitted");
  });

  it.each([
    ["no record", "x"],
    ["another status", { ...marked(), status: "interview" }],
    ["an unknown from status", { ...marked(), from_status: "sent" }],
    ["version 0", { ...marked(), package_version: 0 }],
    ["an unreadable time", { ...marked(), at: "later" }],
  ])("refuses %s", async (_, data) => {
    await expect(markSubmitted(5, 2, answering(200, { ...OK, data }).fetcher)).rejects.toMatchObject({
      code: "unreadable",
    });
    expect(isMarkedSubmitted(data)).toBe(false);
  });

  it("passes a 409 refusal through", async () => {
    const refusal = { ok: false, data: null, error: { code: "not_frozen", message: "no package" }, meta: {} };

    await expect(markSubmitted(5, 2, answering(409, refusal).fetcher)).rejects.toMatchObject({
      code: "not_frozen",
      message: "no package",
    });
  });

  it("reads a Brief's Application, and refuses an unknown status or a bad submitted record", () => {
    expect(isBriefView(briefWith(IDENTIFIED))).toBe(true);
    expect(isBriefView(briefWith(null))).toBe(true);
    const bare: Record<string, unknown> = { ...briefWith(null) };
    delete bare["application"];
    expect(isBriefView(bare)).toBe(true);
    expect(isBriefApplication({ status: "identified" })).toBe(true);
    expect(isBriefApplication({ status: "sent", submitted: null })).toBe(false);
    expect(isBriefApplication({ status: "submitted_manually", submitted: { package_version: 0, at: AT } })).toBe(false);
    expect(isBriefApplication("identified")).toBe(false);
    expect(isBriefApplication({ status: "identified", submitted: null, package_version: 3 })).toBe(true);
    expect(isBriefApplication({ status: "identified", submitted: null, package_version: null })).toBe(true);
    expect(isBriefApplication({ status: "identified", submitted: null, package_version: 0 })).toBe(false);
    expect(isBriefApplication({ status: "identified", submitted: null, package_version: "1" })).toBe(false);
    expect(isBriefView(briefWith({ status: "sent" } as unknown as BriefApplication))).toBe(false);
  });

  it("names the statuses the action may start from", () => {
    expect(isMarkable("identified")).toBe(true);
    expect(isMarkable("package_ready")).toBe(true);
    expect(isMarkable("submitted_manually")).toBe(false);
  });
});

describe("the submitted line's day", () => {
  it("is the browser's local day, across midnight, whatever the current year", () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date(2026, 9, 1, 12, 0));
    // 00:30 local on 30 September: in Paris that instant is still 29 September in UTC.
    const justAfterMidnight = new Date(2026, 8, 30, 0, 30).toISOString();
    const justBeforeMidnight = new Date(2026, 8, 30, 23, 30).toISOString();

    expect(localDate(justAfterMidnight)).toBe("2026-09-30");
    expect(localDate(justBeforeMidnight)).toBe("2026-09-30");
    renderBrief(briefWith({ status: "submitted_manually", submitted: { package_version: 1, at: justAfterMidnight } }));

    expect(submittedLine()).toBe("Submitted · v1 · 30 September");
  });
});

describe("a mark made elsewhere", () => {
  it("an illegal_transition refusal reloads the Brief, so the submitted line replaces the button", async () => {
    const onReloadBrief = vi.fn();
    const api = fakeApplication(() => Promise.reject(new ApiRequestError("illegal_transition", "it is already marked as submitted")));
    renderBrief(briefWith(IDENTIFIED), api, { onReloadBrief });

    fireEvent.click(theMarkButton());
    fireEvent.click(theMarkButton());

    await within(footer()).findByRole("alert");
    expect(onReloadBrief).toHaveBeenCalledTimes(1);
  });

  it("a package_changed refusal reloads the Brief, the banner names both versions", async () => {
    const onReloadBrief = vi.fn();
    const message = "the latest frozen package is v3, not v2: copy the package again, paste it, then mark it submitted";
    const api = fakeApplication(() => Promise.reject(new ApiRequestError("package_changed", message)));
    renderBrief(briefWith(IDENTIFIED), api, { onReloadBrief });

    fireEvent.click(theMarkButton());
    fireEvent.click(theMarkButton());

    const banner = await within(footer()).findByRole("alert");
    expect(banner).toHaveTextContent(`Application not marked as submitted: ${message}.`);
    expect(onReloadBrief).toHaveBeenCalledTimes(1);
    expect(api.versions).toEqual([2]);
    expect(submittedLine()).toBeNull();
  });

  it("another refusal does not reload the Brief", async () => {
    const onReloadBrief = vi.fn();
    const api = fakeApplication(() => Promise.reject(new ApiRequestError("not_frozen", "no package")));
    renderBrief(briefWith(IDENTIFIED), api, { onReloadBrief });

    fireEvent.click(theMarkButton());
    fireEvent.click(theMarkButton());

    await within(footer()).findByRole("alert");
    expect(onReloadBrief).not.toHaveBeenCalled();
  });
});

describe("focus and announcements", () => {
  it("the armed label sits in a polite live region; after a mark, focus moves to the status line", async () => {
    renderBrief(briefWith(IDENTIFIED));
    const button = theMarkButton();
    button.focus();

    fireEvent.click(button);
    const label = button.querySelector("[aria-live='polite']");
    expect(label).toHaveTextContent("Confirm submitted");
    fireEvent.click(button);

    const line = await within(footer()).findByRole("status");
    expect(line).toHaveTextContent(`Submitted · v2 · ${DAY}`);
    expect(line).toHaveAttribute("tabindex", "-1");
    expect(document.activeElement).toBe(line);
  });

  it("a line read on reload takes no focus", () => {
    renderBrief(briefWith({ status: "submitted_manually", submitted: { package_version: 1, at: AT } }));

    expect(within(footer()).getByRole("status")).not.toBe(document.activeElement);
  });
});

describe("after a first copy in this session", () => {
  it("the button appears once the copy answers a frozen version", async () => {
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: { writeText: () => Promise.resolve() },
    });
    const frozen: PackageFrozen = {
      block: "--- CV file ---\nC:/cv.docx",
      host_path: "C:/cv.docx",
      pdf_host_path: "C:/cv.pdf",
      package_version: 1,
      created: true,
    };
    renderBrief(briefWith(IDENTIFIED, null), fakeApplication(), {
      packageApi: { copy: () => Promise.resolve(frozen) },
    });
    expect(markButton()).toBeNull();

    fireEvent.click(within(footer()).getByRole("button", { name: "Copy Package" }));

    await waitFor(() => expect(markButton()).not.toBeNull());
    expect(theMarkButton()).toHaveAccessibleName("Mark as submitted");
  });
});

/** A Brief with no current CV (a new CV, a re-hydration, a prompt change), its Application read. */
function briefWithoutCv(application: BriefApplication | null): BriefView {
  return { ...briefWith(application), cv: null, complete: false };
}

describe("without a current CV", () => {
  it("the footer still offers the mark, with Copy Package and the package link from the Offer's number", async () => {
    const api = fakeApplication(() => Promise.resolve(marked({ package_version: 1 })));
    renderBrief(briefWithoutCv({ ...IDENTIFIED, package_version: 1 }), api);

    expect(within(footer()).getByRole("button", { name: "Copy Package" })).toBeInTheDocument();
    expect(footer().querySelector("[data-part='package-version']")?.textContent).toBe("v1");
    expect(within(footer()).getByRole("link")).toHaveAttribute("href", PAGE);

    fireEvent.click(theMarkButton());
    fireEvent.click(theMarkButton());

    await waitFor(() => expect(submittedLine()).toBe(`Submitted · v1 · ${DAY}`));
    expect(api.versions).toEqual([1]);
  });

  it("a marked Application still shows the submitted line", () => {
    renderBrief(
      briefWithoutCv({ status: "submitted_manually", submitted: { package_version: 1, at: AT }, package_version: 1 }),
    );

    expect(submittedLine()).toBe(`Submitted · v1 · ${DAY}`);
    expect(markButton()).toBeNull();
  });

  it.each([
    ["no Application read", null],
    ["no version frozen", { ...IDENTIFIED, package_version: null }],
  ])("there is no footer with %s", (_, application) => {
    renderBrief(briefWithoutCv(application));

    expect(document.querySelector("[data-part='brief-footer']")).toBeNull();
  });
});

describe("the version sent", () => {
  it("a new version shown while armed disarms the confirm: nothing is sent for a version never armed", async () => {
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: { writeText: () => Promise.resolve() },
    });
    const frozen: PackageFrozen = {
      block: "--- CV file ---\nC:/cv.docx",
      host_path: "C:/cv.docx",
      pdf_host_path: "C:/cv.pdf",
      package_version: 3,
      created: true,
    };
    const api = fakeApplication();
    renderBrief(briefWith({ ...IDENTIFIED, package_version: 2 }), api, {
      packageApi: { copy: () => Promise.resolve(frozen) },
    });

    fireEvent.click(theMarkButton());
    expect(theMarkButton()).toHaveTextContent("Confirm submitted");
    fireEvent.click(within(footer()).getByRole("button", { name: "Copy Package" }));
    await waitFor(() => expect(footer().querySelector("[data-part='package-version']")?.textContent).toBe("v3"));

    // The version shows before the disarming effect has run: wait for the label.
    await waitFor(() => expect(theMarkButton()).toHaveTextContent("Mark as submitted"));
    fireEvent.click(theMarkButton());
    await settle();
    expect(api.calls).toEqual([]);
    await waitFor(() => expect(theMarkButton()).toHaveTextContent("Confirm submitted"));
  });

  it("is the one the footer shows as last copied: a copy's newer reply over the read", async () => {
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: { writeText: () => Promise.resolve() },
    });
    const frozen: PackageFrozen = {
      block: "--- CV file ---\nC:/cv.docx",
      host_path: "C:/cv.docx",
      pdf_host_path: "C:/cv.pdf",
      package_version: 3,
      created: true,
    };
    const api = fakeApplication(() => Promise.resolve(marked({ package_version: 3 })));
    renderBrief(briefWith({ ...IDENTIFIED, package_version: 2 }), api, {
      packageApi: { copy: () => Promise.resolve(frozen) },
    });

    fireEvent.click(within(footer()).getByRole("button", { name: "Copy Package" }));
    await waitFor(() => expect(footer().querySelector("[data-part='package-version']")?.textContent).toBe("v3"));
    fireEvent.click(theMarkButton());
    fireEvent.click(theMarkButton());

    await waitFor(() => expect(submittedLine()).toBe(`Submitted · v3 · ${DAY}`));
    expect(api.versions).toEqual([3]);
  });
});
