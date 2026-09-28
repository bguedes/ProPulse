import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { App } from "../src/App";
import type { ConfirmResult, DraftStarted } from "../src/api/cv";
import type { CheckOutcome, CheckResult, GateData, HostedLine } from "../src/api/gate";
import { ApiRequestError } from "../src/api/http";
import { GATE_REFRESH_MS, type OnboardingApi } from "../src/onboarding/useOnboarding";
import { deferred, fakeSettings, osColourScheme, quietMorning } from "./support";

const MODEL_REMEDY =
  "start LM Studio's local server on the host, or set LMSTUDIO_BASE_URL; ProPulse tried http://host.docker.internal:1234";
const CV_PATH = "C:\\Users\\bruno\\AppData\\Local\\ProPulse\\inbox\\cv.docx";
const CV_REMEDY = `put your master CV at ${CV_PATH}, or point PROPULSE_CV_SOURCE at it`;

function check(
  precondition: CheckResult["precondition"],
  outcome: CheckOutcome,
  resolved: string,
  remedy: string | null = null,
): CheckResult {
  return { precondition, outcome, resolved, remedy };
}

interface GateOptions {
  model?: CheckOutcome;
  cv?: CheckOutcome;
  version?: number | null;
  welcomed?: boolean;
  hosted?: HostedLine[];
  firstRun?: boolean;
}

function gate({
  model = "pass",
  cv = "pass",
  version = null,
  welcomed = false,
  hosted = [],
  firstRun = true,
}: GateOptions = {}): GateData {
  const cvOutcome: CheckOutcome = model === "fail" ? "blocked" : cv;
  return {
    green: model === "pass" && cvOutcome === "pass",
    checks: [
      check("keychain", "pass", "PROPULSE_DB_KEY, from the propulse/db-key keychain item"),
      check(
        "local_inference",
        model,
        "http://host.docker.internal:1234",
        model === "fail" ? MODEL_REMEDY : null,
      ),
      cvOutcome === "blocked"
        ? check("cv_location", "blocked", "not checked until local_inference passes")
        : check("cv_location", cvOutcome, CV_PATH, cvOutcome === "fail" ? CV_REMEDY : null),
    ],
    hosted,
    first_run: firstRun ? { cv_version: version, welcomed } : null,
  };
}

const DRAFT: DraftStarted = {
  draft_id: "0190a0cf-41d9-7c3e-b854-acebc96fc3d0",
  summary: {
    summary_sentences: 2,
    experience: [
      { employer: "Example Corp", role: "Lead Data Architect", period_text: "2021 - today" },
      { employer: "Other Co", role: "Architect", period_text: "2018 - 2021" },
    ],
    education: 1,
    certifications: 2,
    languages: 2,
    voice_samples: 0,
    claim_count: 38,
    source_coverage_percent: 97,
    unmatched_source_lines: 1,
  },
};

const CONFIRMED: ConfirmResult = {
  status: "created",
  version: 1,
  previous_version: null,
  claim_count: 38,
  claims_added: 38,
  claims_removed: 0,
  orphaned_required: [],
  removed: ["cv.docx"],
  kept: [],
  source_deleted: true,
};

interface FakeOnboarding extends OnboardingApi {
  reads: number;
  gates: (GateData | Error)[];
  calls: string[];
}

/** Answers each gate read with the next queued answer; the last one repeats. */
function fakeOnboarding(
  gates: (GateData | Error)[],
  overrides: Partial<OnboardingApi> = {},
): FakeOnboarding {
  const api: FakeOnboarding = {
    reads: 0,
    gates,
    calls: [],
    readGate: () => {
      api.reads += 1;
      const next = api.gates.length > 1 ? api.gates.shift() : api.gates[0];
      if (next === undefined || next instanceof Error) {
        return Promise.reject(next ?? new Error("no answer"));
      }
      return Promise.resolve(next);
    },
    startImport: () => {
      api.calls.push("import");
      return Promise.resolve(DRAFT);
    },
    confirmImport: (draftId) => {
      api.calls.push(`confirm ${draftId}`);
      return Promise.resolve(CONFIRMED);
    },
    discardImport: (draftId) => {
      api.calls.push(`discard ${draftId}`);
      return Promise.resolve();
    },
    saveWelcomed: () => {
      api.calls.push("welcomed");
      return Promise.resolve();
    },
    ...overrides,
  };
  return api;
}

function renderApp(onboarding: OnboardingApi) {
  osColourScheme(false);
  return render(
    <App onboarding={onboarding} settings={fakeSettings(null)} morning={quietMorning()} />,
  );
}

function panel(name: string): HTMLElement {
  return screen.getByRole("region", { name });
}

async function panelsShown(): Promise<void> {
  await screen.findByRole("region", { name: "Keychain" });
}

async function settle(): Promise<void> {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(0);
  });
}

afterEach(() => {
  vi.useRealTimers();
});

describe("the first-run panels", () => {
  it("shows keychain and model green and the CV red with its host path on a fresh run", async () => {
    renderApp(fakeOnboarding([gate({ cv: "fail" })]));
    await panelsShown();

    expect(screen.getByRole("heading", { level: 2 })).toHaveTextContent("First run");
    expect(screen.getByText("Three checks before the first morning list.")).toBeInTheDocument();
    expect(panel("Keychain")).toHaveAttribute("data-state", "pass");
    expect(panel("Local model")).toHaveAttribute("data-state", "pass");
    const cv = panel("CV location");
    expect(cv).toHaveAttribute("data-state", "fail");
    expect(within(cv).getByText(CV_REMEDY)).toBeInTheDocument();
    expect(within(cv).getByRole("button", { name: "Check again" })).toBeInTheDocument();
  });

  it("lists the panels in gate order: keychain, local model, CV location", async () => {
    renderApp(fakeOnboarding([gate({ cv: "fail" })]));
    await panelsShown();

    const names = screen.getAllByRole("region").map((region) => region.getAttribute("data-precondition"));
    expect(names).toEqual(["keychain", "local_inference", "cv_location"]);
  });

  it("names the server and the address tried when the model is down, and keeps the CV waiting", async () => {
    renderApp(fakeOnboarding([gate({ model: "fail", cv: "fail" })]));
    await panelsShown();

    const model = panel("Local model");
    expect(model).toHaveAttribute("data-state", "fail");
    expect(within(model).getByText(MODEL_REMEDY)).toBeInTheDocument();
    expect(within(model).getByText(MODEL_REMEDY).textContent).toContain(
      "ProPulse tried http://host.docker.internal:1234",
    );
    const cv = panel("CV location");
    expect(cv).toHaveAttribute("data-state", "waiting");
    expect(within(cv).getByText("Waiting for local model")).toBeInTheDocument();
    expect(within(cv).queryByRole("button")).toBeNull();
    expect(within(cv).queryByText(/not checked/)).toBeNull();
  });

  it("re-reads the gate on Check again and follows the server", async () => {
    const api = fakeOnboarding([gate({ model: "fail" }), gate({ cv: "fail" })]);
    renderApp(api);
    await panelsShown();
    expect(panel("Local model")).toHaveAttribute("data-state", "fail");

    await userEvent.click(within(panel("Local model")).getByRole("button", { name: "Check again" }));

    await waitFor(() => expect(panel("Local model")).toHaveAttribute("data-state", "pass"));
    expect(panel("CV location")).toHaveAttribute("data-state", "fail");
    expect(api.reads).toBe(2);
  });

  it("lists the roles that leave the machine under the model panel", async () => {
    const hosted: HostedLine[] = [
      {
        role: "SCORER",
        provider: "anthropic",
        endpoint: null,
        model: "claude-sonnet-5",
        data_policy: "commercial terms, no training on inputs",
        fallback: false,
        provider_label: "Anthropic",
      },
      {
        role: "CV_ADAPTER",
        provider: "openai_compatible",
        endpoint: "openrouter",
        model: "openai/gpt-oss-120b",
        data_policy: "an aggregator sees each request",
        fallback: true,
        provider_label: "openrouter",
      },
    ];
    renderApp(fakeOnboarding([gate({ cv: "fail", hosted })]));
    await panelsShown();

    const model = panel("Local model");
    expect(within(model).getByText("Roles that leave the machine")).toBeInTheDocument();
    const lines = within(model).getAllByRole("listitem").map((item) => item.textContent);
    expect(lines).toEqual([
      "SCORER → Anthropic · claude-sonnet-5 — commercial terms, no training on inputs",
      "CV_ADAPTER → openrouter · openai/gpt-oss-120b (fallback) — an aggregator sees each request",
    ]);
  });

  it("says when no role leaves the machine", async () => {
    renderApp(fakeOnboarding([gate({ cv: "fail" })]));
    await panelsShown();

    expect(within(panel("Local model")).getByText("none — everything runs locally")).toBeInTheDocument();
  });

  it("shows that ProPulse did not answer, inline, with Check again", async () => {
    const api = fakeOnboarding([
      new ApiRequestError("unreachable", "the app did not answer"),
      gate({ cv: "fail" }),
    ]);
    renderApp(api);

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("ProPulse did not answer");
    expect(screen.queryByRole("dialog")).toBeNull();
    const retry = within(alert).getByRole("button", { name: "Check again" });
    expect(screen.getAllByRole("button", { name: "Check again" })).toEqual([retry]);
    await userEvent.click(retry);

    await panelsShown();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("drops the first-run framing once the welcome was shown", async () => {
    renderApp(fakeOnboarding([gate({ model: "fail", version: 2, welcomed: true })]));
    await panelsShown();

    expect(screen.queryByText("First run")).toBeNull();
    expect(screen.queryByText("Three checks before the first morning list.")).toBeNull();
    expect(screen.getByRole("main", { name: "Checks" })).toBeInTheDocument();
  });
});

describe("the refresh", () => {
  it("re-reads every 5 s while a panel is red, never faster", async () => {
    vi.useFakeTimers();
    const api = fakeOnboarding([gate({ model: "fail" })]);
    renderApp(api);
    await settle();
    expect(api.reads).toBe(1);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(GATE_REFRESH_MS - 1);
    });
    expect(api.reads).toBe(1);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1);
    });

    expect(api.reads).toBe(2);
  });

  it("does not poll while no panel is red", async () => {
    vi.useFakeTimers();
    const api = fakeOnboarding([gate({ version: null })]);
    renderApp(api);
    await settle();

    await act(async () => {
      await vi.advanceTimersByTimeAsync(GATE_REFRESH_MS * 4);
    });

    expect(api.reads).toBe(1);
  });

  it("re-reads when the window regains focus", async () => {
    vi.useFakeTimers();
    const api = fakeOnboarding([gate({ cv: "fail" })]);
    renderApp(api);
    await settle();

    await act(async () => {
      window.dispatchEvent(new FocusEvent("focus"));
      await vi.advanceTimersByTimeAsync(0);
    });

    expect(api.reads).toBe(2);
  });

  it("applies only the latest read's answer", async () => {
    const late = deferred<GateData>();
    let reads = 0;
    const api = fakeOnboarding([gate({ model: "fail" })], {
      readGate: () => {
        reads += 1;
        if (reads === 1) return Promise.resolve(gate({ model: "fail" }));
        if (reads === 2) return late.promise;
        return Promise.resolve(gate({ cv: "fail" }));
      },
    });
    renderApp(api);
    await panelsShown();
    const again = () => within(panel("Local model")).getByRole("button", { name: "Check again" });
    await userEvent.click(again());
    await userEvent.click(again());
    await waitFor(() => expect(panel("Local model")).toHaveAttribute("data-state", "pass"));

    await act(async () => {
      late.resolve(gate({ model: "fail" }));
      await late.promise;
    });

    expect(panel("Local model")).toHaveAttribute("data-state", "pass");
  });
});

describe("the CV import", () => {
  it("offers Import when the CV is present but not imported, then shows the summary", async () => {
    const api = fakeOnboarding([gate({ version: null })]);
    renderApp(api);
    await panelsShown();
    const cv = panel("CV location");
    expect(cv).toHaveAttribute("data-state", "import");
    expect(within(cv).getByText("The CV is in place and not imported yet.")).toBeInTheDocument();

    await userEvent.click(within(cv).getByRole("button", { name: "Import" }));

    const summary = await within(cv).findByRole("region", { name: "What the import found" });
    expect(within(summary).getAllByRole("listitem").map((item) => item.textContent)).toEqual([
      "Experiences: 2",
      "Languages: 2",
      "Claims: 38",
      "Source coverage: 97 %",
    ]);
    expect(api.calls).toEqual(["import"]);
  });

  it("confirms the version, reports it, then completes onboarding with the welcome", async () => {
    const confirmed = deferred<GateData>();
    let reads = 0;
    const api = fakeOnboarding([], {
      readGate: () => {
        reads += 1;
        return reads === 1 ? Promise.resolve(gate({ version: null })) : confirmed.promise;
      },
    });
    renderApp(api);
    await panelsShown();
    const cv = panel("CV location");
    await userEvent.click(within(cv).getByRole("button", { name: "Import" }));
    await userEvent.click(await within(cv).findByRole("button", { name: "Confirm" }));

    expect(await within(cv).findByText("CV version 1 imported")).toBeInTheDocument();
    expect(api.calls).toEqual(["import", `confirm ${DRAFT.draft_id}`]);

    await act(async () => {
      confirmed.resolve(gate({ version: 1 }));
      await confirmed.promise;
    });

    expect(await screen.findByText("ProPulse is set up. The Watcher runs at 6am and 6pm.")).toBeInTheDocument();
    expect(screen.getByRole("complementary", { name: "Offers" })).toBeInTheDocument();
    await waitFor(() => expect(api.calls).toContain("welcomed"));
  });

  it("drops the draft on Discard and offers Import again", async () => {
    const api = fakeOnboarding([gate({ version: null })]);
    renderApp(api);
    await panelsShown();
    const cv = panel("CV location");
    await userEvent.click(within(cv).getByRole("button", { name: "Import" }));
    await userEvent.click(await within(cv).findByRole("button", { name: "Discard" }));

    expect(await within(cv).findByRole("button", { name: "Import" })).toBeEnabled();
    expect(within(cv).queryByRole("region", { name: "What the import found" })).toBeNull();
    expect(api.calls).toEqual(["import", `discard ${DRAFT.draft_id}`]);
  });

  it("shows an import failure inline and stays actionable", async () => {
    const api = fakeOnboarding([gate({ version: null })], {
      startImport: () =>
        Promise.reject(new ApiRequestError("document_unreadable", "the CV could not be read")),
    });
    renderApp(api);
    await panelsShown();
    const cv = panel("CV location");

    await userEvent.click(within(cv).getByRole("button", { name: "Import" }));

    const alert = await within(cv).findByRole("alert");
    expect(alert).toHaveTextContent("CV import failed: the CV could not be read");
    const retry = within(cv).getByRole("button", { name: "Import" });
    expect(retry).toBeEnabled();
    expect(alert).toContainElement(retry); // the banner's retry, the only Import
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("retries the import from the error banner", async () => {
    let attempts = 0;
    const api = fakeOnboarding([gate({ version: null })]);
    api.startImport = () => {
      attempts += 1;
      api.calls.push("import");
      return attempts === 1
        ? Promise.reject(new ApiRequestError("document_unreadable", "the CV could not be read"))
        : Promise.resolve(DRAFT);
    };
    renderApp(api);
    await panelsShown();
    const cv = panel("CV location");
    await userEvent.click(within(cv).getByRole("button", { name: "Import" }));
    const alert = await within(cv).findByRole("alert");

    await userEvent.click(within(alert).getByRole("button", { name: "Import" }));

    expect(await within(cv).findByRole("button", { name: "Confirm" })).toBeEnabled();
    expect(within(cv).queryByRole("alert")).toBeNull();
    expect(api.calls).toEqual(["import", "import"]);
  });

  it("keeps the draft when the confirmation fails", async () => {
    const api = fakeOnboarding([gate({ version: null })], {
      confirmImport: () => Promise.reject(new ApiRequestError("store_unavailable", "the store failed")),
    });
    renderApp(api);
    await panelsShown();
    const cv = panel("CV location");
    await userEvent.click(within(cv).getByRole("button", { name: "Import" }));
    await userEvent.click(await within(cv).findByRole("button", { name: "Confirm" }));

    const alert = await within(cv).findByRole("alert");
    expect(alert).toHaveTextContent("The CV was not stored: the store failed");
    expect(within(alert).queryByRole("button")).toBeNull();
    expect(within(cv).queryByRole("button", { name: "Import" })).toBeNull();
    expect(within(cv).getByRole("button", { name: "Confirm" })).toBeEnabled();
  });

  it("keeps the draft when the discard fails, with no retry that would re-import", async () => {
    const api = fakeOnboarding([gate({ version: null })], {
      discardImport: () => Promise.reject(new ApiRequestError("store_unavailable", "the store failed")),
    });
    renderApp(api);
    await panelsShown();
    const cv = panel("CV location");
    await userEvent.click(within(cv).getByRole("button", { name: "Import" }));
    await userEvent.click(await within(cv).findByRole("button", { name: "Discard" }));

    const alert = await within(cv).findByRole("alert");
    expect(alert).toHaveTextContent("The draft was not discarded: the store failed");
    expect(within(alert).queryByRole("button")).toBeNull();
    expect(within(cv).queryByRole("button", { name: "Import" })).toBeNull();
    expect(within(cv).getByRole("button", { name: "Discard" })).toBeEnabled();
    expect(api.calls).toEqual(["import"]);
  });

  it.each(["Confirm", "Discard"])(
    "offers Import again when %s meets a draft the server no longer holds",
    async (action) => {
      const gone = () =>
        Promise.reject(new ApiRequestError("draft_not_found", "the draft is gone: import again"));
      const api = fakeOnboarding([gate({ version: null })], {
        confirmImport: gone,
        discardImport: gone,
      });
      renderApp(api);
      await panelsShown();
      const cv = panel("CV location");
      await userEvent.click(within(cv).getByRole("button", { name: "Import" }));
      await userEvent.click(await within(cv).findByRole("button", { name: action }));

      expect(await within(cv).findByRole("button", { name: "Import" })).toBeEnabled();
      expect(within(cv).getByRole("alert")).toHaveTextContent("the draft is gone: import again");
      expect(within(cv).queryByRole("region", { name: "What the import found" })).toBeNull();
    },
  );

  it("disables Import while the import runs and says so", async () => {
    const started = deferred<DraftStarted>();
    const api = fakeOnboarding([gate({ version: null })], { startImport: () => started.promise });
    renderApp(api);
    await panelsShown();
    const cv = panel("CV location");

    await userEvent.click(within(cv).getByRole("button", { name: "Import" }));

    expect(within(cv).getByRole("button", { name: "Import" })).toBeDisabled();
    expect(within(cv).getByText(/Importing the CV with the local model/)).toBeInTheDocument();
    await act(async () => {
      started.resolve(DRAFT);
      await started.promise;
    });
  });
});

describe("the welcome line", () => {
  it("shows once when the gate turns green after the panels, and records it", async () => {
    const api = fakeOnboarding([gate({ model: "fail", version: 1 }), gate({ version: 1 })]);
    renderApp(api);
    await panelsShown();

    await userEvent.click(within(panel("Local model")).getByRole("button", { name: "Check again" }));

    const line = await screen.findByText("ProPulse is set up. The Watcher runs at 6am and 6pm.");
    const banner = line.closest("div");
    expect(banner).toHaveClass("border-l-2", "border-accent-signal", "font-mono");
    expect(screen.getByRole("main")).toContainElement(line);
    await waitFor(() => expect(api.calls).toEqual(["welcomed"]));

    await userEvent.click(screen.getByRole("button", { name: "Dismiss" }));
    expect(screen.queryByText("ProPulse is set up. The Watcher runs at 6am and 6pm.")).toBeNull();
  });

  it("still shows when recording it fails", async () => {
    const api = fakeOnboarding([gate({ model: "fail", version: 1 }), gate({ version: 1 })], {
      saveWelcomed: () => Promise.reject(new Error("the store failed")),
    });
    renderApp(api);
    await panelsShown();

    await userEvent.click(within(panel("Local model")).getByRole("button", { name: "Check again" }));

    expect(await screen.findByText("ProPulse is set up. The Watcher runs at 6am and 6pm.")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("is not shown after a later red gate once welcomed", async () => {
    const api = fakeOnboarding([
      gate({ model: "fail", version: 1, welcomed: true }),
      gate({ version: 1, welcomed: true }),
    ]);
    renderApp(api);
    await panelsShown();

    await userEvent.click(within(panel("Local model")).getByRole("button", { name: "Check again" }));

    await screen.findByRole("complementary", { name: "Offers" });
    expect(screen.queryByText(/ProPulse is set up/)).toBeNull();
    expect(api.calls).toEqual([]);
  });

  it("renders no panel and records nothing on a launch already green, even unwelcomed", async () => {
    const api = fakeOnboarding([gate({ version: 1, welcomed: false })]);
    renderApp(api);

    await screen.findByRole("complementary", { name: "Offers" });
    expect(screen.queryByRole("region", { name: "Keychain" })).toBeNull();
    expect(screen.queryByText(/ProPulse is set up/)).toBeNull();
    expect(api.calls).toEqual([]);
  });

  it("opens the dashboard on relaunch without welcome or panels", async () => {
    const api = fakeOnboarding([gate({ version: 3, welcomed: true })]);
    renderApp(api);

    await screen.findByRole("complementary", { name: "Offers" });
    expect(screen.queryByText("First run")).toBeNull();
    expect(screen.queryByText(/ProPulse is set up/)).toBeNull();
  });

  it("treats a green gate without first-run data as complete", async () => {
    renderApp(fakeOnboarding([gate({ firstRun: false })]));

    await screen.findByRole("complementary", { name: "Offers" });
    expect(screen.queryByText("First run")).toBeNull();
  });
});

describe("the colour mode", () => {
  it("keeps a stored lamplight read during a red start once onboarding completes", async () => {
    osColourScheme(false);
    const api = fakeOnboarding([gate({ model: "fail", version: 1 }), gate({ version: 1 })]);
    render(<App onboarding={api} settings={fakeSettings("lamplight")} morning={quietMorning()} />);
    await panelsShown();
    await waitFor(() => expect(document.documentElement.dataset["theme"]).toBe("lamplight"));

    await userEvent.click(within(panel("Local model")).getByRole("button", { name: "Check again" }));

    await screen.findByRole("complementary", { name: "Offers" });
    expect(document.documentElement.dataset["theme"]).toBe("lamplight");
    expect(screen.getByRole("button", { name: /switch to/ })).toHaveTextContent("LAMPLIGHT");
  });
});

describe("the keyboard", () => {
  it("reaches every control in order", async () => {
    renderApp(fakeOnboarding([gate({ model: "fail" }), gate({ version: null })]));
    await panelsShown();
    const user = userEvent.setup();

    await user.tab();
    expect(document.activeElement).toBe(
      within(panel("Local model")).getByRole("button", { name: "Check again" }),
    );
    await user.keyboard("{Enter}");
    await waitFor(() => expect(panel("CV location")).toHaveAttribute("data-state", "import"));

    await user.tab();
    expect(document.activeElement).toBe(within(panel("CV location")).getByRole("button", { name: "Import" }));
    await user.keyboard("{Enter}");
    await within(panel("CV location")).findByRole("button", { name: "Confirm" });
    await user.tab();
    expect(document.activeElement).toBe(within(panel("CV location")).getByRole("button", { name: "Confirm" }));
    await user.tab();
    expect(document.activeElement).toBe(within(panel("CV location")).getByRole("button", { name: "Discard" }));
  });

  it("uses tokens only and no dialog anywhere", async () => {
    const { container } = renderApp(fakeOnboarding([gate({ model: "fail" })]));
    await panelsShown();

    expect(container.innerHTML).not.toMatch(/#[0-9a-fA-F]{3,6}\b|rgb\(|shadow/);
    expect(screen.queryByRole("dialog")).toBeNull();
  });
});
