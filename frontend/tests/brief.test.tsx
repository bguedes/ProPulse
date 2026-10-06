/**
 * Story 3.9B: the Application Brief screen. A hydrated Offer's pane is its Brief, fed by
 * `GET /api/offers/{ref}/brief`: a sticky header, the sections in their fixed order beside a
 * margin of annotations (the model markers, the URLs), a sticky footer with the actions that
 * exist, `Copy section` on every section header, and the stamp only when the package is
 * complete. A snippet-only Offer keeps the detail pane and its paste form.
 */
import { act, render, renderHook, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { App } from "../src/App";
import type { AnswersApi, AnswerView } from "../src/api/answers";
import {
  briefPath,
  type BriefView,
  type CvDocument,
  isBriefView,
  isCvDocument,
  isModelMarker,
  readBrief,
} from "../src/api/brief";
import type { Fetcher } from "../src/api/http";
import type { EventSourceLike, GenerationApi, JobView, OfferJob } from "../src/api/jobs";
import type { AtsTarget, OfferDetail as Offer } from "../src/api/offers";
import { ApplicationBrief } from "../src/components/ApplicationBrief";
import { checkLabel, cvFlags, modelMarker } from "../src/copy/brief";
import { cvPlainLines } from "../src/components/CvPreviewCard";
import { morningApi, useMorningList } from "../src/offers/useMorningList";
import { ToastProvider } from "../src/toast/ToastProvider";
import { briefOf, expectedField, fakeApp, offer } from "./morning-support";
import { deferred, fakeSettings, greenOnboarding, osColourScheme } from "./support";

const JOB_ID = "01900000-0000-7000-8000-00000000b001";
const WHY = "Why this role";
const COVER = "Cover letter / motivation";
const APPLY_URL = "https://boards.greenhouse.io/acme/jobs/5";
const PAGE = "/offers/5/package";
const SECTIONS = [
  "Package",
  "Fit rationale",
  "Adapted CV · excerpt",
  "Open-ended answers",
  "Fields the recruiter form expects",
];

function answer(field: string, text: string): AnswerView {
  return {
    field,
    char_budget: 500,
    draft: text,
    edited: false,
    text,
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

const GREENHOUSE: AtsTarget = {
  ats: "greenhouse",
  recognised: true,
  source: "anticipated",
  registry_version: "1",
  fallback: false,
  fields: [
    expectedField("First name", { value: "Alex" }),
    expectedField("Email", { kind: "contact", value: "" }),
  ],
};

function hydrated(changes: Partial<Offer> = {}): Offer {
  return offer(5, {
    hydration: "pasted",
    title: "Solution Architect",
    company: "Acme",
    apply_url: APPLY_URL,
    score: 91,
    score_band: "high",
    rationale: "Strong RAG match.",
    matched: ["RAG", "OCI"],
    missed: [],
    target_language: "en",
    field_list: GREENHOUSE,
    job: null,
    answers: [answer(WHY, "Because of the data platform."), answer(COVER, "Dear team.")],
    ...changes,
  });
}

const CV_DOCUMENT = {
  header: { name: "Alex Example", headline: "GenAI solution architect", location_text: "", contacts: [] },
  summary: ["Architect."],
  experience: [
    {
      employer: "Oracle",
      role: "Principal Architect",
      period_text: "2019 – 2025",
      technologies: [],
      bullets: ["Built a RAG platform.", "Led pre-sales."],
    },
  ],
  education: [],
  certifications: [],
  languages: [],
};

const SUMMARY = { cache_hit: false, tone_flags: 0, keyword_flags: 0, answers: 0, answer_flags: 0, answers_unchecked: 0, answers_drafted: 0, answers_kept: 0, answer_flags_new: 0, cost_capped: false, adapt_rejected: false };

const LOCAL = { provider: "ollama", model: "qwen3:14b", locality: "local" as const };
const HOSTED = { provider: "anthropic", model: "claude-sonnet", locality: "hosted" as const };

/** The Brief of a complete package: every part filled, every marker set. */
function complete(row: Offer = hydrated(), changes: Partial<BriefView> = {}): BriefView {
  const base = briefOf(row);
  return {
    ...base,
    score: base.score === null || base.score === undefined ? null : { ...base.score, marker: LOCAL },
    cv: {
      cv_document: CV_DOCUMENT,
      target_language: "en",
      created_at: "2026-09-30T08:00:00Z",
      tone_violations: [{ rule: "banned_phrase", phrase: "leverage", detail: "" }],
      missing_keywords: ["Kubernetes"],
      section_regularity: { checks: 7, passed: 6, score: 6 / 7, failed: ["summary"] },
      marker: HOSTED,
      package_url: `http://127.0.0.1:8000${PAGE}`,
      source: "baseline",
      overridden: false,
      unjudged: false,
    },
    answers: { views: row.answers ?? [], marker: LOCAL },
    complete: true,
    ...changes,
  };
}

function idleGeneration(): GenerationApi {
  const never = (): Promise<never> => new Promise(() => undefined);
  return {
    start: never,
    read: never,
    follow: () => new FakeStream(),
  };
}

class FakeStream implements EventSourceLike {
  readyState = 1;
  onmessage: ((event: MessageEvent) => void) | null = null;
  onerror: ((event: Event) => void) | null = null;
  private readonly listeners = new Map<string, (() => void)[]>();

  addEventListener(type: string, listener: () => void): void {
    this.listeners.set(type, [...(this.listeners.get(type) ?? []), listener]);
  }

  close(): void {
    this.readyState = 2;
  }

  end(): void {
    act(() => {
      for (const listener of this.listeners.get("end") ?? []) listener();
    });
  }
}

interface Rendered {
  onReloadBrief: ReturnType<typeof vi.fn>;
  navigate: ReturnType<typeof vi.fn>;
  onToggleDream: ReturnType<typeof vi.fn>;
  onGenerated: ReturnType<typeof vi.fn>;
}

function renderBrief(
  row: Offer,
  brief: BriefView | null,
  {
    briefError = null as string | null,
    generation = idleGeneration(),
    dreamError = null as string | null,
    refreshError = null as string | null,
  } = {},
): Rendered {
  const onReloadBrief = vi.fn();
  const navigate = vi.fn();
  const onToggleDream = vi.fn();
  const onGenerated = vi.fn();
  const answers: AnswersApi = {
    save: (_, field, text) => Promise.resolve({ ...answer(field, text), edited: true }),
    clear: (_, field) => Promise.resolve(answer(field, "")),
  };
  render(
    <ToastProvider>
      <ApplicationBrief
        offer={row}
        brief={brief}
        briefError={briefError}
        onReloadBrief={onReloadBrief}
        dreamError={dreamError}
        onToggleDream={onToggleDream}
        generation={generation}
        navigate={navigate}
        onGenerated={onGenerated}
        refreshError={refreshError}
        answers={answers}
      />
    </ToastProvider>,
  );
  return { onReloadBrief, navigate, onToggleDream, onGenerated };
}

function theBrief(): HTMLElement {
  return screen.getByRole("region", { name: "Solution Architect" });
}

function section(name: string): HTMLElement {
  return within(theBrief()).getByRole("region", { name });
}

function sectionNames(): string[] {
  return within(theBrief())
    .getAllByRole("region")
    .map((region) => {
      const id = region.getAttribute("aria-labelledby") ?? "";
      return document.getElementById(id)?.textContent ?? "";
    });
}

/** The margin annotations of the row that holds `region`. */
function marginOf(region: HTMLElement): HTMLElement {
  const row = region.closest("[data-part='brief-row']");
  const margin = row?.querySelector<HTMLElement>("[data-part='brief-margin']");
  if (margin === null || margin === undefined) throw new Error("no margin beside this section");
  return margin;
}

describe("the complete Brief", () => {
  it("is a region labelled by the Offer title, with the sections in their fixed order", () => {
    renderBrief(hydrated(), complete());

    expect(theBrief().tagName).toBe("SECTION");
    expect(sectionNames()).toEqual(SECTIONS);
    for (const name of SECTIONS) {
      expect(within(section(name)).getByRole("heading", { level: 3, name })).toBeInTheDocument();
    }
  });

  it("renders nothing at all for the Ensemble summary and the cover letter", () => {
    renderBrief(hydrated(), complete());

    expect(within(theBrief()).queryByRole("region", { name: /Ensemble|cover letter/i })).toBeNull();
    expect(theBrief()).not.toHaveTextContent(/Ensemble summary/);
    // The header, the five sections and the footer: no row for the two absent sections.
    expect(theBrief().querySelectorAll("[data-part='brief-row']")).toHaveLength(SECTIONS.length + 2);
  });

  it("carries the header: file line, title, company and location, facts, dream toggle", () => {
    renderBrief(hydrated(), complete());
    const header = theBrief().querySelector<HTMLElement>("[data-part='brief-header']");
    if (header === null) throw new Error("no header");

    expect(header).toHaveClass("sticky", "top-0");
    expect(header).toHaveTextContent("Application Brief · File № 005");
    expect(within(header).getByRole("heading", { level: 2, name: "Solution Architect" })).toBeInTheDocument();
    expect(header).toHaveTextContent("Acme · Paris");
    const facts = header.querySelector("[data-part='facts']");
    expect(facts).toHaveTextContent("Relevance 91 / 100");
    expect(facts).toHaveTextContent("LinkedIn");
    expect(facts).toHaveTextContent("ATS: Greenhouse");
    expect(facts).toHaveTextContent("baseline adaptation");
    expect(within(header).getByRole("button", { name: "Dream file" })).toHaveAttribute("aria-pressed", "false");
  });

  it("puts the listing and apply URLs in the header's margin, as mono links to a new tab (9.1)", () => {
    renderBrief(hydrated(), complete());
    const header = theBrief().querySelector<HTMLElement>("[data-part='brief-header']");
    const listing = header?.querySelector<HTMLElement>("[data-part='listing-url']");
    const apply = header?.querySelector<HTMLElement>("[data-part='apply-url']");
    if (!listing || !apply) throw new Error("no URL in the margin");

    for (const [part, url] of [
      [listing, "https://www.linkedin.com/jobs/view/5"],
      [apply, APPLY_URL],
    ] as const) {
      const link = within(part).getByRole("link", { name: url });
      expect(link).toHaveAttribute("href", url);
      expect(link).toHaveAttribute("target", "_blank");
      expect(link).toHaveAttribute("rel", "noopener noreferrer");
      expect(link.closest("p")).toHaveClass("font-mono");
      expect(within(part).getByRole("button", { name: `Copier ${url}` })).toHaveTextContent("copier");
    }
  });

  it("names the target ATS as unrecognised when the host matched none", () => {
    const row = hydrated({
      field_list: { ...GREENHOUSE, ats: "unknown", recognised: false },
      apply_url: null,
    });
    renderBrief(row, complete(row));

    expect(theBrief().querySelector("[data-part='facts']")).toHaveTextContent("ATS: unrecognised");
    expect(theBrief().querySelector("[data-part='apply-url']")).toBeNull();
  });

  it("marks every model-produced section with its model, provider and locality", () => {
    renderBrief(hydrated(), complete());

    expect(marginOf(section("Fit rationale"))).toHaveTextContent("qwen3:14b · ollama · local");
    expect(marginOf(section("Adapted CV · excerpt"))).toHaveTextContent("claude-sonnet · anthropic · hosted");
    expect(marginOf(section("Open-ended answers"))).toHaveTextContent("qwen3:14b · ollama · local");
    expect(marginOf(section("Fields the recruiter form expects")).textContent).toBe("");
  });

  it("shows the fit rationale: score, band, rationale, matched and missed", () => {
    renderBrief(hydrated(), complete());
    const fit = section("Fit rationale");

    expect(fit).toHaveTextContent("Score 91 / 100 · high");
    expect(fit).toHaveTextContent("Strong RAG match.");
    expect(fit).toHaveTextContent("Matched: RAG, OCI");
    expect(fit).toHaveTextContent("Missed: none");
  });

  it("shows the adapted CV in its card, the § glyphs hidden, then its flags and structure", () => {
    renderBrief(hydrated(), complete());
    const cv = section("Adapted CV · excerpt");
    const card = cv.querySelector<HTMLElement>("[data-part='cv-preview-card']");
    if (card === null) throw new Error("no card");

    expect(card).toHaveClass("bg-surface-card", "border-text-annotation");
    expect(card.querySelector("[data-part='cv-tab']")).toHaveTextContent("baseline · adapted");
    expect(card).toHaveTextContent("Alex Example");
    expect(card).toHaveTextContent("GenAI solution architect");
    expect(within(card).getByText("Principal Architect")).toHaveClass("font-bold");
    expect(within(card).getByText("Oracle · 2019 – 2025")).toHaveClass("italic");
    const glyphs = card.querySelectorAll("[data-part='section-glyph']");
    expect(glyphs).toHaveLength(2);
    for (const glyph of glyphs) {
      expect(glyph).toHaveAttribute("aria-hidden", "true");
      expect(glyph).toHaveTextContent("§");
    }
    expect(card.querySelector("[data-part='cv-caption']")).toHaveTextContent(
      "Adapted for: Solution Architect at Acme · baseline adaptation, no Judge weighting yet",
    );
    const meta = cv.querySelector<HTMLElement>("[data-part='cv-meta']");
    expect(meta).toHaveTextContent("1 tone flag · 1 keyword flag");
    expect(meta).toHaveTextContent("Structure: 6/7 standard checks");
    const lists = [...(meta?.querySelectorAll("[data-part='cv-list']") ?? [])].map((list) => list.textContent);
    expect(lists).toEqual([
      "Tone flagsbanned phrase: leverage",
      "Missing keywordsKubernetes",
      "Failed:a summary",
    ]);
    expect(within(cv).queryByRole("alert")).toBeNull();
  });

  it("stamps it HUMAN · IN · LOOP, the text read and the decoration hidden", () => {
    renderBrief(hydrated(), complete());
    const stamp = theBrief().querySelector<HTMLElement>("[data-part='stamp']");
    if (stamp === null) throw new Error("no stamp");

    expect(stamp).toHaveTextContent("HUMAN · IN · LOOP");
    expect(stamp).toHaveClass("-rotate-4");
    expect(stamp.querySelector("[aria-hidden='true']")).toHaveClass("border-accent-signal");
    expect(within(theBrief()).getByText("HUMAN · IN · LOOP").closest("[aria-hidden]")).toBeNull();
  });

  it("holds the package link in the sticky footer, which flushes before it leaves", async () => {
    const { navigate } = renderBrief(hydrated(), complete());
    const footer = theBrief().querySelector<HTMLElement>("[data-part='brief-footer']");
    if (footer === null) throw new Error("no footer");

    expect(footer).toHaveClass("sticky", "bottom-0");
    const link = within(footer).getByRole("link", { name: "Open the package" });
    expect(link).toHaveAttribute("href", PAGE);
    expect(within(footer).getAllByRole("button").map((button) => button.textContent)).toEqual(["Copy Package", "Pré-remplir le formulaire"]);
    await userEvent.click(link);
    await waitFor(() => expect(navigate).toHaveBeenCalledWith(PAGE));
    // The panel no longer carries its own copy of the link.
    expect(within(section("Package")).queryByRole("link")).toBeNull();
  });

  it("offers no action that does not exist yet", () => {
    renderBrief(hydrated(), complete());

    expect(within(theBrief()).getByRole("button", { name: "Copy Package" })).toBeInTheDocument();
    // Mark as submitted needs a frozen package and a markable Application; Export ZIP is later.
    expect(within(theBrief()).queryByRole("button", { name: /Mark as submitted|Export ZIP/i })).toBeNull();
  });

  it("offers Mark as submitted once a package is frozen, and never Export ZIP", () => {
    const brief = complete();
    if (brief.cv === null || brief.cv === undefined) throw new Error("no CV");
    renderBrief(hydrated(), {
      ...brief,
      cv: { ...brief.cv, package_version: 1 },
      application: { status: "identified", submitted: null },
    });

    expect(within(theBrief()).getByRole("button", { name: "Mark as submitted" })).toBeInTheDocument();
    expect(within(theBrief()).queryByRole("button", { name: /Export ZIP/i })).toBeNull();
  });
});

describe("the states", () => {
  it("while generating: the panel's skeletons and live line, and no stamp", () => {
    const running: OfferJob = { job_id: JOB_ID, status: "running", result: null, scope: "full" };
    const row = hydrated({ job: running });
    renderBrief(row, complete(row, { complete: false, job: { ...running, summary: SUMMARY } }));

    expect(within(section("Package")).getByTestId("generation-skeleton")).toBeInTheDocument();
    expect(section("Package").querySelector("[aria-live='polite']")).toHaveTextContent("Generation running.");
    expect(theBrief().querySelector("[data-part='stamp']")).toBeNull();
  });

  it("withholds the stamp while a job is followed, even over a Brief read as complete", () => {
    const running: OfferJob = { job_id: JOB_ID, status: "running", result: null, scope: "full" };
    const row = hydrated({ job: running });
    renderBrief(row, complete(row));

    expect(within(section("Package")).getByTestId("generation-skeleton")).toBeInTheDocument();
    expect(theBrief().querySelector("[data-part='stamp']")).toBeNull();
  });

  it("before any generation: the panel idle, no CV yet, no stamp, no footer", () => {
    const row = hydrated({ answers: null });
    renderBrief(row, briefOf(row));

    expect(within(section("Package")).getByRole("button", { name: "Generate package" })).toBeInTheDocument();
    expect(section("Adapted CV · excerpt")).toHaveTextContent("No adapted CV yet: generate the package to write one.");
    expect(marginOf(section("Adapted CV · excerpt")).textContent).toBe("");
    // The section keeps its place in the fixed order, saying why it is empty.
    expect(sectionNames()).toEqual(SECTIONS);
    expect(section("Open-ended answers")).toHaveTextContent(
      "No answers drafted yet: generate the package to draft them.",
    );
    expect(theBrief().querySelector("[data-part='stamp']")).toBeNull();
    expect(theBrief().querySelector("[data-part='brief-footer']")).toBeNull();
  });

  it("a rejection: a banner naming the failed checks, with the package link, and no card", async () => {
    const row = hydrated();
    const { navigate } = renderBrief(
      row,
      briefOf(row, {
        rejection: {
          claims_failed: true,
          detected_language: "fr",
          findings: 2,
          drops: 1,
          package_url: PAGE,
        },
      }),
    );
    const cv = section("Adapted CV · excerpt");

    expect(within(cv).getByRole("alert")).toHaveTextContent(
      "Adapted CV rejected: claim check (2 invented, 1 dropped); language check (written in French). The package page quotes them.",
    );
    expect(cv.querySelector("[data-part='cv-preview-card']")).toBeNull();
    await userEvent.click(within(cv).getByRole("link", { name: "Open the package" }));
    await waitFor(() => expect(navigate).toHaveBeenCalledWith(PAGE));
  });

  it("a rejection whose link is not a package page shows the banner alone", () => {
    const row = hydrated();
    renderBrief(
      row,
      briefOf(row, {
        rejection: { claims_failed: false, detected_language: "fr", findings: 0, drops: 0, package_url: "javascript:alert(1)" },
      }),
    );

    expect(within(section("Adapted CV · excerpt")).getByRole("alert")).toHaveTextContent("language check (written in French)");
    expect(within(section("Adapted CV · excerpt")).queryByRole("link")).toBeNull();
  });

  it("a missing marker reads `model not recorded`", () => {
    const row = hydrated();
    const brief = complete(row);
    renderBrief(row, {
      ...brief,
      score: brief.score === null || brief.score === undefined ? null : { ...brief.score, marker: null },
    });

    expect(marginOf(section("Fit rationale"))).toHaveTextContent("model not recorded");
  });

  it("an unscored Offer says so, with no marker", () => {
    const row = hydrated({ score: null, score_band: null });
    renderBrief(row, briefOf(row));

    expect(section("Fit rationale")).toHaveTextContent("Not scored yet: the Scorer has not rated this Offer.");
    expect(marginOf(section("Fit rationale")).textContent).toBe("");
  });

  it("a failed read: a banner whose retry reads it again, the header and panel kept", async () => {
    const { onReloadBrief } = renderBrief(hydrated(), null, {
      briefError: "Application Brief not loaded: the encrypted store failed.",
    });

    const banner = within(theBrief()).getByRole("alert");
    expect(banner).toHaveTextContent("Application Brief not loaded: the encrypted store failed.");
    expect(within(theBrief()).getByRole("region", { name: "Package" })).toBeInTheDocument();
    await userEvent.click(within(banner).getByRole("button", { name: "Retry" }));
    expect(onReloadBrief).toHaveBeenCalledTimes(1);
    expect(within(theBrief()).queryByRole("region", { name: "Fit rationale" })).toBeNull();
  });
});

describe("Copy section", () => {
  it("is on every section header, always visible", () => {
    renderBrief(hydrated(), complete());

    for (const name of SECTIONS.slice(1)) {
      const button = within(section(name)).getByRole("button", { name: `Copy section ${name}` });
      expect(button).toHaveTextContent("Copy section");
      expect(button.className).not.toMatch(/hover:(?:block|flex|visible|opacity)/);
    }
  });

  it.each([
    [
      "Open-ended answers",
      `--- Open-ended answers ---\n${WHY}: Because of the data platform.\n${COVER}: Dear team.`,
    ],
    [
      "Fit rationale",
      "--- Fit rationale ---\nScore 91 / 100 · high\nStrong RAG match.\nMatched: RAG, OCI\nMissed: none",
    ],
    ["Fields the recruiter form expects", "--- Fields the recruiter form expects ---\nFirst name: Alex\nEmail"],
  ])("copies %s as its marker line and its text, then shows the toast", async (name, text) => {
    const user = userEvent.setup();
    const write = vi.spyOn(navigator.clipboard, "writeText");
    renderBrief(hydrated(), complete());

    await user.click(within(section(name)).getByRole("button", { name: `Copy section ${name}` }));

    expect(write).toHaveBeenLastCalledWith(text);
    expect(await screen.findByText("Copied to clipboard")).toBeInTheDocument();
  });

  it("copies the CV card as plain lines", async () => {
    const user = userEvent.setup();
    const write = vi.spyOn(navigator.clipboard, "writeText");
    renderBrief(hydrated(), complete());

    await user.click(within(section("Adapted CV · excerpt")).getByRole("button", { name: /Copy section/ }));

    expect(write).toHaveBeenLastCalledWith(
      [
        "--- Adapted CV · excerpt ---",
        "baseline · adapted",
        "Alex Example",
        "GenAI solution architect",
        "Principal Architect",
        "Oracle · 2019 – 2025",
        "§ Built a RAG platform.",
        "§ Led pre-sales.",
        "Adapted for: Solution Architect at Acme · baseline adaptation, no Judge weighting yet",
        "1 tone flag · 1 keyword flag",
        "Structure: 6/7 standard checks",
        "Tone flags: banned phrase: leverage",
        "Missing keywords: Kubernetes",
        "Failed: a summary",
      ].join("\n"),
    );
  });

  it.each([
    ["no adaptation", (row: Offer) => briefOf(row), "No adapted CV yet: generate the package to write one."],
    [
      "a rejection",
      (row: Offer) =>
        briefOf(row, { rejection: { claims_failed: true, findings: 1, drops: 0, package_url: PAGE } }),
      "Adapted CV rejected: claim check (1 invented, 0 dropped). The package page quotes them.",
    ],
  ])("copies the CV section's line with %s", async (_, make, line) => {
    const user = userEvent.setup();
    const write = vi.spyOn(navigator.clipboard, "writeText");
    const row = hydrated({ score: null, score_band: null });
    renderBrief(row, make(row));

    await user.click(within(section("Adapted CV · excerpt")).getByRole("button", { name: /Copy section/ }));
    expect(write).toHaveBeenLastCalledWith(`--- Adapted CV · excerpt ---\n${line}`);
    await user.click(within(section("Fit rationale")).getByRole("button", { name: /Copy section/ }));
    expect(write).toHaveBeenLastCalledWith(
      "--- Fit rationale ---\nNot scored yet: the Scorer has not rated this Offer.",
    );
  });

  it("shows a refused write as a banner in the section, whose retry copies again", async () => {
    const user = userEvent.setup();
    const write = vi
      .spyOn(navigator.clipboard, "writeText")
      .mockRejectedValueOnce(new Error("the document is not focused"));
    renderBrief(hydrated(), complete());
    const answers = section("Open-ended answers");

    await user.click(within(answers).getByRole("button", { name: "Copy section Open-ended answers" }));
    // The banner sits inside the section's own region, under its header.
    const banner = await within(answers).findByRole("alert");
    expect(banner).toHaveTextContent("Section not copied: the document is not focused.");

    await user.click(within(banner).getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(screen.queryByText(/Section not copied/)).toBeNull());
    expect(write).toHaveBeenCalledTimes(2);
  });

  it("builds the card's lines without a headline, a period or bullets", () => {
    // The generated type marks the defaulted lists required; an older answer may still omit them.
    const bare = {
      header: { name: "Alex Example" },
      experience: [{ employer: "Oracle", role: "Architect" }],
    } as unknown as CvDocument;

    expect(cvPlainLines(bare, "Role", "Co")).toEqual([
      "baseline · adapted",
      "Alex Example",
      "Architect",
      "Oracle",
      "Adapted for: Role at Co · baseline adaptation, no Judge weighting yet",
    ]);
    expect(cvPlainLines({ header: { name: "B" } } as unknown as CvDocument, "Role", "Co")).toHaveLength(3);
  });
});

// ------------------------------------------------------------------------ the Ensemble's CV (4.3b)
const NEWLINE = "\n";
const FALLBACK = "no candidate survived: ats discarded by claims; recruiter discarded by tone; balanced dropped: timeout";

function withCv(changes: Partial<NonNullable<BriefView["cv"]>>): BriefView {
  const base = complete();
  if (!present(base.cv)) throw new Error("no CV");
  return { ...base, cv: { ...base.cv, ...changes } };
}

function present<T>(value: T | null | undefined): value is T {
  return value !== null && value !== undefined;
}

describe("the CV's source", () => {
  it("names an Ensemble winner in the facts row, the tab and the caption, with no notice", () => {
    renderBrief(hydrated(), withCv({ source: "ensemble" }));
    const cv = section("Adapted CV · excerpt");
    const card = cv.querySelector<HTMLElement>("[data-part='cv-preview-card']");

    expect(theBrief().querySelector("[data-part='adaptation-mode']")).toHaveTextContent("Ensemble adaptation");
    expect(card?.querySelector("[data-part='cv-tab']")).toHaveTextContent("Ensemble · adapted");
    expect(card?.querySelector("[data-part='cv-caption']")).toHaveTextContent(
      "Adapted for: Solution Architect at Acme · Ensemble winner, picked by the Judge",
    );
    expect(cv.querySelector("[data-part='ensemble-fallback']")).toBeNull();
  });

  it("names the baseline when the source is left out, as before the Ensemble", () => {
    const base = complete();
    const cv: Record<string, unknown> = { ...base.cv };
    delete cv["source"];
    renderBrief(hydrated(), { ...base, cv } as BriefView);

    expect(theBrief().querySelector("[data-part='adaptation-mode']")).toHaveTextContent("baseline adaptation");
    expect(section("Adapted CV · excerpt").querySelector("[data-part='cv-tab']")).toHaveTextContent(
      "baseline · adapted",
    );
  });

  it("puts a polite notice over a baseline the Ensemble fell back to, never an alert", () => {
    renderBrief(hydrated(), withCv({ ensemble_fallback: FALLBACK }));
    const cv = section("Adapted CV · excerpt");
    const notice = within(cv).getByRole("status", { name: "Ensemble fallback" });

    expect(notice).toHaveTextContent(
      `The Ensemble gave no usable winner (${FALLBACK}); this is the baseline adaptation.`,
    );
    expect(notice).toHaveAttribute("data-part", "ensemble-fallback");
    expect(within(cv).queryByRole("alert")).toBeNull();
    expect(cv.querySelector("[data-part='cv-tab']")).toHaveTextContent("baseline · adapted");
    expect(theBrief().querySelector("[data-part='adaptation-mode']")).toHaveTextContent("baseline adaptation");
  });

  it.each([
    ["an empty", ""],
    ["a null", null],
  ])("shows no notice and copies no fallback line for %s fallback", async (_, fallback) => {
    const user = userEvent.setup();
    const write = vi.spyOn(navigator.clipboard, "writeText");
    renderBrief(hydrated(), withCv({ ensemble_fallback: fallback }));
    const cv = section("Adapted CV · excerpt");

    expect(cv.querySelector("[data-part='ensemble-fallback']")).toBeNull();
    expect(within(cv).queryByRole("status", { name: "Ensemble fallback" })).toBeNull();
    await user.click(within(cv).getByRole("button", { name: /Copy section/ }));
    expect(String(write.mock.lastCall?.[0] ?? "")).not.toContain("gave no usable winner");
  });

  it("still copies the CV section with the fallback named, and keeps Copy Package", async () => {
    const user = userEvent.setup();
    const write = vi.spyOn(navigator.clipboard, "writeText");
    renderBrief(hydrated(), withCv({ ensemble_fallback: "the Judge was unavailable: timeout" }));

    await user.click(within(section("Adapted CV · excerpt")).getByRole("button", { name: /Copy section/ }));

    const copied = String(write.mock.lastCall?.[0] ?? "");
    expect(copied.split(NEWLINE).slice(0, 2)).toEqual(["--- Adapted CV · excerpt ---", "baseline · adapted"]);
    expect(copied).toContain(
      "The Ensemble gave no usable winner (the Judge was unavailable: timeout); this is the baseline adaptation.",
    );
    expect(within(theBrief()).getByRole("button", { name: /Copy Package/ })).toBeEnabled();
  });

  it("copies an Ensemble winner's card under its own tab", async () => {
    const user = userEvent.setup();
    const write = vi.spyOn(navigator.clipboard, "writeText");
    renderBrief(hydrated(), withCv({ source: "ensemble" }));

    await user.click(within(section("Adapted CV · excerpt")).getByRole("button", { name: /Copy section/ }));

    const copied = String(write.mock.lastCall?.[0] ?? "");
    expect(copied.split(NEWLINE)[1]).toBe("Ensemble · adapted");
    expect(copied).toContain("Adapted for: Solution Architect at Acme · Ensemble winner, picked by the Judge");
    expect(copied).not.toContain("gave no usable winner");
  });

  it("names a candidate the user chose over the Judge's pick: Ensemble · your choice (story 4.5)", async () => {
    const user = userEvent.setup();
    const write = vi.spyOn(navigator.clipboard, "writeText");
    renderBrief(hydrated(), withCv({ source: "ensemble", overridden: true }));
    const cv = section("Adapted CV · excerpt");

    expect(cv.querySelector("[data-part='cv-tab']")).toHaveTextContent("Ensemble · your choice");
    expect(cv.querySelector("[data-part='cv-caption']")).toHaveTextContent(
      "Adapted for: Solution Architect at Acme · Ensemble candidate, your choice over the Judge's pick",
    );
    expect(theBrief().querySelector("[data-part='adaptation-mode']")).toHaveTextContent("Ensemble adaptation");
    await user.click(within(cv).getByRole("button", { name: /Copy section/ }));
    expect(String(write.mock.lastCall?.[0] ?? "").split(NEWLINE)[1]).toBe("Ensemble · your choice");
  });

  it("names a candidate chosen when the Judge gave no pick with a neutral caption (story 4.5)", () => {
    renderBrief(hydrated(), withCv({ source: "ensemble", unjudged: true }));
    const cv = section("Adapted CV · excerpt");

    expect(cv.querySelector("[data-part='cv-tab']")).toHaveTextContent("Ensemble · your choice");
    const caption = cv.querySelector("[data-part='cv-caption']");
    expect(caption).toHaveTextContent("Adapted for: Solution Architect at Acme · Ensemble candidate, your choice");
    expect(caption?.textContent).not.toContain("Judge");
  });

  it("refuses a Brief whose baseline claims to be the user's choice", () => {
    const view = withCv({ source: "baseline", overridden: true });

    expect(isBriefView(view)).toBe(false);
    expect(isBriefView(withCv({ source: "ensemble", overridden: true }))).toBe(true);
    expect(isBriefView(withCv({ source: "ensemble", overridden: "yes" as unknown as boolean }))).toBe(false);
    expect(isBriefView(withCv({ source: "baseline", unjudged: true }))).toBe(false);
    expect(isBriefView(withCv({ source: "ensemble", overridden: true, unjudged: true }))).toBe(false);
    expect(isBriefView(withCv({ source: "ensemble", unjudged: true }))).toBe(true);
  });
});

// ------------------------------------------------------------------------ the client
function answering(status: number, body: unknown): { fetcher: Fetcher; sent: string[] } {
  const sent: string[] = [];
  const fetcher: Fetcher = (input) => {
    sent.push(input);
    return Promise.resolve(
      new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }),
    );
  };
  return { fetcher, sent };
}

const OK = { ok: true, error: null, meta: {} };

describe("the Brief client", () => {
  it("reads the Brief of an Offer and checks it", async () => {
    const brief = complete();
    const { fetcher, sent } = answering(200, { ...OK, data: brief });

    await expect(readBrief(5, fetcher)).resolves.toEqual(brief);
    expect(sent).toEqual(["/api/offers/5/brief"]);
    expect(briefPath(41)).toBe("/api/offers/41/brief");
  });

  it("accepts a Brief with every optional part empty", () => {
    const row = offer(5);
    const bare: Record<string, unknown> = { ...briefOf(row) };
    delete bare["complete"];
    delete bare["location"];

    expect(isBriefView(bare)).toBe(true);
  });

  it.each([
    ["no record", ["x"]],
    ["an unknown hydration", { ...complete(), hydration: "scraped" }],
    ["an unknown locality", { ...complete(), cv: { ...complete().cv, marker: { ...LOCAL, locality: "cloud" } } }],
    ["an unknown band", { ...complete(), score: { ...complete().score, band: "top" } }],
    ["a CV without a name", { ...complete(), cv: { ...complete().cv, cv_document: { header: {} } } }],
    ["a bullet that is not text", { ...complete(), cv: { ...complete().cv, cv_document: { ...CV_DOCUMENT, experience: [{ employer: "O", role: "A", bullets: [1] }] } } }],
    ["an unreadable structure result", { ...complete(), cv: { ...complete().cv, section_regularity: { checks: -1 } } }],
    ["a rejection without counts", { ...complete(), rejection: { claims_failed: true, package_url: PAGE } }],
    ["an unreadable answer", { ...complete(), answers: { views: [{ field: "" }] } }],
    ["an unreadable job", { ...complete(), job: { job_id: JOB_ID, status: "done", scope: "full" } }],
    ["an unreadable job summary", { ...complete(), job: { job_id: JOB_ID, status: "finished", summary: { cache_hit: 1 } } }],
    ["no field list", { ...complete(), field_list: null }],
    ["a complete flag that is not a boolean", { ...complete(), complete: "yes" }],
    ["an unknown CV source", { ...complete(), cv: { ...complete().cv, source: "judge" } }],
    ["a fallback that is not text", { ...complete(), cv: { ...complete().cv, ensemble_fallback: 3 } }],
  ])("refuses %s", async (_, data) => {
    await expect(readBrief(5, answering(200, { ...OK, data }).fetcher)).rejects.toMatchObject({
      code: "unreadable",
    });
  });

  it("checks markers and CV documents on their own", () => {
    expect(isModelMarker(HOSTED)).toBe(true);
    expect(isModelMarker({ provider: "x", model: 1, locality: "local" })).toBe(false);
    expect(isCvDocument(CV_DOCUMENT)).toBe(true);
    expect(isCvDocument({ header: { name: "B" }, languages: [{ name: 1 }] })).toBe(false);
    expect(isCvDocument({ header: { name: "B" }, education: [{ title: "MSc", issuer: 3 }] })).toBe(false);
  });

  it("passes a refusal through", async () => {
    const refusal = { ok: false, data: null, error: { code: "offer_not_found", message: "no Offer" }, meta: {} };

    await expect(readBrief(5, answering(404, refusal).fetcher)).rejects.toMatchObject({
      code: "offer_not_found",
    });
  });
});

// ------------------------------------------------------------------------ in the app
function renderApp(app: ReturnType<typeof fakeApp>, generation: GenerationApi = idleGeneration()) {
  osColourScheme(false);
  render(
    <App
      onboarding={greenOnboarding()}
      settings={fakeSettings(null)}
      morning={morningApi(app.fetcher)}
      generation={generation}
    />,
  );
}

async function pick(ref: number): Promise<HTMLElement> {
  const list = await screen.findByRole("listbox", { name: "Offers" });
  const option = await within(list).findByRole("option", { name: new RegExp(`№ ${String(ref).padStart(3, "0")}`) });
  await userEvent.click(option);
  return screen.getByRole("main");
}

describe("the pane in the app", () => {
  it("is the Brief of a hydrated Offer, read on selection, the pane scrolling it", async () => {
    const app = fakeApp([hydrated()]);
    app.briefs.set(5, complete());
    renderApp(app);

    const main = await pick(5);

    await within(main).findByRole("region", { name: "Adapted CV · excerpt" });
    expect(app.log).toEqual(expect.arrayContaining(["GET /api/offers/5", "GET /api/offers/5/brief"]));
    expect(app.log.indexOf("GET /api/offers/5")).toBeLessThan(app.log.indexOf("GET /api/offers/5/brief"));
    expect(main).toHaveClass("overflow-y-auto");
    expect(within(main).getByText("HUMAN · IN · LOOP")).toBeInTheDocument();
  });

  it("keeps the detail pane and its paste form for a snippet-only Offer, and reads no Brief", async () => {
    const app = fakeApp([offer(7)]);
    renderApp(app);

    const main = await pick(7);

    await within(main).findByRole("region", { name: "Full text" });
    expect(main).not.toHaveTextContent("Application Brief");
    expect(app.log.some((line) => line.endsWith("/brief"))).toBe(false);
  });

  it("shows a failed read as a banner whose retry reads the Brief again", async () => {
    const app = fakeApp([hydrated()]);
    app.failBrief = true;
    renderApp(app);
    const main = await pick(5);

    const banner = await within(main).findByRole("alert");
    expect(banner).toHaveTextContent("Application Brief not loaded: the encrypted store failed.");

    app.failBrief = false;
    await userEvent.click(within(banner).getByRole("button", { name: "Retry" }));
    await within(main).findByRole("region", { name: "Fit rationale" });
    expect(app.log.filter((line) => line === "GET /api/offers/5/brief")).toHaveLength(2);
  });

  it("reads the Brief again when a job ends, and stamps it once complete", async () => {
    const running: OfferJob = { job_id: JOB_ID, status: "running", result: null, scope: "full" };
    const app = fakeApp([hydrated({ job: running })]);
    const streams: FakeStream[] = [];
    const finished: JobView = {
      job_id: JOB_ID,
      offer_id: "01900000-0000-7000-8000-000000000005",
      display_no: 5,
      url: PAGE,
      status: "finished",
      result: "ok",
      reason: null,
      force: false,
      scope: "full",
      summary: SUMMARY,
      created_at: "2026-09-30T08:00:00.000Z",
      finished_at: "2026-09-30T08:01:00.000Z",
      events: [],
    };
    const generation: GenerationApi = {
      start: () => new Promise(() => undefined),
      read: () => Promise.resolve(finished),
      follow: () => {
        const stream = new FakeStream();
        streams.push(stream);
        return stream;
      },
    };
    renderApp(app, generation);
    const main = await pick(5);
    await within(main).findByRole("region", { name: "Fit rationale" });
    expect(within(main).queryByText("HUMAN · IN · LOOP")).toBeNull();
    const reads = app.log.filter((line) => line === "GET /api/offers/5/brief").length;

    const done = hydrated({ job: { job_id: JOB_ID, status: "finished", result: "ok", scope: "full" } });
    app.offers = [done];
    app.briefs.set(5, complete(done));
    await waitFor(() => expect(streams.length).toBeGreaterThan(0));
    streams.at(-1)?.end();

    expect(await within(main).findByText("HUMAN · IN · LOOP")).toBeInTheDocument();
    expect(app.log.filter((line) => line === "GET /api/offers/5/brief").length).toBe(reads + 1);
    expect(within(main).getByRole("link", { name: "Open the package" })).toHaveAttribute("href", PAGE);
  });

  it("keeps the Brief shown when its quiet re-read after a job fails", async () => {
    const running: OfferJob = { job_id: JOB_ID, status: "running", result: null, scope: "full" };
    const app = fakeApp([hydrated({ job: running })]);
    const streams: FakeStream[] = [];
    const generation: GenerationApi = {
      start: () => new Promise(() => undefined),
      read: () =>
        Promise.resolve({
          job_id: JOB_ID,
          offer_id: "x",
          display_no: 5,
          url: PAGE,
          status: "finished",
          result: "failed",
          reason: "the model timed out",
          force: false,
          scope: "full",
          summary: SUMMARY,
          created_at: "2026-09-30T08:00:00.000Z",
          finished_at: null,
          events: [],
        }),
      follow: () => {
        const stream = new FakeStream();
        streams.push(stream);
        return stream;
      },
    };
    renderApp(app, generation);
    const main = await pick(5);
    await within(main).findByRole("region", { name: "Fit rationale" });

    app.failBrief = true;
    await waitFor(() => expect(streams.length).toBeGreaterThan(0));
    streams.at(-1)?.end();

    expect(await within(main).findByText("Application Brief not loaded: the encrypted store failed.")).toBeInTheDocument();
    expect(within(main).getByRole("region", { name: "Fit rationale" })).toBeInTheDocument();
  });
});

describe("the Brief in the morning list's state", () => {
  it("drops the Brief when the Offer reads back snippet-only, and a late Brief for an earlier pick", async () => {
    const app = fakeApp([hydrated(), hydrated({ display_no: 6, title: "Other" })]);
    let hold: (() => void) | null = null;
    const base = morningApi(app.fetcher);
    const api = {
      ...base,
      brief: (ref: number) =>
        ref === 6 ? new Promise<BriefView>((resolve) => (hold = () => void base.brief(6).then(resolve))) : base.brief(ref),
    };
    const { result } = renderHook(() => useMorningList(api));
    await waitFor(() => expect(result.current.offers).not.toBeNull());

    act(() => result.current.select(6));
    await waitFor(() => expect(hold).not.toBeNull());
    act(() => result.current.select(5));
    await waitFor(() => expect(result.current.brief?.display_no).toBe(5));
    await act(async () => {
      hold?.();
      await Promise.resolve();
    });
    expect(result.current.brief?.display_no).toBe(5);

    app.offers = app.offers.map((row) => (row.display_no === 5 ? { ...row, hydration: "snippet_only" } : row));
    act(() => result.current.refreshDetail());
    await waitFor(() => expect(result.current.detail?.hydration).toBe("snippet_only"));
    expect(result.current.brief).toBeNull();
    expect(result.current.briefError).toBeNull();
  });

  it("reloads nothing without a pick", async () => {
    const app = fakeApp([hydrated()]);
    const { result } = renderHook(() => useMorningList(morningApi(app.fetcher)));
    await waitFor(() => expect(result.current.offers).not.toBeNull());

    act(() => result.current.reloadBrief());
    expect(app.log.some((line) => line.endsWith("/brief"))).toBe(false);
  });
});

// ------------------------------------------------------------------ review follow-ups
function finishedJob(result: JobView["result"] = "ok"): JobView {
  return {
    job_id: JOB_ID,
    offer_id: "01900000-0000-7000-8000-000000000005",
    display_no: 5,
    url: PAGE,
    status: "finished",
    result,
    reason: null,
    force: false,
    scope: "full",
    summary: SUMMARY,
    created_at: "2026-09-30T08:00:00.000Z",
    finished_at: "2026-09-30T08:01:00.000Z",
    events: [],
  };
}

describe("copying the answers on screen", () => {
  it("copies the text just typed, and a placeholder for an empty one", async () => {
    const user = userEvent.setup();
    const write = vi.spyOn(navigator.clipboard, "writeText");
    renderBrief(hydrated(), complete());
    const answers = section("Open-ended answers");

    await user.type(within(answers).getByRole("textbox", { name: WHY }), " And the team.");
    await user.clear(within(answers).getByRole("textbox", { name: COVER }));
    await user.click(within(answers).getByRole("button", { name: "Copy section Open-ended answers" }));

    expect(write).toHaveBeenLastCalledWith(
      `--- Open-ended answers ---\n${WHY}: Because of the data platform. And the team.\n${COVER}: (no text yet)`,
    );
  });

  it("copies a line saying no open question is asked, when none is", async () => {
    const user = userEvent.setup();
    const write = vi.spyOn(navigator.clipboard, "writeText");
    const row = hydrated({ answers: [] });
    renderBrief(row, complete(row));

    await user.click(within(section("Open-ended answers")).getByRole("button", { name: /Copy section/ }));

    expect(write).toHaveBeenLastCalledWith(
      "--- Open-ended answers ---\nThe form is not expected to ask any open question.",
    );
  });

  it("copies the not-drafted line before any answer, and reads a Brief without views as none", async () => {
    const user = userEvent.setup();
    const write = vi.spyOn(navigator.clipboard, "writeText");
    const row = hydrated({ answers: null });
    renderBrief(row, briefOf(row));

    await user.click(within(section("Open-ended answers")).getByRole("button", { name: /Copy section/ }));
    expect(write).toHaveBeenLastCalledWith(
      "--- Open-ended answers ---\nNo answers drafted yet: generate the package to draft them.",
    );
  });

  it("shows a field panel copy failure inside the panel's region", async () => {
    const user = userEvent.setup();
    vi.spyOn(navigator.clipboard, "writeText").mockRejectedValueOnce(new Error("denied"));
    renderBrief(hydrated(), complete());
    const fields = section("Fields the recruiter form expects");

    await user.click(within(fields).getByRole("button", { name: /Copy section/ }));

    expect(await within(fields).findByRole("alert")).toHaveTextContent("Section not copied: denied.");
  });
});

describe("the package link", () => {
  it("names a CV whose package link is not a package page, with no footer", () => {
    const row = hydrated();
    const brief = complete(row);
    renderBrief(row, { ...brief, cv: brief.cv ? { ...brief.cv, package_url: "javascript:alert(1)" } : null });

    expect(within(section("Adapted CV · excerpt")).getByRole("alert")).toHaveTextContent(
      "Package not linked: the app answered a link that is not a package page.",
    );
    expect(theBrief().querySelector("[data-part='brief-footer']")).toBeNull();
  });

  it("stays in the panel when a job ended ok but the Brief holds no CV", async () => {
    const done: OfferJob = { job_id: JOB_ID, status: "finished", result: "ok", scope: "full" };
    const row = hydrated({ job: done });
    const generation: GenerationApi = { ...idleGeneration(), read: () => Promise.resolve(finishedJob()) };
    renderBrief(row, briefOf(row), { generation });

    expect(await within(section("Package")).findByRole("link", { name: "Open the package" })).toHaveAttribute(
      "href",
      PAGE,
    );
    expect(theBrief().querySelector("[data-part='brief-footer']")).toBeNull();
  });

  it("moves to the footer when a job ended ok, no CV is current, but a version is frozen", async () => {
    const done: OfferJob = { job_id: JOB_ID, status: "finished", result: "ok", scope: "full" };
    const row = hydrated({ job: done });
    const generation: GenerationApi = { ...idleGeneration(), read: () => Promise.resolve(finishedJob()) };
    const brief: BriefView = {
      ...briefOf(row),
      cv: null,
      application: { status: "identified", submitted: null, package_version: 1 },
    };
    renderBrief(row, brief, { generation });

    await waitFor(() => expect(section("Package").querySelector("[data-part='package-ready']")).not.toBeNull());
    expect(within(section("Package")).queryByRole("link", { name: "Open the package" })).toBeNull();
    const footer = theBrief().querySelector<HTMLElement>("[data-part='brief-footer']");
    if (footer === null) throw new Error("no footer");
    expect(within(footer).getByRole("link", { name: "Open the package" })).toHaveAttribute("href", PAGE);
  });
});

describe("the header and the stamp", () => {
  it("says the Brief is being read while the first read is in flight", () => {
    renderBrief(hydrated(), null);

    expect(within(theBrief()).getByRole("status")).toHaveTextContent("Reading the Application Brief…");
    expect(within(theBrief()).queryByRole("alert")).toBeNull();
  });

  it("reserves the stamp's width in the header, only while it shows", () => {
    renderBrief(hydrated(), complete());
    const content = theBrief().querySelector("[data-part='header-content']");

    expect(content).toHaveClass("pr-stamp");
    expect(content?.parentElement?.querySelector("[data-part='stamp']")).not.toBeNull();
  });

  it("keeps the header clear of the reserve when there is no stamp", () => {
    const row = hydrated();
    renderBrief(row, briefOf(row));

    expect(theBrief().querySelector("[data-part='header-content']")).not.toHaveClass("pr-stamp");
  });

  it("withdraws the stamp as soon as a regeneration is starting", async () => {
    const user = userEvent.setup();
    renderBrief(hydrated(), complete());
    expect(theBrief().querySelector("[data-part='stamp']")).not.toBeNull();

    await user.click(within(section("Package")).getByRole("button", { name: "Generate package" }));

    expect(theBrief().querySelector("[data-part='stamp']")).toBeNull();
  });

  it("takes its title, company, location and score from the Brief once read", () => {
    const row = hydrated();
    const brief = complete(row);
    renderBrief(row, {
      ...brief,
      title: "Lead Architect",
      company: "Acme Group",
      location: "Remote",
      score: brief.score ? { ...brief.score, score: 77 } : null,
    });
    const region = screen.getByRole("region", { name: "Lead Architect" });

    expect(region).toHaveTextContent("Acme Group · Remote");
    expect(region.querySelector("[data-part='facts']")).toHaveTextContent("Relevance 77 / 100");
  });

  it("shows a failed dream save in the header, whose retry toggles again", async () => {
    const { onToggleDream } = renderBrief(hydrated(), complete(), {
      dreamError: "Dream file not saved: the encrypted store failed.",
    });
    const header = theBrief().querySelector<HTMLElement>("[data-part='brief-header']");
    if (header === null) throw new Error("no header");

    const banner = within(header).getByRole("alert");
    expect(banner).toHaveTextContent("Dream file not saved");
    await userEvent.click(within(banner).getByRole("button", { name: "Retry" }));
    expect(onToggleDream).toHaveBeenCalledTimes(1);
  });

  it("shows a failed quiet re-read as a banner whose retry reads again", async () => {
    const { onGenerated } = renderBrief(hydrated(), complete(), {
      refreshError: "Application Brief not loaded: the encrypted store failed.",
    });

    const banner = within(section("Package").parentElement as HTMLElement).getByRole("alert");
    await userEvent.click(within(banner).getByRole("button", { name: "Retry" }));
    expect(onGenerated).toHaveBeenCalledTimes(1);
  });

  it("words a rejection that names no check", () => {
    const row = hydrated();
    renderBrief(
      row,
      briefOf(row, {
        rejection: { claims_failed: false, detected_language: null, findings: 0, drops: 0, package_url: PAGE },
      }),
    );

    expect(within(section("Adapted CV · excerpt")).getByRole("alert")).toHaveTextContent(
      "Adapted CV rejected: no check was named. The package page says why.",
    );
  });
});

describe("the Brief client's consistency checks", () => {
  it("refuses another Offer's Brief", async () => {
    await expect(readBrief(6, answering(200, { ...OK, data: complete() }).fetcher)).rejects.toMatchObject({
      code: "unreadable",
    });
  });

  it.each([
    ["more checks passed than ran", { section_regularity: { checks: 3, passed: 4, score: 1, failed: [] } }],
    ["a structure score above 1", { section_regularity: { checks: 3, passed: 3, score: 3, failed: [] } }],
    ["a creation time that is no date", { created_at: "yesterday" }],
  ])("refuses a CV with %s", async (_, change) => {
    const brief = complete();
    const data = { ...brief, cv: { ...brief.cv, ...change } };

    await expect(readBrief(5, answering(200, { ...OK, data }).fetcher)).rejects.toMatchObject({
      code: "unreadable",
    });
  });

  it.each([101, -1])("refuses a score of %s", async (score) => {
    const brief = complete();
    const data = { ...brief, score: { ...brief.score, score } };

    await expect(readBrief(5, answering(200, { ...OK, data }).fetcher)).rejects.toMatchObject({
      code: "unreadable",
    });
  });
});

describe("moving between Offers", () => {
  it("resets the stamp and the sections when another hydrated Offer is picked", async () => {
    const other = hydrated({
      display_no: 6,
      title: "Data Lead",
      answers: [answer("Why us", "Because.")],
    });
    const app = fakeApp([hydrated(), other]);
    app.briefs.set(5, complete());
    renderApp(app);

    const main = await pick(5);
    expect(await within(main).findByText("HUMAN · IN · LOOP")).toBeInTheDocument();

    await pick(6);
    const brief = await within(main).findByRole("region", { name: "Data Lead" });
    await within(brief).findByRole("region", { name: "Fit rationale" });
    expect(within(main).queryByText("HUMAN · IN · LOOP")).toBeNull();
    expect(within(brief).getByRole("textbox", { name: "Why us" })).toHaveValue("Because.");
    expect(within(brief).queryByRole("textbox", { name: WHY })).toBeNull();
    expect(within(brief).getByRole("button", { name: "Generate package" })).toBeInTheDocument();
  });

  it("keeps focus in the rail when an Offer is picked after a paste", async () => {
    const user = userEvent.setup();
    const app = fakeApp([offer(7, { score: 95, score_band: "high" }), hydrated()]);
    renderApp(app);
    const main = await pick(7);
    const form = await within(main).findByRole("region", { name: "Full text" });
    await user.type(within(form).getByRole("textbox", { name: /Full posting/ }), "The full posting.");
    await user.click(within(form).getByRole("button", { name: "Store the text" }));
    await waitFor(() => expect(within(main).getByRole("heading", { level: 2, name: "Role 7" })).toHaveFocus());

    await pick(5);
    await within(main).findByRole("region", { name: "Fit rationale" });

    const rail = screen.getByRole("listbox", { name: "Offers" });
    expect(rail.contains(document.activeElement)).toBe(true);
    expect(within(main).getByRole("heading", { level: 2, name: "Solution Architect" })).not.toHaveFocus();
  });
});

describe("the Brief's reads in the morning list's state", () => {
  async function pickedHook(api: ReturnType<typeof morningApi>) {
    const hook = renderHook(() => useMorningList(api));
    await waitFor(() => expect(hook.result.current.offers).not.toBeNull());
    act(() => hook.result.current.select(5));
    await waitFor(() => expect(hook.result.current.detail).not.toBeNull());
    return hook;
  }

  it("reads the same pick again without clearing the pane", async () => {
    const app = fakeApp([hydrated()]);
    const { result } = await pickedHook(morningApi(app.fetcher));
    await waitFor(() => expect(result.current.brief).not.toBeNull());

    act(() => result.current.reloadDetail());

    expect(result.current.detail?.display_no).toBe(5);
    expect(result.current.brief?.display_no).toBe(5);
  });

  it("updates the Brief's own banner, not a second one, when a quiet read fails with no Brief", async () => {
    const app = fakeApp([hydrated()]);
    app.failBrief = true;
    const { result } = await pickedHook(morningApi(app.fetcher));
    await waitFor(() => expect(result.current.briefError).not.toBeNull());

    act(() => result.current.refreshDetail());
    await waitFor(() => expect(app.log.filter((line) => line.endsWith("/brief"))).toHaveLength(2));
    await act(async () => {
      await Promise.resolve();
    });

    expect(result.current.briefError).toBe("Application Brief not loaded: the encrypted store failed.");
    expect(result.current.refreshError).toBeNull();
  });

  it("clears the refresh banner only once the Brief read settled, and waits for one in flight", async () => {
    const app = fakeApp([hydrated()]);
    const base = morningApi(app.fetcher);
    let gate = deferred<void>();
    let failing = false;
    const api = {
      ...base,
      brief: async (ref: number) => {
        await gate.promise;
        if (failing) throw new Error("the store failed");
        return base.brief(ref);
      },
    };
    gate.resolve();
    const { result } = await pickedHook(api);
    await waitFor(() => expect(result.current.brief).not.toBeNull());

    failing = true;
    act(() => result.current.refreshDetail());
    await waitFor(() => expect(result.current.refreshError).toBe("Application Brief not loaded: the store failed."));

    failing = false;
    gate = deferred<void>();
    act(() => result.current.refreshDetail());
    await waitFor(() => expect(app.log.filter((line) => line === "GET /api/offers/5")).toHaveLength(3));
    await act(async () => {
      await Promise.resolve();
    });
    expect(result.current.refreshError).not.toBeNull();

    const detailReads = app.log.filter((line) => line === "GET /api/offers/5").length;
    act(() => result.current.refreshDetail()); // a Brief read is in flight: nothing is sent
    expect(app.log.filter((line) => line === "GET /api/offers/5")).toHaveLength(detailReads);

    await act(async () => {
      gate.resolve();
      await Promise.resolve();
    });
    await waitFor(() => expect(result.current.refreshError).toBeNull());
  });
});

describe("the Brief's wording", () => {
  it("names a known check by its label and an unknown one as given", () => {
    expect(checkLabel("languages")).toBe("a languages section");
    expect(checkLabel("toString")).toBe("toString");
    expect(checkLabel("dates")).toBe("dates");
  });

  it("counts flags in the singular and the plural", () => {
    expect(cvFlags(1, 1)).toBe("1 tone flag · 1 keyword flag");
    expect(cvFlags(0, 2)).toBe("0 tone flags · 2 keyword flags");
  });

  it("writes a marker as model, provider and locality", () => {
    expect(modelMarker(HOSTED)).toBe("claude-sonnet · anthropic · hosted");
    expect(modelMarker(undefined)).toBe("model not recorded");
  });
});
