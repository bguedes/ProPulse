/**
 * Stories 6.5 and 9.5 on the Brief: `Pré-remplir` beside Copy Package, its server-given disabled
 * reasons, its busy state, and the one outcome line with the fields left empty. The line never
 * says the form was sent; `Mark as submitted` stays the only way to record that.
 */
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { registerFlush } from "../src/answers/flush";
import type { ApplicationApi } from "../src/api/application";
import type { FormReadability } from "../src/api/offers";
import type { PackageApi } from "../src/api/package";
import {
  isPrefillOutcome,
  type PrefillApi,
  type PrefillOutcome,
  type PrefillPress,
  type PrefillReadiness,
  type PrefillStep,
  prefillForm,
  prefillPath,
} from "../src/api/prefill";
import { ApplicationBrief } from "../src/components/ApplicationBrief";
import { emptyGroups, newerOutcome, PrefillAction, prefillLine } from "../src/components/PrefillAction";
import { FALLBACK_SENTENCES } from "../src/copy/fallback";
import { NOT_READY, PREFILL_NAME } from "../src/copy/prefill";
import { ToastProvider } from "../src/toast/ToastProvider";
import { briefOf, filledPress, offer } from "./morning-support";
import { type Deferred, deferred } from "./support";

const READABLE: FormReadability = { readable: true, reason: null, board: null };
const NEVER_SENT = /\bsent\b|envoy[ée]e|submitted|soumis\b/i;

function outcome(changes: Partial<PrefillOutcome> = {}): PrefillOutcome {
  return {
    application_id: "01900000-0000-7000-8000-00000000000a",
    package_version: 2,
    status: "ok",
    filled: [
      { reference: "input|id|name", label: "Full name", kind: "text" },
      { reference: "input|id|email", label: "Email", kind: "text" },
      { reference: "input|id|resume", label: "Resume/CV *", kind: "file", file_name: "cv.docx" },
    ],
    declined: [{ reference: "input|id|phone", label: "Phone", reason: "control_changed" }],
    skipped: [
      { label: "Salary expectation", reference: "input|id|salary", reason: "no_value" },
      { label: "Why this team?", reference: "input|id|q2", reason: "over_budget" },
      { label: "Cover letter", reference: "input|id|cover", reason: "not_a_cv_file" },
    ],
    submit_controls: [{ label: "Submit application", kind: "button", touched: false }],
    submit_controls_truncated: false,
    not_attempted: [],
    page_actions: [],
    wall_markers: [],
    handed_over: true,
    at: "2026-10-05T08:00:00.000Z",
    banner: null,
    empty_count: 4,
    ...changes,
  };
}

function action(readiness: PrefillReadiness, api: PrefillApi, latest: PrefillOutcome | null = null, onDone = vi.fn()) {
  render(<PrefillAction displayNo={7} readiness={readiness} latest={latest} api={api} onDone={onDone} />);
  return onDone;
}

describe("the pre-fill action", () => {
  it.each([
    ["form_not_readable", "URL hors des formulaires employeurs"],
    ["not_adapted", "Génère d'abord le dossier."],
    ["generation_running", "Génération en cours"],
    ["already_submitted", "Candidature déjà marquée : rien à pré-remplir"],
  ] as [Exclude<PrefillReadiness, "ready">, string][])("is disabled with the server's reason (%s)", async (readiness, reason) => {
    const prefill = vi.fn<(ref: number, step: PrefillStep) => Promise<PrefillPress>>();
    action(readiness, { prefill });
    const button = screen.getByRole("button", { name: PREFILL_NAME });
    expect(button).toHaveAttribute("aria-disabled", "true");
    expect(button).toHaveAccessibleDescription(reason);
    expect(NOT_READY[readiness]).toBe(reason);
    button.focus();
    expect(button).toHaveFocus();
    await userEvent.setup().keyboard("{Enter}");
    expect(prefill).not.toHaveBeenCalled();
  });

  it("says it opens a window and never submits, is busy while it runs, then shows its outcome", async () => {
    const answer = deferred<PrefillPress>();
    const prefill = vi.fn((_ref: number, _step: PrefillStep) => answer.promise);
    const onDone = action("ready", { prefill });
    const button = screen.getByRole("button", { name: PREFILL_NAME });
    expect(PREFILL_NAME).toMatch(/fenêtre de navigateur/);
    expect(PREFILL_NAME).toMatch(/ne soumet jamais/);
    expect(button).toHaveTextContent("Pré-remplir");

    const user = userEvent.setup();
    button.focus();
    await user.keyboard("{Enter}");
    await waitFor(() => expect(prefill).toHaveBeenCalledWith(7, "read_then_fill"));
    const busy = screen.getByRole("button", { name: "Pré-remplissage…" });
    expect(busy).toHaveAttribute("aria-busy", "true");
    await user.keyboard("{Enter}");
    expect(prefill).toHaveBeenCalledTimes(1);

    answer.resolve(filledPress(outcome()));
    const line = await screen.findByRole("status");
    expect(line).toHaveTextContent(
      "Formulaire pré-rempli (version 2) : 3 champs saisis, 4 laissés vides. Relis-le, puis envoie-le toi-même.",
    );
    expect(line.textContent ?? "").not.toMatch(NEVER_SENT);
    const declined = within(screen.getByRole("list", { name: "Refusés par le navigateur" }));
    expect(declined.getAllByRole("listitem").map((item) => item.textContent)).toEqual([
      "Phone : champ changé depuis la lecture",
    ]);
    const skipped = within(screen.getByRole("list", { name: "Laissés vides" }));
    expect(skipped.getAllByRole("listitem").map((item) => item.textContent)).toEqual([
      "Salary expectation : pas de valeur",
      "Why this team? : trop long pour le champ",
      "Cover letter : fichier autre que le CV",
    ]);
    expect(onDone).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("button", { name: PREFILL_NAME })).toHaveAttribute("aria-disabled", "false");
  });

  it("shows the latest outcome on reload, before any press", () => {
    action("ready", { prefill: vi.fn() }, outcome({ package_version: 1 }));
    expect(screen.getByRole("status")).toHaveTextContent("Formulaire pré-rempli (version 1)");
  });

  it("names a stop in its banner, what it still typed, and what it never reached", () => {
    const stopped = outcome({
      status: "deadline",
      handed_over: false,
      filled: [{ reference: "input|id|name", label: "Full name", kind: "text" }],
      declined: [],
      not_attempted: [
        { label: "Email", reference: "input|id|email" },
        { label: "Resume/CV *", reference: "input|id|resume" },
      ],
      banner: { kind: "transient", retry: true, open_page: false },
      empty_count: 5,
    });
    expect(prefillLine(stopped)).toBeNull();
    action("ready", { prefill: vi.fn() }, stopped);
    const banner = screen.getByRole("status", { name: "Pré-remplissage : délai dépassé" });
    expect(banner).toHaveTextContent("Délai dépassé.");
    expect(banner).toHaveTextContent("1 champ déjà saisi : relis-le.");
    expect(within(screen.getByRole("list", { name: "Saisis" })).getByText("Full name")).toBeInTheDocument();
    const unreached = within(screen.getByRole("list", { name: "Non atteints" }));
    expect(unreached.getAllByRole("listitem").map((item) => item.textContent)).toEqual([
      "Email : pas atteint avant l'arrêt",
      "Resume/CV * : pas atteint avant l'arrêt",
    ]);
    for (const status of Object.keys(FALLBACK_SENTENCES) as (keyof typeof FALLBACK_SENTENCES)[]) {
      const context = { host: "jobs.lever.co", refusedAs: "linkedin.com", route: "here" as const };
      expect(FALLBACK_SENTENCES[status].prefill(context)).not.toMatch(NEVER_SENT);
    }
  });

  it("never says nothing was typed after a failure the browser did not report", () => {
    const failed = outcome({
      status: "failed",
      handed_over: false,
      filled: [],
      declined: [],
      not_attempted: [{ label: "Email", reference: "input|id|email" }],
      banner: { kind: "transient", retry: false, open_page: true },
      empty_count: 4,
    });
    action("ready", { prefill: vi.fn() }, failed);
    const banner = screen.getByRole("status", { name: "Pré-remplissage : échec inattendu" });
    expect(banner).toHaveTextContent("vérifie la fenêtre");
    expect(banner.textContent ?? "").not.toMatch(/0 champ/);
  });

  it("says one field in the singular", () => {
    const one = outcome({
      status: null,
      handed_over: false,
      filled: [],
      declined: [],
      skipped: [{ label: "Salary", reason: "no_value" }],
      empty_count: 1,
    });
    expect(prefillLine(one)).toBe("Rien à pré-remplir (version 2) : 1 champ laissé vide. Copy Package reste disponible.");
    const ok = outcome({
      filled: [{ reference: "a", label: "A", kind: "text" }],
      declined: [],
      skipped: [{ label: "S", reason: "no_value" }],
      empty_count: 1,
    });
    expect(prefillLine(ok)).toBe(
      "Formulaire pré-rempli (version 2) : 1 champ saisi, 1 laissé vide. Relis-le, puis envoie-le toi-même.",
    );
    expect(emptyGroups(outcome({ declined: [], skipped: [{ label: "", reason: "unlabelled" }] }))).toEqual([
      { heading: "Laissés vides", part: "prefill-skipped", items: ["Champ sans libellé : champ sans libellé"] },
    ]);
  });

  it("shows the newer of its own answer and the Brief's latest", async () => {
    const older = outcome({ package_version: 1, at: "2026-10-05T08:00:00.000Z" });
    const newer = outcome({ package_version: 3, at: "2026-10-05T09:00:00.000Z" });
    expect(newerOutcome(older, newer)).toBe(newer);
    expect(newerOutcome(newer, older)).toBe(newer);
    expect(newerOutcome(null, older)).toBe(older);

    const prefill = vi.fn((_ref: number, _step: PrefillStep) => Promise.resolve(filledPress(older)));
    const { rerender } = render(<PrefillAction displayNo={7} readiness="ready" latest={null} api={{ prefill }} />);
    await userEvent.setup().click(screen.getByRole("button", { name: PREFILL_NAME }));
    await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("(version 1)"));
    rerender(<PrefillAction displayNo={7} readiness="ready" latest={newer} api={{ prefill }} />);
    expect(screen.getByRole("status")).toHaveTextContent("(version 3)");
  });

  it("on a failure reads the Brief again, never says nothing was typed, and retries only while ready", async () => {
    const prefill = vi.fn(() => Promise.reject(new Error("timed out")));
    const onDone = vi.fn();
    const { rerender } = render(
      <PrefillAction displayNo={7} readiness="ready" latest={null} api={{ prefill }} onDone={onDone} />,
    );
    await userEvent.setup().click(screen.getByRole("button", { name: PREFILL_NAME }));
    const banner = await screen.findByText(/Pré-remplissage sans réponse/);
    expect(banner.textContent ?? "").not.toMatch(/non pré-rempli|rien n'a été/i);
    expect(onDone).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("button", { name: /retry|réessayer/i })).toBeInTheDocument();

    rerender(<PrefillAction displayNo={7} readiness="already_submitted" latest={null} api={{ prefill }} onDone={onDone} />);
    expect(screen.queryByRole("button", { name: /retry|réessayer/i })).toBeNull();
  });

  it("sends a pending edit before the POST, and proceeds when a flush fails", async () => {
    const log: string[] = [];
    const pending: Deferred<void> = deferred();
    const unregister = registerFlush(async () => {
      await pending.promise;
      log.push("flushed");
    });
    const unregisterFailing = registerFlush(() => Promise.reject(new Error("save failed")));
    const prefill = vi.fn((_ref: number, _step: PrefillStep) => {
      log.push("post");
      return Promise.resolve(filledPress(outcome()));
    });
    try {
      action("ready", { prefill });
      fireEvent.click(screen.getByRole("button", { name: PREFILL_NAME }));
      await act(async () => {
        await Promise.resolve();
      });
      expect(prefill).not.toHaveBeenCalled();
      pending.resolve();
      await waitFor(() => expect(prefill).toHaveBeenCalledWith(7, "read_then_fill"));
      expect(log).toEqual(["flushed", "post"]);
    } finally {
      unregister();
      unregisterFailing();
    }
  });
});

describe("the pre-fill request", () => {
  it("posts to its path and checks the answer", async () => {
    const fetcher = vi.fn((_input: string, _init?: RequestInit) =>
      Promise.resolve(
        new Response(JSON.stringify({ ok: true, data: filledPress(outcome()), error: null, meta: {} }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      ),
    );

    const answered = await prefillForm(7, "read_then_fill", fetcher);

    expect(answered.prefill?.package_version).toBe(2);
    expect(fetcher.mock.calls[0]?.[0]).toBe(prefillPath(7));
    expect(prefillPath(7, "fill")).toBe("/api/offers/7/form/prefill?step=fill");
    expect(fetcher.mock.calls[0]?.[1]?.method).toBe("POST");
  });

  it("refuses an answer that hands over a window without an ok fill, or an unknown reason", () => {
    expect(isPrefillOutcome(outcome())).toBe(true);
    expect(isPrefillOutcome(outcome({ status: "captcha", handed_over: true }))).toBe(false);
    expect(isPrefillOutcome({ ...outcome(), skipped: [{ label: "x", reason: "guessed" }] })).toBe(false);
    expect(isPrefillOutcome({ ...outcome(), status: "submitted" })).toBe(false);
  });
});

describe("the Brief footer", () => {
  it("holds the action beside Copy Package and keeps Mark as submitted unchanged", async () => {
    const row = offer(5, { hydration: "pasted", apply_url: "https://jobs.lever.co/acme/1", form_readability: READABLE });
    const brief = briefOf(row, {
      prefill_readiness: "ready",
      latest_prefill: outcome({ package_version: 1 }),
      application: { status: "identified", submitted: null, package_version: 1 },
    });
    const packageApi: PackageApi = { copy: vi.fn() };
    const applicationApi: ApplicationApi = { markSubmitted: vi.fn() };
    const prefill = vi.fn((_ref: number, _step: PrefillStep) => Promise.resolve(filledPress(outcome({ package_version: 1 }))));
    const onReloadBrief = vi.fn();
    render(
      <ToastProvider>
        <ApplicationBrief
          offer={row}
          brief={brief}
          briefError={null}
          onReloadBrief={onReloadBrief}
          dreamError={null}
          onToggleDream={vi.fn()}
          packageApi={packageApi}
          applicationApi={applicationApi}
          prefillApi={{ prefill }}
        />
      </ToastProvider>,
    );

    const footer = within(document.querySelector("[data-part='brief-footer']") as HTMLElement);
    expect(footer.getByRole("button", { name: "Copy Package" })).toBeInTheDocument();
    expect(footer.getByRole("button", { name: PREFILL_NAME })).toBeInTheDocument();
    expect(footer.getByRole("button", { name: "Mark as submitted" })).toBeInTheDocument();
    expect(footer.getAllByRole("status")[0]).toHaveTextContent("Formulaire pré-rempli (version 1)");

    await userEvent.setup().click(footer.getByRole("button", { name: PREFILL_NAME }));

    await waitFor(() => expect(onReloadBrief).toHaveBeenCalled());
    expect(prefill).toHaveBeenCalledWith(5, "read_then_fill");
    expect(packageApi.copy).not.toHaveBeenCalled();
    expect(applicationApi.markSubmitted).not.toHaveBeenCalled();
    expect(footer.getByRole("button", { name: "Mark as submitted" })).toBeInTheDocument();
  });
});
