/**
 * Story 6.6: every read or pre-fill that did not end `ok` is one banner inside its action's block,
 * named by a visible heading, shaped by the server's kind, with its French sentence, its remedy
 * and the affordances the server allows; after the page acted, a pre-fill waits for the user's site
 * check; and the notice over the empty fields says honestly what the fill did.
 */
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { readForm } from "../src/api/formRead";
import { ApiRequestError } from "../src/api/http";
import { isPrefillOutcome, type PrefillOutcome } from "../src/api/prefill";
import { DriverOutcomeBanner } from "../src/components/DriverOutcomeBanner";
import { PrefillAction } from "../src/components/PrefillAction";
import {
  type DriverAction,
  FALLBACK_SENTENCES,
  type FallbackStatus,
  PAGE_ACTED_SENTENCE,
  PAGE_REACTED_SENTENCE,
  REMEDIES,
  remedyText,
  STATUS_WORDS,
} from "../src/copy/fallback";
import { APPLY, fakeCopy, HOST, refusedAs, SERVER_BANNERS, STATUSES, stopped } from "./fallback-support";

function banner(action: DriverAction, status: FallbackStatus, copy = fakeCopy(), onRetry = vi.fn()) {
  render(
    <DriverOutcomeBanner
      action={action}
      status={status}
      banner={SERVER_BANNERS[status]}
      remedyCode={status === "driver_unavailable" ? "channel_invalid" : null}
      wallMarkers={status === "captcha" ? ["challenge_widget", "challenge_frame"] : []}
      refusedAs={refusedAs(status)}
      fresh
      applyUrl={APPLY}
      onRetry={onRetry}
      copy={copy}
    />,
  );
  return { copy, onRetry };
}

function heading(action: DriverAction, status: FallbackStatus): string {
  return `${action === "read" ? "Lecture du formulaire" : "Pré-remplissage"} : ${STATUS_WORDS[status]}`;
}

describe("the driver banner", () => {
  describe.each(["read", "prefill"] as DriverAction[])("after a %s", (action) => {
    it.each(STATUSES)("renders %s with its heading, shape, sentence and affordances", async (status) => {
      const { copy, onRetry } = banner(action, status);
      const kind = SERVER_BANNERS[status].kind;
      const alarm = kind === "danger" || kind === "transient";
      // Only a fresh danger is an alert; every other stop is a polite status.
      const region = screen.getByRole(kind === "danger" ? "alert" : "status", { name: heading(action, status) });
      expect(within(region).getByRole("heading", { name: heading(action, status) })).toBeVisible();
      expect(region).not.toHaveAttribute("aria-label");

      // Never colour alone: the glyph or the notice shape, and the words.
      expect(region).toHaveAttribute("data-kind", kind);
      expect(region.querySelector('[data-part="driver-outcome-glyph"]') === null).toBe(!alarm);
      expect(region.className).toContain(alarm ? "border-l-state-error" : "border-l-text-primary");
      const context = { host: HOST, refusedAs: refusedAs(status), route: "here" as const };
      expect(region).toHaveTextContent(FALLBACK_SENTENCES[status][action](context));
      if (status === "driver_unavailable") {
        expect(region).toHaveTextContent(remedyText(REMEDIES.channel_invalid));
        const codes = [...region.querySelectorAll("code")].map((node) => node.textContent);
        expect(codes).toEqual(["PROPULSE_BROWSER_CHANNEL", "msedge", "chrome"]);
      }
      if (status === "captcha") expect(region).toHaveTextContent("Vu sur la page : défi CAPTCHA visible.");
      if (status === "job_board_refused") {
        expect(region).toHaveTextContent("linkedin.com : jamais automatisé. Colle le paquet dans le formulaire de l'employeur.");
      }
      if (status === "host_refused") expect(region).toHaveTextContent("Colle le paquet dans le formulaire de l'employeur.");

      const retry = within(region).queryByRole("button", { name: "Réessayer" });
      expect(retry !== null).toBe(SERVER_BANNERS[status].retry);
      const link = within(region).getByRole("link", { name: "Ouvrir la page dans mon navigateur" });
      expect(link).toHaveAttribute("href", APPLY);
      expect(link).toHaveAttribute("target", "_blank");
      expect(link).toHaveAttribute("rel", "noopener noreferrer");
      const copyButton = within(region).getByRole("button", { name: "Copier le paquet" });
      expect(within(region).getAllByRole("button").at(-1)).toBe(copyButton);

      // Keyboard: every affordance is reached by Tab, in order, and acts on Enter.
      const user = userEvent.setup();
      for (const target of [retry, link, copyButton].filter((item): item is HTMLElement => item !== null)) {
        await user.tab();
        expect(target).toHaveFocus();
      }
      copyButton.focus();
      await user.keyboard("{Enter}");
      expect(copy.presses).toBe(1);
      if (retry !== null) {
        retry.focus();
        await user.keyboard("{Enter}");
        expect(onRetry).toHaveBeenCalledTimes(1);
      }
    });
  });

  it("offers a retry only on the transient stops", () => {
    for (const status of STATUSES) {
      const { unmount } = render(
        <DriverOutcomeBanner action="prefill" status={status} banner={SERVER_BANNERS[status]} applyUrl={APPLY} onRetry={vi.fn()} />,
      );
      const offered = screen.queryByRole("button", { name: "Réessayer" }) !== null;
      expect(offered).toBe(SERVER_BANNERS[status].kind === "transient");
      unmount();
    }
  });

  it("words a pre-fill's page_acted at full strength and lists what the page did", () => {
    render(
      <DriverOutcomeBanner
        action="prefill"
        status="page_acted"
        banner={SERVER_BANNERS.page_acted}
        pageActions={[
          { kind: "request", method: "POST", host: HOST },
          { kind: "navigation", method: null, host: "" },
          { kind: "popup", method: null, host: "tracker.example.com" },
        ]}
        fresh
        applyUrl={APPLY}
      />,
    );
    const region = screen.getByRole("alert");
    expect(region).toHaveTextContent(PAGE_ACTED_SENTENCE);
    expect(PAGE_ACTED_SENTENCE.endsWith("!")).toBe(true);
    const done = within(within(region).getByRole("list", { name: "Ce que la page a fait" }));
    expect(done.getAllByRole("listitem").map((item) => item.textContent)).toEqual([
      `requête POST vers ${HOST}`,
      "navigation vers une autre page",
      "fenêtre ouverte vers tracker.example.com",
    ]);
  });

  it("says a read's page reacted, never that it may have sent the form", () => {
    render(<DriverOutcomeBanner action="read" status="page_acted" banner={SERVER_BANNERS.page_acted} fresh applyUrl={APPLY} />);
    const region = screen.getByRole("alert");
    expect(region).toHaveTextContent(PAGE_REACTED_SENTENCE);
    expect(region.textContent ?? "").not.toMatch(/peut-être envoyé/);
  });

  it("is a status, with its date and version, once stored", () => {
    render(
      <DriverOutcomeBanner
        action="prefill"
        status="page_acted"
        banner={SERVER_BANNERS.page_acted}
        stamp="Le 2026-10-05 · version 3"
        applyUrl={APPLY}
      />,
    );
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.getByRole("status", { name: heading("prefill", "page_acted") })).toHaveTextContent("Le 2026-10-05 · version 3");
  });

  it("mirrors Copy Package's busy state, and its result inline once pressed here", async () => {
    const { rerender } = render(
      <DriverOutcomeBanner action="read" status="deadline" banner={SERVER_BANNERS.deadline} applyUrl={APPLY} copy={fakeCopy({ busy: true })} />,
    );
    const button = screen.getByRole("button", { name: "Copier le paquet" });
    expect(button).toHaveAttribute("aria-busy", "true");
    expect(button).toHaveAttribute("aria-disabled", "true");

    const failing = fakeCopy();
    rerender(<DriverOutcomeBanner action="read" status="deadline" banner={SERVER_BANNERS.deadline} applyUrl={APPLY} copy={failing} />);
    await userEvent.setup().click(screen.getByRole("button", { name: "Copier le paquet" }));
    rerender(
      <DriverOutcomeBanner
        action="read"
        status="deadline"
        banner={SERVER_BANNERS.deadline}
        applyUrl={APPLY}
        copy={{ ...failing, error: "Package not copied: the store failed." }}
      />,
    );
    expect(screen.getByRole("status")).toHaveTextContent("Package not copied: the store failed.");
    rerender(
      <DriverOutcomeBanner action="read" status="deadline" banner={SERVER_BANNERS.deadline} applyUrl={APPLY} copy={{ ...failing, copied: true }} />,
    );
    expect(screen.getByRole("button", { name: "Paquet copié" })).toBeInTheDocument();
  });

  it("says where the package comes from when it cannot be copied here", () => {
    const { rerender } = render(
      <DriverOutcomeBanner action="read" status="login_required" banner={SERVER_BANNERS.login_required} applyUrl={APPLY} copyRoute="brief" />,
    );
    expect(screen.getByRole("status")).toHaveTextContent("copie le paquet depuis le Brief");
    expect(screen.queryByRole("button", { name: "Copier le paquet" })).toBeNull();
    rerender(
      <DriverOutcomeBanner action="read" status="host_refused" banner={SERVER_BANNERS.host_refused} applyUrl={APPLY} copyRoute="none" />,
    );
    expect(screen.getByRole("status")).toHaveTextContent("Le paquet se copie une fois le CV adapté");
    expect(screen.getByRole("status").textContent ?? "").not.toMatch(/Colle le paquet/);
  });

  it("shows no English remedy, the generic step without a code, and no link off the web", () => {
    render(<DriverOutcomeBanner action="read" status="driver_unavailable" banner={SERVER_BANNERS.driver_unavailable} applyUrl="" />);
    const region = screen.getByRole("status");
    expect(region.textContent ?? "").not.toMatch(/install|start ProPulse|unset/i);
    expect(region).toHaveTextContent("Vérifie que ProPulse et son navigateur tournent");
    expect(screen.queryByRole("link")).toBeNull();
  });
});

function prefillAction(latest: PrefillOutcome, readiness: "ready" | "check_employer_site" = "ready", api = { prefill: vi.fn() }) {
  return render(<PrefillAction displayNo={7} readiness={readiness} latest={latest} api={api} applyUrl={APPLY} copy={fakeCopy()} />);
}

describe("the pre-fill outcome", () => {
  it("names a stored stop, what it typed, and every field it left empty", () => {
    prefillAction(stopped("window_closed"));
    const block = document.querySelector('[data-part="prefill"]') as HTMLElement;
    const region = within(block).getByRole("status", { name: "Pré-remplissage : fenêtre fermée" });
    expect(region).toHaveTextContent("Fenêtre fermée avant la fin.");
    expect(region).toHaveTextContent("1 champ déjà saisi : relis-le.");
    expect(region).toHaveTextContent("Le 2026-10-05 · version 1");
    expect(within(block).getByText("Pré-rempli en partie : 3 champs laissés vides. Complète-les sur la page avant d'envoyer.")).toBeInTheDocument();
    const unreached = within(block).getByRole("list", { name: "Non atteints" });
    expect(within(unreached).getAllByRole("listitem").map((item) => item.textContent)).toEqual([
      "Email : pas atteint avant l'arrêt",
      "Resume/CV * : pas atteint avant l'arrêt",
    ]);
    expect(within(within(block).getByRole("list", { name: "Laissés vides" })).getByText("Salary expectation : pas de valeur")).toBeInTheDocument();
  });

  it("says nothing was typed when nothing was, with the fields to fill", () => {
    prefillAction(stopped("deadline", { filled: [] }));
    expect(screen.getByText("Aucun champ saisi : 3 champs à remplir sur la page.")).toBeInTheDocument();
    expect(screen.queryByText(/Pré-rempli en partie/)).toBeNull();
  });

  it("calls the fields of a failure the browser did not report 'à vérifier', never 'non atteints'", () => {
    const failed = stopped("failed", { filled: [], banner: { ...SERVER_BANNERS.failed, retry: false } });
    prefillAction(failed);
    const region = screen.getByRole("status", { name: "Pré-remplissage : échec inattendu" });
    expect(region).toHaveTextContent("Le navigateur n'a pas dit quels champs il a saisis");
    expect(within(region).queryByRole("button", { name: "Réessayer" })).toBeNull();
    expect(screen.getByText(/3 champs à vérifier dans la fenêtre/)).toBeInTheDocument();
    expect(screen.queryByRole("list", { name: "Non atteints" })).toBeNull();
    expect(within(screen.getByRole("list", { name: "À vérifier" })).getAllByRole("listitem")[0]).toHaveTextContent(
      "Email : à vérifier dans la fenêtre",
    );
  });

  it("after the page acted, asks to check the site first, never to complete and send", () => {
    prefillAction(stopped("page_acted"), "check_employer_site");
    expect(screen.getByText(/Vérifie d'abord sur le site de l'employeur ce que la page a envoyé. 3 champs restaient vides/)).toBeInTheDocument();
    expect(document.body.textContent ?? "").not.toMatch(/Complète-les/);
  });

  it("keeps the pre-fill disabled after the page acted until the user says he checked", async () => {
    const acknowledge = vi.fn((_ref: number) => Promise.resolve(true));
    const prefill = vi.fn();
    const onDone = vi.fn();
    const { rerender } = render(
      <PrefillAction displayNo={7} readiness="check_employer_site" latest={stopped("page_acted")} api={{ prefill, acknowledge }} onDone={onDone} applyUrl={APPLY} />,
    );
    const action = screen.getByRole("button", { name: /Pré-remplir le formulaire/ });
    expect(action).toHaveAttribute("aria-disabled", "true");
    expect(action).toHaveAccessibleDescription("Vérifie d'abord sur le site de l'employeur ce que la page a envoyé");
    const user = userEvent.setup();
    await user.click(action);
    expect(prefill).not.toHaveBeenCalled();
    expect(screen.queryByRole("button", { name: "Réessayer" })).toBeNull();

    await user.click(screen.getByRole("button", { name: "J'ai vérifié sur le site de l'employeur" }));
    await waitFor(() => expect(onDone).toHaveBeenCalledTimes(1));
    expect(acknowledge).toHaveBeenCalledWith(7);

    rerender(<PrefillAction displayNo={7} readiness="ready" latest={stopped("page_acted")} api={{ prefill, acknowledge }} onDone={onDone} applyUrl={APPLY} />);
    expect(screen.queryByRole("button", { name: "J'ai vérifié sur le site de l'employeur" })).toBeNull();
    expect(screen.getByRole("button", { name: /Pré-remplir le formulaire/ })).toHaveAttribute("aria-disabled", "false");
  });

  it("names an acknowledgement that failed, with Réessayer", async () => {
    const acknowledge = vi.fn(() => Promise.reject(new Error("the store failed")));
    render(<PrefillAction displayNo={7} readiness="check_employer_site" latest={stopped("page_acted")} api={{ prefill: vi.fn(), acknowledge }} />);
    await userEvent.setup().click(screen.getByRole("button", { name: "J'ai vérifié sur le site de l'employeur" }));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Vérification non enregistrée : the store failed");
    expect(within(alert).getByRole("button", { name: "Réessayer" })).toBeInTheDocument();
  });

  it("drops a request error once the reloaded outcome explains it, and never retries after page_acted", async () => {
    const prefill = vi.fn(() => Promise.reject(new Error("timed out")));
    const { rerender } = render(<PrefillAction displayNo={7} readiness="ready" latest={null} api={{ prefill }} />);
    await userEvent.setup().click(screen.getByRole("button", { name: /Pré-remplir le formulaire/ }));
    const alert = await screen.findByRole("alert");
    expect(within(alert).getByRole("button", { name: "Réessayer" })).toBeInTheDocument();

    const explained = stopped("page_acted", { at: new Date(Date.now() + 1000).toISOString() });
    rerender(<PrefillAction displayNo={7} readiness="check_employer_site" latest={explained} api={{ prefill }} />);
    expect(screen.queryByText(/Pré-remplissage sans réponse/)).toBeNull();
    // The reloaded outcome answers the press: a fresh danger, announced.
    expect(screen.getByRole("alert", { name: "Pré-remplissage : la page a agi d'elle-même" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Réessayer" })).toBeNull();
  });

  it("keeps a request error without retry while a page_acted outcome is shown", async () => {
    const prefill = vi.fn(() => Promise.reject(new Error("timed out")));
    const { rerender } = render(<PrefillAction displayNo={7} readiness="ready" latest={stopped("page_acted")} api={{ prefill }} />);
    await userEvent.setup().click(screen.getByRole("button", { name: /Pré-remplir le formulaire/ }));
    await screen.findByText(/Pré-remplissage sans réponse/);
    expect(screen.queryByRole("button", { name: "Réessayer" })).toBeNull();
    rerender(<PrefillAction displayNo={7} readiness="ready" latest={stopped("page_acted")} api={{ prefill }} />);
    expect(screen.getByText(/Pré-remplissage sans réponse/)).toBeInTheDocument();
  });

  it("asks to press again when the list was re-read after the freeze, with Réessayer", async () => {
    const prefill = vi.fn(() => Promise.reject(new ApiRequestError("form_changed", "the list changed")));
    render(<PrefillAction displayNo={7} readiness="ready" latest={null} api={{ prefill }} />);
    await userEvent.setup().click(screen.getByRole("button", { name: /Pré-remplir le formulaire/ }));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("La liste a été relue depuis le gel : réessaie.");
    expect(within(alert).getByRole("button", { name: "Réessayer" })).toBeInTheDocument();
  });

  it("lists the browser's refusals in their own group, and keeps an ok fill's line", () => {
    const ok = stopped("deadline", {
      status: "ok",
      handed_over: true,
      not_attempted: [],
      declined: [{ reference: "input|id|email", label: "Email", reason: "control_changed" }],
      banner: null,
    });
    prefillAction(ok);
    expect(screen.getByRole("status")).toHaveTextContent("Formulaire pré-rempli (version 1) : 1 champ saisi, 2 laissés vides.");
    const declined = screen.getByRole("list", { name: "Refusés par le navigateur" });
    expect(within(declined).getByText("Email : champ changé depuis la lecture")).toBeInTheDocument();
    expect(screen.getByText(/Pré-rempli en partie : 2 champs/)).toBeInTheDocument();
  });

  it("shows an ok fill with no empty field as its line alone", () => {
    prefillAction(stopped("deadline", { status: "ok", handed_over: true, not_attempted: [], skipped: [], banner: null }));
    expect(screen.getByRole("status")).toHaveTextContent("1 champ saisi, 0 laissés vides");
    expect(document.querySelector('[data-part="prefill-partial"]')).toBeNull();
  });
});

describe("the wire checks", () => {
  it("refuse a banner on ok, a missing banner on a stop, a wrong count and a retry after page_acted", () => {
    expect(isPrefillOutcome(stopped("page_acted"))).toBe(true);
    expect(isPrefillOutcome(stopped("page_acted", { banner: { kind: "danger", retry: true, open_page: true } }))).toBe(false);
    expect(isPrefillOutcome(stopped("deadline", { banner: null }))).toBe(false);
    expect(isPrefillOutcome({ ...stopped("deadline"), banner: undefined })).toBe(false);
    expect(isPrefillOutcome(stopped("deadline", { status: "ok", handed_over: true }))).toBe(false);
    expect(isPrefillOutcome(stopped("deadline", { status: null, filled: [], banner: SERVER_BANNERS.deadline }))).toBe(false);
    expect(isPrefillOutcome({ ...stopped("deadline"), empty_count: 2 })).toBe(false);
    expect(isPrefillOutcome({ ...stopped("deadline"), remedy_code: "reinstall" })).toBe(false);
  });

  it("refuse a read without its banner, or with one on ok, or leaving fields empty", async () => {
    const answer = (data: object) => (): Promise<Response> =>
      Promise.resolve(new Response(JSON.stringify({ ok: true, data, error: null, meta: {} })));
    const list = { ats: "lever", recognised: true, source: "anticipated", registry_version: "1", fallback: false, fields: [] };
    const base = { field_list: list, stored: false };
    await expect(readForm(7, answer({ ...base, status: "deadline" }))).rejects.toThrow();
    await expect(readForm(7, answer({ ...base, status: "ok", banner: SERVER_BANNERS.deadline }))).rejects.toThrow();
    await expect(readForm(7, answer({ ...base, status: "deadline", banner: SERVER_BANNERS.deadline, empty_count: 1 }))).rejects.toThrow();
    await expect(readForm(7, answer({ ...base, status: "deadline", banner: SERVER_BANNERS.deadline }))).resolves.toMatchObject({
      status: "deadline",
    });
  });
});
