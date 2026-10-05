/**
 * Story 6.6 on the Brief: Copy Package stays whole whatever the driver did, every banner's own
 * `Copier le paquet` is the same press (its error shown in the banner), the employer page is a
 * plain link to the apply URL, and outside the Brief a read banner sends the user to the Brief.
 */
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { BriefView } from "../src/api/brief";
import type { FormRead } from "../src/api/formRead";
import type { OfferDetail as Offer } from "../src/api/offers";
import type { PackageApi, PackageFrozen } from "../src/api/package";
import type { PrefillOutcome } from "../src/api/prefill";
import { ApplicationBrief } from "../src/components/ApplicationBrief";
import { OfferDetail } from "../src/components/OfferDetail";
import { type FallbackStatus, STATUS_WORDS } from "../src/copy/fallback";
import { ToastProvider } from "../src/toast/ToastProvider";
import { APPLY, HOST, NAMES_HOST, refusedAs, SERVER_BANNERS, STATUSES, stopped } from "./fallback-support";
import { briefOf, expectedField, offer } from "./morning-support";

const HOST_PATH = "C:\\Users\\Sam\\ProPulse\\offers\\x\\v1\\Sam Doe - CV.docx";
const BLOCK = "--- First name ---\nSam\n--- Email ---\nsam@example.com\n--- CV file ---\n" + HOST_PATH;

const FROZEN: PackageFrozen = {
  block: BLOCK,
  host_path: HOST_PATH,
  pdf_host_path: HOST_PATH.replace(".docx", ".pdf"),
  package_version: 1,
  created: false,
};

afterEach(() => {
  vi.unstubAllGlobals();
});

function hydrated(): Offer {
  return offer(5, {
    hydration: "pasted",
    title: "Solution Architect",
    company: "Acme",
    apply_url: APPLY,
    form_readability: { readable: true, reason: null, board: null },
    field_list: {
      ats: "greenhouse",
      recognised: true,
      source: "anticipated",
      registry_version: "1",
      fallback: false,
      fields: [expectedField("First name", { value: "Sam" })],
    },
    job: null,
    answers: [],
  });
}

function adapted(latest: PrefillOutcome | null): BriefView {
  return {
    ...briefOf(hydrated()),
    cv: {
      cv_document: {
        header: { name: "Sam Doe", headline: "Architect", location_text: "", contacts: [] },
        summary: ["Architect."],
        experience: [],
        education: [],
        certifications: [],
        languages: [],
      },
      target_language: "en",
      created_at: "2026-09-30T08:00:00Z",
      tone_violations: [],
      missing_keywords: [],
      section_regularity: { checks: 7, passed: 7, score: 1, failed: [] },
      marker: null,
      package_url: "http://127.0.0.1:8000/offers/5/package",
      package_version: 1,
      source: "baseline",
      overridden: false,
      unjudged: false,
    },
    complete: true,
    prefill_readiness: "ready",
    latest_prefill: latest,
  };
}

function readOf(status: FallbackStatus): FormRead {
  return {
    status,
    field_list: hydrated().field_list,
    stored: false,
    banner: SERVER_BANNERS[status],
    remedy_code: null,
    wall_markers: [],
    refused_as: refusedAs(status),
    empty_count: 0,
  };
}

/** A clipboard the test controls; put back after each `userEvent.setup()`, which replaces it. */
function stubbed(writes: string[]): void {
  Object.defineProperty(navigator, "clipboard", {
    configurable: true,
    value: { writeText: (text: string) => (writes.push(text), Promise.resolve()) },
  });
}

function renderBrief(
  brief: BriefView,
  readApi?: (ref: number) => Promise<FormRead>,
  copy: PackageApi["copy"] = () => Promise.resolve(FROZEN),
) {
  return render(
    <ToastProvider>
      <ApplicationBrief
        offer={hydrated()}
        brief={brief}
        briefError={null}
        onReloadBrief={vi.fn()}
        dreamError={null}
        onToggleDream={vi.fn()}
        answers={{ save: () => new Promise(() => undefined), clear: () => new Promise(() => undefined) }}
        packageApi={{ copy }}
        prefillApi={{ prefill: vi.fn() }}
        {...(readApi === undefined ? {} : { formReadApi: readApi })}
      />
    </ToastProvider>,
  );
}

function copyPackageButton(): HTMLElement {
  const footer = document.querySelector<HTMLElement>("[data-part='brief-footer']");
  if (footer === null) throw new Error("no footer");
  return within(footer).getByRole("button", { name: "Copy Package" });
}

async function press(target: HTMLElement, writes: string[]): Promise<void> {
  const user = userEvent.setup();
  stubbed(writes);
  await user.click(target);
}

async function baselineBlock(): Promise<string> {
  const writes: string[] = [];
  const { unmount } = renderBrief(adapted(null));
  await press(copyPackageButton(), writes);
  await waitFor(() => expect(writes).toHaveLength(1));
  unmount();
  return writes[0] ?? "";
}

/** The employer page is a plain link to the apply URL, and the sentence names its host. */
function assertPage(region: HTMLElement, status: FallbackStatus): void {
  if (!SERVER_BANNERS[status].open_page) return;
  expect(within(region).getByRole("link", { name: "Ouvrir la page dans mon navigateur" })).toHaveAttribute("href", APPLY);
  if (NAMES_HOST.has(status)) expect(region).toHaveTextContent(HOST);
}

describe("Copy Package, whatever the driver did", () => {
  it.each(STATUSES)("stays enabled and writes the whole block after a pre-fill that ended %s", async (status) => {
    const expected = await baselineBlock();
    expect(expected).toBe(BLOCK);
    const writes: string[] = [];
    renderBrief(adapted(stopped(status)));
    const button = copyPackageButton();
    expect(button).not.toBeDisabled();
    expect(button).not.toHaveAttribute("aria-disabled", "true");
    await press(button, writes);
    await waitFor(() => expect(writes).toEqual([expected]));

    // The banner's own `Copier le paquet` is the same press: the same freeze and block.
    const footer = document.querySelector<HTMLElement>("[data-part='brief-footer']") as HTMLElement;
    const region = within(footer).getByRole("status", { name: `Pré-remplissage : ${STATUS_WORDS[status]}` });
    assertPage(region, status);
    await press(within(region).getByRole("button", { name: /Copier le paquet|Paquet copié/ }), writes);
    await waitFor(() => expect(writes).toEqual([expected, expected]));
  });

  it.each(STATUSES)("stays enabled and writes the whole block after a read that ended %s", async (status) => {
    const expected = await baselineBlock();
    const writes: string[] = [];
    renderBrief(adapted(null), () => Promise.resolve(readOf(status)));
    await userEvent.setup().click(screen.getByRole("button", { name: /Lire le formulaire/ }));
    const block = document.querySelector<HTMLElement>('[data-part="form-read"]') as HTMLElement;
    const region = await within(block).findByRole(status === "page_acted" ? "alert" : "status", {
      name: `Lecture du formulaire : ${STATUS_WORDS[status]}`,
    });
    assertPage(region, status);
    const button = copyPackageButton();
    expect(button).not.toBeDisabled();
    expect(button).not.toHaveAttribute("aria-disabled", "true");
    await press(button, writes);
    await waitFor(() => expect(writes).toEqual([expected]));
    await press(within(region).getByRole("button", { name: /Copier le paquet|Paquet copié/ }), writes);
    await waitFor(() => expect(writes).toEqual([expected, expected]));
  });

  it("shows a refused copy inside the banner that pressed it", async () => {
    const refused = (): Promise<PackageFrozen> => Promise.reject(new Error("the export failed"));
    renderBrief(adapted(stopped("login_required")), undefined, refused);
    const footer = document.querySelector<HTMLElement>("[data-part='brief-footer']") as HTMLElement;
    const region = within(footer).getByRole("status", { name: "Pré-remplissage : connexion requise" });
    await press(within(region).getByRole("button", { name: "Copier le paquet" }), []);
    await waitFor(() => expect(region.querySelector('[data-part="driver-outcome-copy-error"]')).not.toBeNull());
    expect(region).toHaveTextContent("the export failed");
  });

  it("has no Copier le paquet before a package exists, and says it waits for the CV", async () => {
    renderBrief({ ...briefOf(hydrated()), latest_prefill: null }, () => Promise.resolve(readOf("login_required")));
    expect(document.querySelector("[data-part='brief-footer']")).toBeNull();
    await userEvent.setup().click(screen.getByRole("button", { name: /Lire le formulaire/ }));
    const region = await screen.findByRole("status", { name: "Lecture du formulaire : connexion requise" });
    expect(within(region).queryByRole("button", { name: "Copier le paquet" })).toBeNull();
    expect(region).toHaveTextContent("le paquet se copie une fois le CV adapté");
    assertPage(region, "login_required");
  });
});

describe("a read outside the Brief", () => {
  it("sends the user to the Brief for the package, with the page as a plain link", async () => {
    const body = { ok: true, data: readOf("login_required"), error: null, meta: {} };
    vi.stubGlobal("fetch", vi.fn(() => Promise.resolve(new Response(JSON.stringify(body), { status: 200 }))));
    render(
      <ToastProvider>
        <OfferDetail
          offer={hydrated()}
          error={null}
          dreamError={null}
          onToggleDream={() => undefined}
          onReload={() => undefined}
          hydrating={false}
          hydrateError={null}
          onHydrate={() => undefined}
          generation={{
            start: () => new Promise(() => undefined),
            read: () => new Promise(() => undefined),
            follow: () => ({ readyState: 1, onmessage: null, onerror: null, addEventListener: () => undefined, close: () => undefined }),
          }}
        />
      </ToastProvider>,
    );
    await userEvent.setup().click(screen.getByRole("button", { name: /Lire le formulaire/ }));
    const region = await screen.findByRole("status", { name: "Lecture du formulaire : connexion requise" });
    expect(region).toHaveTextContent("copie le paquet depuis le Brief");
    expect(within(region).queryByRole("button", { name: "Copier le paquet" })).toBeNull();
    assertPage(region, "login_required");
  });
});
