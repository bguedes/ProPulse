/**
 * Story 9.2: regenerating the answers redoes only the answers. While the Brief reads
 * `answers_stale`, the package offers `Régénérer les réponses` first and `Generate again`
 * second; a Copy Package or a pre-fill refused `answers_stale` offers the same action in its
 * banner, and it starts an answers-only job (`?scope=answers`) followed by the panel.
 */
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import type { AnswerView } from "../src/api/answers";
import type { BriefView } from "../src/api/brief";
import { ApiRequestError, type Fetcher } from "../src/api/http";
import {
  type EventSourceLike,
  type GenerationApi,
  generatePath,
  isOfferJob,
  type JobScope,
  type JobStarted,
  type JobView,
  startGeneration,
} from "../src/api/jobs";
import type { AtsTarget, OfferDetail as Offer } from "../src/api/offers";
import type { PackageApi } from "../src/api/package";
import type { PrefillApi } from "../src/api/prefill";
import { ApplicationBrief } from "../src/components/ApplicationBrief";
import { GenerationPanel } from "../src/components/GenerationPanel";
import { OpenAnswersGrid } from "../src/components/OpenAnswersGrid";
import { PrefillAction } from "../src/components/PrefillAction";
import { ANSWERS_STALE_REFUSAL } from "../src/copy/brief";
import type { FormRead } from "../src/api/formRead";
import { FieldAnticipationPanel } from "../src/components/FieldAnticipationPanel";
import {
  ANSWERS_STALE_NOTICE,
  GENERATE_AGAIN,
  GENERATE_AGAIN_SECONDARY,
  JOINED_ANSWERS,
  JOINED_FULL,
  QUESTION_CHANGED,
  REGENERATE_ANSWERS,
  REGENERATE_REQUESTED,
  SCORE_PENDING,
} from "../src/copy/offers";
import { ToastProvider } from "../src/toast/ToastProvider";
import { briefOf, expectedField, offer } from "./morning-support";
import { deferred } from "./support";

const JOB_ID = "01900000-0000-7000-8000-00000000a001";
const NEW_JOB = "01900000-0000-7000-8000-00000000a002";
const STALE_MESSAGE = "Offer #5's answers were drafted for another language or other questions";

function finished(): JobView {
  return {
    job_id: JOB_ID,
    offer_id: "01900000-0000-7000-8000-000000000005",
    display_no: 5,
    url: "/offers/5/package",
    status: "finished",
    result: "ok",
    reason: null,
    force: false,
    scope: "full",
    summary: {
      cache_hit: false,
      tone_flags: 0,
      keyword_flags: 0,
      answers: 2,
      answer_flags: 0,
      answers_unchecked: 0,
      answers_drafted: 2,
      answers_kept: 0,
      answer_flags_new: 0,
      cost_capped: false,
      adapt_rejected: false,
      answers_result: "ok",
      answers_reason: null,
    },
    created_at: "2026-09-30T08:00:00.000Z",
    finished_at: "2026-09-30T08:01:00.000Z",
    events: [],
  };
}

function quietStream(): EventSourceLike {
  return {
    readyState: 1,
    onmessage: null,
    onerror: null,
    addEventListener: () => undefined,
    close: () => undefined,
  };
}

interface Recording extends GenerationApi {
  started: [number, boolean, JobScope | undefined][];
}

function recordingApi(): Recording {
  const api: Recording = {
    started: [],
    start: (ref, force, scope) => {
      api.started.push([ref, force, scope]);
      const started: JobStarted = {
        job_id: NEW_JOB,
        created: true,
        display_no: ref,
        force_ignored: false,
        scope: scope ?? "full",
        joined: false,
        queued_after: false,
      };
      return Promise.resolve(started);
    },
    read: () => Promise.resolve(finished()),
    follow: () => quietStream(),
  };
  return api;
}

const DONE_JOB = { job_id: JOB_ID, status: "finished", result: "ok", scope: "full" } as const;

// ------------------------------------------------------------------ the generation panel

describe("the ready package while the answers are stale", () => {
  it("offers Régénérer les réponses first, then Generate again, and starts an answers job", async () => {
    const api = recordingApi();
    render(<GenerationPanel displayNo={5} job={DONE_JOB} api={api} answersStale />);

    const regenerate = await screen.findByRole("button", { name: REGENERATE_ANSWERS });
    const again = screen.getByRole("button", { name: GENERATE_AGAIN });
    expect(regenerate.compareDocumentPosition(again) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(screen.getByText(ANSWERS_STALE_NOTICE)).toBeInTheDocument();
    expect(screen.getByText(GENERATE_AGAIN_SECONDARY)).toBeInTheDocument();

    await userEvent.click(regenerate);

    expect(api.started).toEqual([[5, false, "answers"]]);
    await waitFor(() => expect(screen.queryByRole("button", { name: REGENERATE_ANSWERS })).toBeNull());
  });

  it("keeps Generate again forced, CV and answers, as the second action", async () => {
    const api = recordingApi();
    render(<GenerationPanel displayNo={5} job={DONE_JOB} api={api} answersStale />);

    await userEvent.click(await screen.findByRole("button", { name: GENERATE_AGAIN }));

    expect(api.started).toEqual([[5, true, "full"]]);
  });

  it("offers only Generate again while the answers are current", async () => {
    render(<GenerationPanel displayNo={5} job={DONE_JOB} api={recordingApi()} />);

    expect(await screen.findByRole("button", { name: GENERATE_AGAIN })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: REGENERATE_ANSWERS })).toBeNull();
    expect(screen.queryByText(ANSWERS_STALE_NOTICE)).toBeNull();
  });
});

// ------------------------------------------------------------------ the Brief's refusals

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
      ats: "lever",
      recognised: true,
      source: "observed",
      registry_version: "1",
      fallback: false,
      fields: [expectedField("First name", { value: "Alex" })],
    },
    job: DONE_JOB,
    answers: [],
  });
}

function staleBrief(changes: Partial<BriefView> = {}): BriefView {
  return {
    ...briefOf(hydrated()),
    cv: {
      cv_document: {
        header: { name: "Alex Example", headline: "Architect", location_text: "", contacts: [] },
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
    answers_stale: true,
    prefill_readiness: "ready",
    ...changes,
  };
}

function refusingPackage(): PackageApi {
  return { copy: () => Promise.reject(new ApiRequestError("answers_stale", STALE_MESSAGE)) };
}

function refusingPrefill(): PrefillApi {
  return { prefill: () => Promise.reject(new ApiRequestError("answers_stale", STALE_MESSAGE)) };
}

function renderBrief(api: Recording, brief: BriefView, prefill: PrefillApi = refusingPrefill()) {
  return render(
    <ToastProvider>
      <ApplicationBrief
        offer={hydrated()}
        brief={brief}
        briefError={null}
        onReloadBrief={vi.fn()}
        dreamError={null}
        onToggleDream={vi.fn()}
        generation={api}
        navigate={vi.fn()}
        answers={{ save: () => new Promise(() => undefined), clear: () => new Promise(() => undefined) }}
        packageApi={refusingPackage()}
        prefillApi={prefill}
      />
    </ToastProvider>,
  );
}

function footer(): HTMLElement {
  const found = document.querySelector<HTMLElement>("[data-part='brief-footer']");
  if (found === null) throw new Error("no footer");
  return found;
}

describe("the Brief's answers_stale refusals", () => {
  it("passes the Brief's answers_stale to the panel", async () => {
    renderBrief(recordingApi(), staleBrief());

    const panel = document.querySelector<HTMLElement>("[data-part='generation-panel']");
    if (panel === null) throw new Error("no panel");
    expect(await within(panel).findByRole("button", { name: REGENERATE_ANSWERS })).toBeInTheDocument();
  });

  it("a Copy Package refused answers_stale offers Régénérer les réponses, which starts the answers job", async () => {
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: { writeText: () => Promise.resolve() },
    });
    const api = recordingApi();
    renderBrief(api, staleBrief({ answers_stale: false }));
    await screen.findByRole("button", { name: GENERATE_AGAIN });

    fireEvent.click(within(footer()).getByRole("button", { name: /^Copy Package$/ }));

    const banner = await within(footer()).findByRole("alert");
    expect(banner).toHaveTextContent(ANSWERS_STALE_REFUSAL);
    expect(within(banner).queryByRole("button", { name: GENERATE_AGAIN })).toBeNull();
    await userEvent.click(within(banner).getByRole("button", { name: REGENERATE_ANSWERS }));

    expect(api.started).toEqual([[5, false, "answers"]]);
    await waitFor(() => expect(within(footer()).queryByRole("alert")).toBeNull());
  });

  it("a pre-fill refused answers_stale offers Régénérer les réponses too", async () => {
    const regenerate = vi.fn(() => Promise.resolve<string | null>(null));
    render(
      <PrefillAction
        displayNo={5}
        readiness="ready"
        latest={null}
        api={refusingPrefill()}
        onRegenerateAnswers={regenerate}
      />,
    );

    await userEvent.click(screen.getByRole("button", { name: /pré-remplir/i }));

    const banner = await screen.findByRole("alert");
    expect(banner).toHaveTextContent(ANSWERS_STALE_REFUSAL);
    await userEvent.click(within(banner).getByRole("button", { name: REGENERATE_ANSWERS }));
    expect(regenerate).toHaveBeenCalledTimes(1);
    await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
  });

  it("a pre-fill in the Brief starts the panel's answers job from that banner", async () => {
    const api = recordingApi();
    renderBrief(api, staleBrief({ answers_stale: false }));
    await screen.findByRole("button", { name: GENERATE_AGAIN });

    await userEvent.click(within(footer()).getByRole("button", { name: /pré-remplir/i }));
    const banner = await within(footer()).findByRole("alert");
    await act(async () => {
      fireEvent.click(within(banner).getByRole("button", { name: REGENERATE_ANSWERS }));
      await Promise.resolve();
    });

    expect(api.started).toEqual([[5, false, "answers"]]);
  });
});

// ------------------------------------------------------------------ a changed question

function answer(field: string, changes: Partial<AnswerView> = {}): AnswerView {
  return {
    field,
    char_budget: 300,
    draft: "A new draft.",
    edited: true,
    text: "My own words.",
    over_budget: false,
    tone_violations: [],
    language_mismatch: null,
    draft_changed: true,
    invented_claims: [],
    claim_check: null,
    asked: true,
    stale: false,
    question_changed: false,
    ...changes,
  };
}

describe("an edit whose question changed", () => {
  it("is kept and flagged question modifiée; another edit is not", () => {
    render(
      <OpenAnswersGrid
        displayNo={5}
        answers={[answer("Why this team?", { question_changed: true }), answer("Why us?")]}
        targetLanguage="en"
        api={{ save: () => new Promise(() => undefined), clear: () => new Promise(() => undefined) }}
      />,
    );

    expect(screen.getAllByText(QUESTION_CHANGED)).toHaveLength(1);
    expect(screen.getAllByDisplayValue("My own words.")).toHaveLength(2);
  });
});

// ------------------------------------------------------------------ the request

describe("the answers-only start", () => {
  it("posts ?scope=answers, never forced", async () => {
    const urls: string[] = [];
    const fetcher: Fetcher = (input) => {
      urls.push(String(input));
      return Promise.resolve(
        new Response(
          JSON.stringify({
            ok: true,
            data: { job_id: NEW_JOB, created: true, display_no: 5, force_ignored: false, scope: "answers" },
            error: null,
          }),
          { status: 202, headers: { "Content-Type": "application/json" } },
        ),
      );
    };

    const started = await startGeneration(5, false, fetcher, "answers");

    expect(urls).toEqual(["/api/offers/5/generate?scope=answers"]);
    expect(started.scope).toBe("answers");
    expect(generatePath(5, true, "answers")).toBe("/api/offers/5/generate?scope=answers");
    expect(generatePath(5, true)).toBe("/api/offers/5/generate?force=true");
  });

  it("reads a job of either scope, and refuses an unknown one", () => {
    expect(isOfferJob({ job_id: JOB_ID, status: "queued", scope: "answers" })).toBe(true);
    expect(isOfferJob({ job_id: JOB_ID, status: "queued" })).toBe(true);
    expect(isOfferJob({ job_id: JOB_ID, status: "queued", scope: "cv" })).toBe(false);
  });
});

// ------------------------------------------------------------------ review folds (9.2)

function answersJob(changes: Partial<JobView> = {}): JobView {
  return { ...finished(), scope: "answers", ...changes };
}

/** A recording API whose read answers `view`, and whose start joins a job of `joins` when set. */
function apiReading(view: JobView, joins: JobScope | null = null): Recording {
  const api = recordingApi();
  api.read = () => Promise.resolve(view);
  api.start = (ref, force, scope) => {
    api.started.push([ref, force, scope]);
    return Promise.resolve({
      job_id: NEW_JOB,
      created: joins === null,
      display_no: ref,
      force_ignored: false,
      scope: joins ?? scope ?? "full",
      joined: false,
      queued_after: false,
    });
  };
  return api;
}

describe("an answers-only job in the panel", () => {
  it("counts the answers drafted and kept", async () => {
    const view = answersJob({
      summary: { ...finished().summary, answers: 3, answers_drafted: 1, answers_kept: 2 },
    });
    render(<GenerationPanel displayNo={5} job={{ ...DONE_JOB, scope: "answers" }} api={apiReading(view)} />);

    expect(await screen.findByText(/1 réponse rédigée, 2 conservées/)).toBeInTheDocument();
  });

  it("lands a degraded job with stored answers in the ready state, its note saying why", async () => {
    const view = answersJob({
      result: "degraded",
      reason: "the cost cap refused the claim check",
      summary: {
        ...finished().summary,
        answers: 2,
        answers_unchecked: 2,
        answers_result: "degraded",
        answers_reason: "the cost cap refused the claim check",
      },
    });
    render(<GenerationPanel displayNo={5} job={{ ...DONE_JOB, scope: "answers" }} api={apiReading(view)} />);

    expect(await screen.findByRole("button", { name: GENERATE_AGAIN })).toBeInTheDocument();
    expect(document.querySelector("[data-part='answers-note']")).not.toBeNull();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("retries an ended answers-only job as an answers-only job", async () => {
    const api = apiReading(answersJob({ result: "failed", reason: "the drafter failed" }));
    render(<GenerationPanel displayNo={5} job={{ ...DONE_JOB, scope: "answers", result: "failed" }} api={api} />);

    const banner = await screen.findByRole("alert");
    await userEvent.click(within(banner).getByRole("button"));

    expect(api.started).toEqual([[5, false, "answers"]]);
  });

  it("offers Régénérer les réponses when an answers-only job could not be followed", async () => {
    const api = recordingApi();
    api.read = () => Promise.reject(new Error("the app stopped answering"));
    render(<GenerationPanel displayNo={5} job={{ ...DONE_JOB, scope: "answers" }} api={api} />);

    await userEvent.click(await screen.findByRole("button", { name: REGENERATE_ANSWERS }));

    expect(api.started).toEqual([[5, false, "answers"]]);
  });

  it("says when a start joined a full generation in flight", async () => {
    const api = apiReading(finished(), "full");
    render(<GenerationPanel displayNo={5} job={DONE_JOB} api={api} answersStale />);

    await userEvent.click(await screen.findByRole("button", { name: REGENERATE_ANSWERS }));

    expect(await screen.findByText(JOINED_FULL)).toBeInTheDocument();
  });

  it("says when a full start joined an answers-only job in flight", async () => {
    const api = apiReading(finished(), "answers");
    render(<GenerationPanel displayNo={5} job={DONE_JOB} api={api} />);

    await userEvent.click(await screen.findByRole("button", { name: GENERATE_AGAIN }));

    expect(await screen.findByText(JOINED_ANSWERS)).toBeInTheDocument();
  });
});

function staleHolder(): Promise<HTMLElement> {
  fireEvent.click(within(footer()).getByRole("button", { name: /^Copy Package$/ }));
  return within(footer())
    .findByText(ANSWERS_STALE_REFUSAL)
    .then((text) => text.closest("[data-part='regenerate-banner']") as HTMLElement);
}

function stubClipboard(): void {
  Object.defineProperty(navigator, "clipboard", {
    configurable: true,
    value: { writeText: () => Promise.resolve() },
  });
}

describe("a banner-started regeneration", () => {
  it("respects the panel's gate: the reason is shown, nothing is sent", async () => {
    stubClipboard();
    const api = recordingApi();
    render(
      <ToastProvider>
        <ApplicationBrief
          offer={{ ...hydrated(), generation_readiness: { state: "scoring" } }}
          brief={staleBrief({ answers_stale: false })}
          briefError={null}
          onReloadBrief={vi.fn()}
          dreamError={null}
          onToggleDream={vi.fn()}
          generation={api}
          navigate={vi.fn()}
          answers={{ save: () => new Promise(() => undefined), clear: () => new Promise(() => undefined) }}
          packageApi={refusingPackage()}
          prefillApi={refusingPrefill()}
        />
      </ToastProvider>,
    );

    const holder = await staleHolder();
    await userEvent.click(within(holder).getByRole("button", { name: REGENERATE_ANSWERS }));

    expect(await within(holder).findByText(SCORE_PENDING)).toBeInTheDocument();
    expect(api.started).toEqual([]);
  });

  it("shows its progress until the start resolves, and sends one request for two presses", async () => {
    stubClipboard();
    const pending = deferred<JobStarted>();
    const api = recordingApi();
    api.start = (ref, force, scope) => {
      api.started.push([ref, force, scope]);
      return pending.promise;
    };
    renderBrief(api, staleBrief({ answers_stale: false }));
    await screen.findByRole("button", { name: GENERATE_AGAIN });
    const holder = await staleHolder();

    await userEvent.click(within(holder).getByRole("button", { name: REGENERATE_ANSWERS }));
    expect(within(holder).getByRole("status")).toHaveTextContent(REGENERATE_REQUESTED);
    const panel = document.querySelector<HTMLElement>("[data-part='generation-panel']");
    if (panel === null) throw new Error("no panel");
    await userEvent.click(within(panel).getByRole("button", { name: GENERATE_AGAIN }));

    expect(api.started).toEqual([[5, false, "answers"]]);
    await act(async () => {
      pending.resolve({
        job_id: NEW_JOB,
        created: true,
        display_no: 5,
        force_ignored: false,
        scope: "answers",
        joined: false,
        queued_after: false,
      });
      await pending.promise;
    });
    await waitFor(() => expect(within(footer()).queryByText(ANSWERS_STALE_REFUSAL)).toBeNull());
  });

  it("keeps a refusal near the footer", async () => {
    stubClipboard();
    const api = recordingApi();
    api.start = () => Promise.reject(new ApiRequestError("not_adapted", "Offer #5 is not adapted yet"));
    renderBrief(api, staleBrief({ answers_stale: false }));
    await screen.findByRole("button", { name: GENERATE_AGAIN });
    const holder = await staleHolder();

    await userEvent.click(within(holder).getByRole("button", { name: REGENERATE_ANSWERS }));

    expect(await within(holder).findByText(/Offer #5 is not adapted yet/)).toBeInTheDocument();
  });
});

describe("a form read whose questions changed", () => {
  it("offers Régénérer les réponses in its outcome", async () => {
    const regenerate = vi.fn(() => Promise.resolve<string | null>(null));
    const target: AtsTarget = {
      ats: "lever",
      recognised: true,
      source: "observed",
      registry_version: "1",
      fallback: false,
      observed_host: "jobs.lever.co",
      observed_at: "2026-10-04T22:30:00.000Z",
      fields: [expectedField("Why us?", { confidence: "observed", kind: "open_question", char_budget: 500 })],
    };
    const read = (): Promise<FormRead> =>
      Promise.resolve({
        status: "ok",
        field_list: target,
        stored: true,
        note: "questions_changed",
        wall_markers: [],
        empty_count: 0,
        banner: null,
        remedy_code: null,
      });
    render(
      <ToastProvider>
        <FieldAnticipationPanel
          target={target}
          reading={{
            displayNo: 5,
            readability: { readable: true, reason: null, board: null },
            api: read,
            onRegenerateAnswers: regenerate,
          }}
        />
      </ToastProvider>,
    );

    await userEvent.click(screen.getByRole("button", { name: /formulaire/i }));
    await userEvent.click(await screen.findByRole("button", { name: REGENERATE_ANSWERS }));

    expect(regenerate).toHaveBeenCalledTimes(1);
  });
});
