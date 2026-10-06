/**
 * Story 9.5 on the Brief: one `Pré-remplir` reads the form, then fills it. A read that found new
 * questions drafts them and stops: the generation panel follows that job, then the button reads
 * `Remplir le formulaire`, the review notice counts the new drafts and the answers grid marks
 * them. A read that did not end `ok` is its 6.6 banner; without a package the button waits; no
 * window opens but on a press; `Relire le formulaire` stays as the secondary read.
 */
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import type { AnswerView } from "../src/api/answers";
import type { ApplicationApi } from "../src/api/application";
import type { FormRead } from "../src/api/formRead";
import type { EventSourceLike, GenerationApi, JobStarted, JobView } from "../src/api/jobs";
import type { FormReadability } from "../src/api/offers";
import type { PackageApi } from "../src/api/package";
import {
  isPrefillPress,
  type PrefillPress,
  type PrefillStep,
  READINESS_SET,
} from "../src/api/prefill";
import { ApplicationBrief } from "../src/components/ApplicationBrief";
import { FormReadAction } from "../src/components/FormReadAction";
import { PrefillAction } from "../src/components/PrefillAction";
import { READ_FORM, READ_FORM_AGAIN } from "../src/copy/formRead";
import {
  DRAFTING_FAILED,
  DRAFTING_LINE,
  FILL_FORM,
  FILL_FORM_NAME,
  NEW_DRAFT,
  NOT_READY,
  PREFILL,
  PREFILL_NAME,
  PRESS_RUNNING,
  reviewNotice,
} from "../src/copy/prefill";
import { ToastProvider } from "../src/toast/ToastProvider";
import { SERVER_BANNERS } from "./fallback-support";
import { briefOf, filledPress, offer, readOk } from "./morning-support";
import { deferred } from "./support";

const READABLE: FormReadability = { readable: true, reason: null, board: null };
const JOB = "01900000-0000-7000-8000-00000000b001";
const QUESTION = "What would you change in our stack?";
const OTHER = "Why this team?";

function outcomeOk() {
  return {
    application_id: "01900000-0000-7000-8000-00000000000a",
    package_version: 1,
    status: "ok" as const,
    filled: [{ reference: "input|id|name", label: "Full name", kind: "text" as const }],
    declined: [],
    skipped: [],
    not_attempted: [],
    submit_controls: [],
    submit_controls_truncated: false,
    page_actions: [],
    wall_markers: [],
    handed_over: true,
    at: "2026-10-06T08:00:00.000Z",
    banner: null,
    empty_count: 0,
  };
}

function drafting(): PrefillPress {
  return { step: "read_then_fill", result: "drafting", read: readOk(), prefill: null, job_id: JOB, joined: false, queued_after: false };
}

function stoppedRead(): FormRead {
  return {
    ...readOk(),
    status: "login_required",
    stored: false,
    banner: SERVER_BANNERS.login_required,
    wall_markers: ["password_field"],
  };
}

describe("the one Pré-remplir press", () => {
  it("asks for the read then the fill, and says a window opens and nothing is submitted", async () => {
    const prefill = vi.fn((_ref: number, _step: PrefillStep) => Promise.resolve(filledPress(outcomeOk())));
    render(<PrefillAction displayNo={7} readiness="ready" latest={null} api={{ prefill }} />);
    const button = screen.getByRole("button", { name: PREFILL_NAME });
    expect(button).toHaveTextContent(PREFILL);
    expect(PREFILL_NAME).toMatch(/lit le formulaire puis le remplit/);
    expect(PREFILL_NAME).toMatch(/ne soumet jamais/);
    expect(prefill).not.toHaveBeenCalled(); // rendering opens nothing

    await userEvent.setup().click(button);

    await waitFor(() => expect(prefill).toHaveBeenCalledWith(7, "read_then_fill"));
    expect(await screen.findByText(/Formulaire pré-rempli \(version 1\)/)).toBeInTheDocument();
  });

  it("stops for new questions: the job is handed to the panel, nothing filled, then Remplir le formulaire", async () => {
    const onDrafting = vi.fn();
    const onDone = vi.fn();
    const prefill = vi.fn((_ref: number, _step: PrefillStep) => Promise.resolve(drafting()));
    const view = (step: PrefillStep, drafted: string[] | null, readiness: "ready" | "generation_running" = "ready") => (
      <PrefillAction
        displayNo={7}
        readiness={readiness}
        latest={null}
        api={{ prefill }}
        onDone={onDone}
        step={step}
        review={drafted === null ? null : { drafted }}
        onDrafting={onDrafting}
      />
    );
    const { rerender } = render(view("read_then_fill", null));
    const user = userEvent.setup();

    await user.click(screen.getByRole("button", { name: PREFILL_NAME }));

    await waitFor(() => expect(onDrafting).toHaveBeenCalledWith(JOB));
    expect(screen.getByText(DRAFTING_LINE)).toBeInTheDocument();
    expect(document.querySelector("[data-part='prefill-outcome']")).toBeNull();
    expect(onDone).toHaveBeenCalledTimes(1);

    rerender(view("read_then_fill", null, "generation_running")); // the job runs: the button waits
    expect(screen.getByRole("button", { name: PREFILL_NAME })).toHaveAttribute("aria-disabled", "true");

    rerender(view("fill", [QUESTION, OTHER])); // the job ended: the server names the review
    const fill = screen.getByRole("button", { name: FILL_FORM_NAME });
    expect(fill).toHaveTextContent(FILL_FORM);
    expect(screen.getByText(reviewNotice(2))).toBeInTheDocument();
    expect(reviewNotice(2)).toBe("2 nouvelles questions rédigées : relis-les avant de remplir.");
    expect(reviewNotice(1)).toBe("1 nouvelle question rédigée : relis-les avant de remplir.");
    expect(screen.queryByText(DRAFTING_LINE)).toBeNull();
    expect(prefill).toHaveBeenCalledTimes(1); // the fill starts only on the next click

    prefill.mockImplementation(() =>
      Promise.resolve({ step: "fill", result: "filled", read: null, prefill: outcomeOk(), job_id: null, joined: false, queued_after: false }),
    );
    await user.click(fill);

    await waitFor(() => expect(prefill).toHaveBeenLastCalledWith(7, "fill"));
    expect(await screen.findByText(/Formulaire pré-rempli \(version 1\)/)).toBeInTheDocument();
  });

  it("shows a read that did not end ok as its banner, at this point, and fills nothing", async () => {
    const prefill = vi.fn((_ref: number, _step: PrefillStep) =>
      Promise.resolve<PrefillPress>({
        step: "read_then_fill",
        result: "read_stopped",
        read: stoppedRead(),
        prefill: null,
        job_id: null,
        joined: false,
        queued_after: false,
      }),
    );
    render(<PrefillAction displayNo={7} readiness="ready" latest={null} api={{ prefill }} applyUrl="https://jobs.lever.co/acme/1" />);

    await userEvent.setup().click(screen.getByRole("button", { name: PREFILL_NAME }));

    const stop = await waitFor(() => {
      const found = document.querySelector<HTMLElement>("[data-part='prefill-read-stop']");
      expect(found).not.toBeNull();
      return found as HTMLElement;
    });
    const banner = within(stop).getByRole("status");
    expect(banner).toHaveAttribute("data-status", "login_required");
    expect(banner).toHaveTextContent(/Connexion requise/);
    expect(document.querySelector("[data-part='prefill-outcome']")).toBeNull();
  });

  it("is disabled with Génère d'abord le dossier. without a package, and never says form_not_read", () => {
    const prefill = vi.fn();
    render(<PrefillAction displayNo={7} readiness="not_adapted" latest={null} api={{ prefill }} />);
    const button = screen.getByRole("button", { name: PREFILL_NAME });
    expect(button).toHaveAttribute("aria-disabled", "true");
    expect(button).toHaveAccessibleDescription("Génère d'abord le dossier.");
    expect(Object.keys(READINESS_SET)).not.toContain("form_not_read");
    expect(Object.keys(NOT_READY)).not.toContain("form_not_read");
  });

  it("checks that each press result carries what it names", () => {
    expect(isPrefillPress(filledPress(outcomeOk()))).toBe(true);
    expect(isPrefillPress(drafting())).toBe(true);
    expect(isPrefillPress({ ...drafting(), job_id: null })).toBe(false);
    expect(isPrefillPress({ ...filledPress(outcomeOk()), prefill: null })).toBe(false);
    expect(isPrefillPress({ step: "read_then_fill", result: "read_stopped", read: null, prefill: null })).toBe(false);
    // A press that reused the latest read (after a failed drafting) answers no read.
    expect(isPrefillPress({ ...drafting(), read: null })).toBe(true);
    expect(isPrefillPress({ step: "fill", result: "filled", read: null, prefill: outcomeOk(), job_id: null, joined: false, queued_after: false })).toBe(true);
  });
});

describe("the secondary read", () => {
  it("is Lire le formulaire before the first read and Relire le formulaire after", () => {
    const { rerender } = render(
      <FormReadAction displayNo={7} readability={READABLE} observed={false} onRead={vi.fn()} api={vi.fn()} />,
    );
    expect(screen.getByRole("button", { name: /^Lire le formulaire/ })).toHaveTextContent(READ_FORM);
    rerender(<FormReadAction displayNo={7} readability={READABLE} observed onRead={vi.fn()} api={vi.fn()} />);
    expect(screen.getByRole("button", { name: /Relire le formulaire/ })).toHaveTextContent(READ_FORM_AGAIN);
  });

  it("waits, saying Pré-remplissage en cours, while a press runs", async () => {
    const api = vi.fn();
    render(<FormReadAction displayNo={7} readability={READABLE} observed onRead={vi.fn()} api={api} pressing />);
    const button = screen.getByRole("button", { name: /Relire le formulaire/ });
    expect(button).toHaveAttribute("aria-disabled", "true");
    expect(button).toHaveAccessibleDescription(PRESS_RUNNING);
    await userEvent.setup().click(button);
    expect(api).not.toHaveBeenCalled();
  });
});

describe("after a drafting press", () => {
  it("names a failed drafting, and the drafting line ends once the followed job finished", async () => {
    const prefill = vi.fn((_ref: number, _step: PrefillStep) => Promise.resolve(drafting()));
    const view = (job: { job_id: string; status: string } | null, failed = false) => (
      <PrefillAction displayNo={7} readiness="ready" latest={null} api={{ prefill }} job={job} draftingFailed={failed} />
    );
    const { rerender } = render(view(null));
    await userEvent.setup().click(screen.getByRole("button", { name: PREFILL_NAME }));
    expect(await screen.findByText(DRAFTING_LINE)).toBeInTheDocument();

    rerender(view({ job_id: JOB, status: "finished" })); // ended before the Brief named a step
    expect(screen.queryByText(DRAFTING_LINE)).toBeNull();

    rerender(view({ job_id: JOB, status: "finished" }, true));
    expect(screen.getByText(DRAFTING_FAILED)).toBeInTheDocument();
    expect(DRAFTING_FAILED).toBe("La rédaction des nouvelles questions a échoué : réessaie ou rédige-les toi-même.");
  });

  it("shows no earlier outcome after a drafting or stopped press", async () => {
    const earlier = { ...outcomeOk(), at: "2020-01-01T00:00:00.000Z" };
    const prefill = vi.fn((_ref: number, _step: PrefillStep) => Promise.resolve(drafting()));
    render(<PrefillAction displayNo={7} readiness="ready" latest={earlier} api={{ prefill }} />);
    expect(screen.getByText(/Formulaire pré-rempli \(version 1\)/)).toBeInTheDocument();

    await userEvent.setup().click(screen.getByRole("button", { name: PREFILL_NAME }));

    await waitFor(() => expect(screen.queryByText(/Formulaire pré-rempli/)).toBeNull());
  });

  it("drops a stopped read once the Brief brings a newer outcome", async () => {
    const prefill = vi.fn((_ref: number, _step: PrefillStep) =>
      Promise.resolve<PrefillPress>({
        step: "read_then_fill",
        result: "read_stopped",
        read: stoppedRead(),
        prefill: null,
        job_id: null,
        joined: false,
        queued_after: false,
      }),
    );
    const { rerender } = render(<PrefillAction displayNo={7} readiness="ready" latest={null} api={{ prefill }} />);
    await userEvent.setup().click(screen.getByRole("button", { name: PREFILL_NAME }));
    await waitFor(() => expect(document.querySelector("[data-part='prefill-read-stop']")).not.toBeNull());

    const newer = { ...outcomeOk(), at: new Date(Date.now() + 60_000).toISOString() };
    rerender(<PrefillAction displayNo={7} readiness="ready" latest={newer} api={{ prefill }} />);

    expect(document.querySelector("[data-part='prefill-read-stop']")).toBeNull();
  });
});

function quietStream(): EventSourceLike {
  return { readyState: 1, onmessage: null, onerror: null, addEventListener: () => undefined, close: () => undefined };
}

function generationApi(followed: string[]): GenerationApi {
  return {
    start: (ref, _force, scope) => {
      const started: JobStarted = {
        job_id: JOB,
        created: true,
        display_no: ref,
        force_ignored: false,
        scope: scope ?? "full",
        joined: false,
        queued_after: false,
      };
      return Promise.resolve(started);
    },
    read: () => new Promise<JobView>(() => undefined),
    follow: (jobId) => {
      followed.push(jobId);
      return quietStream();
    },
  };
}

function answer(field: string): AnswerView {
  return {
    field,
    char_budget: 500,
    draft: "A drafted answer.",
    edited: false,
    text: "A drafted answer.",
    over_budget: false,
    tone_violations: [],
    language_mismatch: null,
    draft_changed: false,
    invented_claims: [],
    claim_check: "passed",
    asked: true,
    stale: false,
    question_changed: false,
  };
}

function renderBrief(prefill: (ref: number, step: PrefillStep) => Promise<PrefillPress>, followed: string[], review: string[] | null) {
  const row = offer(5, { hydration: "pasted", apply_url: "https://jobs.lever.co/acme/1", form_readability: READABLE });
  const brief = briefOf(row, {
    prefill_readiness: "ready",
    prefill_step: review === null ? "read_then_fill" : "fill",
    prefill_review: review === null ? null : { drafted: review },
    application: { status: "identified", submitted: null, package_version: 1 },
    answers: { views: [answer(QUESTION), answer(OTHER)], marker: null },
  });
  const packageApi: PackageApi = { copy: vi.fn() };
  const applicationApi: ApplicationApi = { markSubmitted: vi.fn() };
  render(
    <ToastProvider>
      <ApplicationBrief
        offer={row}
        brief={brief}
        briefError={null}
        onReloadBrief={vi.fn()}
        dreamError={null}
        onToggleDream={vi.fn()}
        generation={generationApi(followed)}
        answers={{ save: () => new Promise(() => undefined), clear: () => new Promise(() => undefined) }}
        packageApi={packageApi}
        applicationApi={applicationApi}
        prefillApi={{ prefill }}
        navigate={vi.fn()}
      />
    </ToastProvider>,
  );
}

describe("the Brief", () => {
  it("opens no window when it renders, and follows the drafting job a press started", async () => {
    const followed: string[] = [];
    const answered = deferred<PrefillPress>();
    const prefill = vi.fn((_ref: number, _step: PrefillStep) => answered.promise);
    renderBrief(prefill, followed, null);
    expect(prefill).not.toHaveBeenCalled();
    expect(followed).toEqual([]);

    const footer = within(document.querySelector("[data-part='brief-footer']") as HTMLElement);
    await userEvent.setup().click(footer.getByRole("button", { name: PREFILL_NAME }));
    answered.resolve(drafting());

    await waitFor(() => expect(followed).toEqual([JOB]));
    expect(prefill).toHaveBeenCalledWith(5, "read_then_fill");
  });

  it("marks the new drafts and asks for their review before Remplir le formulaire", () => {
    renderBrief(vi.fn(), [], [QUESTION]);
    const marks = [...document.querySelectorAll("[data-part='new-draft-mark']")];
    expect(marks).toHaveLength(1);
    expect(marks[0]?.closest("[data-part='answer-cell']")).toHaveTextContent(QUESTION);
    expect(marks[0]).toHaveTextContent(NEW_DRAFT);
    const footer = within(document.querySelector("[data-part='brief-footer']") as HTMLElement);
    expect(footer.getByRole("button", { name: FILL_FORM_NAME })).toBeInTheDocument();
    expect(footer.getByText(reviewNotice(1))).toBeInTheDocument();
  });
});

describe("the Brief during a press", () => {
  it("keeps the field panel's read waiting until the press ends", async () => {
    const answered = deferred<PrefillPress>();
    const prefill = vi.fn((_ref: number, _step: PrefillStep) => answered.promise);
    renderBrief(prefill, [], null);
    const footer = within(document.querySelector("[data-part='brief-footer']") as HTMLElement);

    await userEvent.setup().click(footer.getByRole("button", { name: PREFILL_NAME }));

    const read = await screen.findByRole("button", { name: /Lire le formulaire|Relire le formulaire/ });
    await waitFor(() => expect(read).toHaveAttribute("aria-disabled", "true"));
    expect(read).toHaveAccessibleDescription(PRESS_RUNNING);
    answered.resolve(filledPress(outcomeOk()));
    await waitFor(() => expect(read).toHaveAttribute("aria-disabled", "false"));
  });
});
