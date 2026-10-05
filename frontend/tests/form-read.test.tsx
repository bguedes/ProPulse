/**
 * Story 6.4 on the field panel: the source line, and the `Lire le formulaire` action with its
 * disabled reasons, its busy state and its one outcome line. Nothing reads a form unless the
 * action is pressed; selecting an Offer sends no read.
 */
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { App } from "../src/App";
import type { FormRead } from "../src/api/formRead";
import { formReadPath, readForm } from "../src/api/formRead";
import { type AtsTarget, type FormReadability, isAtsTarget } from "../src/api/offers";
import { FieldAnticipationPanel, sourceLine } from "../src/components/FieldAnticipationPanel";
import { outcomeLine } from "../src/components/FormReadAction";
import { parisDate } from "../src/components/parisDate";
import { READ_OUTCOMES } from "../src/copy/formRead";
import { morningApi } from "../src/offers/useMorningList";
import { ToastProvider } from "../src/toast/ToastProvider";
import { deferred, fakeSettings, greenOnboarding, osColourScheme } from "./support";
import { expectedField, fakeApp, offer } from "./morning-support";

const READABLE: FormReadability = { readable: true, reason: null, board: null };

function anticipated(): AtsTarget {
  return {
    ats: "lever",
    recognised: true,
    source: "anticipated",
    registry_version: "1",
    fallback: false,
    fields: [expectedField("Full name"), expectedField("Additional information", { kind: "open_question", char_budget: 2000 })],
  };
}

function observed(): AtsTarget {
  const seen = { confidence: "observed" as const, required: true };
  return {
    ats: "lever",
    recognised: true,
    source: "observed",
    registry_version: "1",
    fallback: false,
    observed_host: "jobs.lever.co",
    observed_at: "2026-10-04T22:30:00.000Z",
    fields: [
      expectedField("Full name", seen),
      expectedField("Describe a system you took to production", {
        ...seen,
        kind: "open_question",
        char_budget: 1000,
      }),
      expectedField("Salary expectation", { confidence: "observed", kind: "fact", char_budget: 255, required: false }),
    ],
  };
}

function panel(target: AtsTarget, readability: FormReadability, api?: (ref: number) => Promise<FormRead>) {
  return render(
    <ToastProvider>
      <FieldAnticipationPanel
        target={target}
        reading={{ displayNo: 7, readability, ...(api === undefined ? {} : { api }) }}
      />
    </ToastProvider>,
  );
}

describe("the source line", () => {
  it("names an observed list's host and its Paris date, and an anticipated list's ATS", () => {
    expect(sourceLine(observed())).toBe("Lu sur le formulaire · jobs.lever.co · 2026-10-05");
    expect(sourceLine(anticipated())).toBe("Anticipé d'après le modèle Lever");
    expect(sourceLine({ ...anticipated(), ats: "unknown", recognised: false })).toBeNull();
  });

  it("is shown as text under the header, with requis on a required observed field", async () => {
    panel(observed(), READABLE);
    expect(screen.getByText("Lu sur le formulaire · jobs.lever.co · 2026-10-05")).toBeInTheDocument();
    await userEvent.setup().click(screen.getByRole("button", { name: /3 detected/ }));
    expect(screen.getByText("open question · up to 1000 characters · requis")).toBeInTheDocument();
    expect(screen.getByText("fact · up to 255 characters")).toBeInTheDocument();
  });
});

describe("the read action", () => {
  it.each([
    [{ readable: false, reason: "no_apply_url", board: null }, "Pas d'URL de candidature"],
    [{ readable: false, reason: "job_board", board: "linkedin.com" }, "linkedin.com : jamais automatisé"],
    [{ readable: false, reason: "not_allowlisted", board: null }, "Hôte hors liste des formulaires employeurs"],
  ] as [FormReadability, string][])("is disabled with its reason inline (%o)", async (readability, reason) => {
    const api = vi.fn<(ref: number) => Promise<FormRead>>();
    panel(anticipated(), readability, api);
    const action = screen.getByRole("button", { name: /Lire le formulaire/ });
    expect(action).toHaveAttribute("aria-disabled", "true");
    expect(action).toHaveAccessibleDescription(reason);
    expect(screen.getByText(reason)).toBeInTheDocument();
    action.focus();
    expect(action).toHaveFocus();
    await userEvent.setup().keyboard("{Enter}");
    expect(api).not.toHaveBeenCalled();
  });

  it("says it opens a browser window, is busy while reading, then shows the stored list", async () => {
    const answer = deferred<FormRead>();
    const api = vi.fn((_ref: number) => answer.promise);
    panel(anticipated(), READABLE, api);
    const action = screen.getByRole("button", {
      name: "Lire le formulaire (ouvre une fenêtre de navigateur)",
    });
    expect(screen.getByText("Anticipé d'après le modèle Lever")).toBeInTheDocument();

    const user = userEvent.setup();
    action.focus();
    await user.keyboard("{Enter}");
    expect(api).toHaveBeenCalledWith(7);
    const busy = screen.getByRole("button", { name: "Lecture du formulaire…" });
    expect(busy).toHaveAttribute("aria-busy", "true");
    expect(busy).toHaveAttribute("aria-disabled", "true");
    await user.keyboard("{Enter}");
    expect(api).toHaveBeenCalledTimes(1);

    answer.resolve({ status: "ok", field_list: observed(), stored: true, note: "questions_changed" });
    const status = await outcomeElement();
    expect(status).toHaveTextContent(
      "Formulaire lu : 3 champs, 1 question · les questions ont changé : réponses à régénérer",
    );
    expect(screen.getByText("Lu sur le formulaire · jobs.lever.co · 2026-10-05")).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Relire le formulaire (ouvre une fenêtre de navigateur)" }),
    ).toBeInTheDocument();
  });

  it("names a wall in one line and keeps the anticipated list", async () => {
    panel(anticipated(), READABLE, () => Promise.resolve({ status: "login_required", field_list: anticipated(), stored: false }));
    await userEvent.setup().click(screen.getByRole("button", { name: /Lire le formulaire/ }));
    expect(await outcomeElement()).toHaveTextContent(
      "Connexion requise : liste anticipée conservée",
    );
    expect(screen.getByText("Anticipé d'après le modèle Lever")).toBeInTheDocument();
  });

  it("reports a refused read in its line", async () => {
    panel(anticipated(), READABLE, () => Promise.reject(new Error("the companion did not answer")));
    await userEvent.setup().click(screen.getByRole("button", { name: /Lire le formulaire/ }));
    expect(await outcomeElement()).toHaveTextContent(/^Formulaire non lu : /);
  });

  it("has one outcome line per driver status, keeping the list by its source", () => {
    for (const status of Object.keys(READ_OUTCOMES) as (keyof typeof READ_OUTCOMES)[]) {
      if (status === "ok") continue;
      expect(outcomeLine({ status, field_list: anticipated(), stored: false })).toBe(
        `${READ_OUTCOMES[status]} : liste anticipée conservée`,
      );
      expect(outcomeLine({ status, field_list: observed(), stored: false })).toBe(
        `${READ_OUTCOMES[status]} : liste lue conservée`,
      );
    }
  });

  it.each([
    ["not_kept", "Formulaire lu, rien de retenu : liste anticipée conservée"],
    ["redirected", "La page a mené à un autre formulaire, rien d'enregistré : liste anticipée conservée"],
    ["store_failed", "Formulaire lu, non enregistré : liste anticipée conservée"],
    [null, "Formulaire lu, rien d'enregistré : liste anticipée conservée"],
  ] as const)("says an ok read that stored nothing (%s), without counts", (note, line) => {
    expect(outcomeLine({ status: "ok", field_list: anticipated(), stored: false, note })).toBe(line);
  });

  it("re-reads its surface after a read", async () => {
    const onRead = vi.fn();
    render(
      <ToastProvider>
        <FieldAnticipationPanel
          target={anticipated()}
          reading={{
            displayNo: 7,
            readability: READABLE,
            api: () => Promise.resolve({ status: "ok", field_list: observed(), stored: true }),
            onRead,
          }}
        />
      </ToastProvider>,
    );
    await userEvent.setup().click(screen.getByRole("button", { name: /Lire le formulaire/ }));
    await waitFor(() => expect(onRead).toHaveBeenCalledTimes(1));
    expect(await outcomeElement()).toHaveTextContent("Formulaire lu : 3 champs, 1 question");
  });
});

describe("the client", () => {
  it("posts to the read route with the client header, and checks the answer", async () => {
    const calls: [string, RequestInit | undefined][] = [];
    const fetcher = (input: string, init?: RequestInit): Promise<Response> => {
      calls.push([input, init]);
      const body = { ok: true, data: { status: "ok", field_list: observed(), stored: true }, error: null, meta: {} };
      return Promise.resolve(new Response(JSON.stringify(body), { status: 200 }));
    };
    const read = await readForm(7, fetcher);
    expect(read.status).toBe("ok");
    expect(calls[0]?.[0]).toBe(formReadPath(7));
    expect(calls[0]?.[1]?.method).toBe("POST");
    expect((calls[0]?.[1]?.headers as Record<string, string>)["X-ProPulse-Client"]).toBe("app");
  });

  it("refuses a mixed list", async () => {
    const mixed = { ...observed(), fields: [...observed().fields, expectedField("Email")] };
    const fetcher = (): Promise<Response> =>
      Promise.resolve(
        new Response(JSON.stringify({ ok: true, data: { status: "ok", field_list: mixed, stored: true }, error: null, meta: {} })),
      );
    await expect(readForm(7, fetcher)).rejects.toThrow();
  });
});

describe("selecting an Offer", () => {
  it("sends no read", async () => {
    osColourScheme(false);
    const app = fakeApp([offer(5, { hydration: "pasted", apply_url: "https://jobs.lever.co/acme/1", form_readability: READABLE })]);
    render(<App onboarding={greenOnboarding()} settings={fakeSettings(null)} morning={morningApi(app.fetcher)} />);
    const list = await screen.findByRole("listbox", { name: "Offers" });
    await waitFor(() => expect(within(list).queryAllByRole("option").length).toBeGreaterThan(0));
    await userEvent.setup().click(within(list).getAllByRole("option")[0] as HTMLElement);
    await within(screen.getByRole("main")).findByRole("heading", { level: 2 });
    await screen.findAllByRole("button", { name: /Lire le formulaire/ });
    expect(app.log.some((line) => line.includes("/form/read"))).toBe(false);
  });
});

/** The read's one outcome line (the toast region is a status region too). */
async function outcomeElement(): Promise<HTMLElement> {
  return waitFor(() => {
    const found = document.querySelector<HTMLElement>('[data-part="form-read-outcome"]');
    if (found === null) throw new Error("no outcome line yet");
    expect(found).toHaveAttribute("role", "status");
    return found;
  });
}


describe("the list's own facts", () => {
  it("shows a fallback, an old read and the budgets in words", async () => {
    expect(sourceLine({ ...anticipated(), fallback: true })).toBe(
      "Liste lue illisible pour le moment (stockage) : liste anticipée affichée",
    );
    expect(sourceLine(observed(), new Date("2026-11-20T00:00:00Z"))).toBe(
      "Lu sur le formulaire · jobs.lever.co · 2026-10-05 · relire conseillé",
    );
    expect(sourceLine({ ...observed(), observed_host: "" })).toBe(
      "Lu sur le formulaire · 2026-10-05",
    );
    expect(parisDate("not a date")).toBe("not a date");
    const list = observed();
    const budgeted = {
      ...list,
      fields: [
        { ...list.fields[1]!, budget_observed: true },
        { ...list.fields[2]!, budget_observed: false },
      ],
    };
    panel(budgeted, READABLE);
    await userEvent.setup().click(screen.getByRole("button", { name: /2 detected/ }));
    expect(screen.getByText("limite du formulaire : 1000")).toBeInTheDocument();
    expect(screen.getByText("pas de limite sur le formulaire, 255 par défaut")).toBeInTheDocument();
  });

  it("refuses an observed list without its host or time, and an anticipated one with them", () => {
    expect(isAtsTarget(observed())).toBe(true);
    expect(isAtsTarget({ ...observed(), observed_host: null })).toBe(false);
    expect(isAtsTarget({ ...observed(), observed_at: "yesterday" })).toBe(false);
    expect(isAtsTarget({ ...observed(), fallback: true })).toBe(false);
    expect(isAtsTarget({ ...anticipated(), observed_host: "jobs.lever.co" })).toBe(false);
  });
});
