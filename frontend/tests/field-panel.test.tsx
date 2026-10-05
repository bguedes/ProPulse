/**
 * Story 3.3 in the detail pane: the fields the recruiter form is expected to ask for. Collapsed
 * by default, opened with `F`, one copy action per field, and a warning for an unknown ATS.
 */
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { App } from "../src/App";
import { type AtsTarget, readOffer } from "../src/api/offers";
import { copyText, NO_CLIPBOARD } from "../src/clipboard/copyText";
import { fieldClipboardText, shownLabel } from "../src/components/FieldAnticipationPanel";
import { holdChords } from "../src/keyboard/chords";
import { morningApi } from "../src/offers/useMorningList";
import { expectedField, fakeApp, type FakeApp, offer, unknownFieldList } from "./morning-support";
import { fakeSettings, greenOnboarding, osColourScheme } from "./support";

const WARNING = "Target ATS not recognised — field list may be incomplete";
const PANEL = "Fields the recruiter form expects";

function greenhouse(): AtsTarget {
  return {
    ats: "greenhouse",
    recognised: true,
    source: "anticipated",
    registry_version: "1",
    fallback: false,
    fields: [
      expectedField("First name", { value: "Alex" }),
      expectedField("Last name", { value: "Example" }),
      expectedField("Email", { kind: "contact", char_budget: 255, value: "alex@example.com" }),
      expectedField("Resume/CV", { kind: "file", char_budget: 260, value: "C:\\cv\\Alex - CV.docx" }),
      expectedField("Cover letter", { kind: "open_question", char_budget: 2000, uncertain: true }),
      expectedField("Website", { kind: "link", char_budget: 255, uncertain: true }),
    ],
  };
}

function renderApp(app: FakeApp) {
  osColourScheme(false);
  return render(
    <App onboarding={greenOnboarding()} settings={fakeSettings(null)} morning={morningApi(app.fetcher)} />,
  );
}

async function pick(app: FakeApp): Promise<HTMLElement> {
  renderApp(app);
  const list = await screen.findByRole("listbox", { name: "Offers" });
  await waitFor(() => expect(within(list).queryAllByRole("option").length).toBeGreaterThan(0));
  await waitFor(() => expect(app.log).toContain("GET /api/watcher"));
  await userEvent.setup().click(within(list).getAllByRole("option")[0] as HTMLElement);
  const main = screen.getByRole("main");
  await within(main).findByRole("heading", { level: 2 });
  return main;
}

function hydrated(fieldList: AtsTarget = greenhouse()): FakeApp {
  return fakeApp([offer(5, { hydration: "pasted", field_list: fieldList })]);
}

function header(panel: HTMLElement): HTMLElement {
  return within(panel).getByRole("button", { name: /detected/ });
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe("the field panel", () => {
  it("is collapsed by default, its header counting the fields and the uncertain ones", async () => {
    const main = await pick(hydrated());

    const panel = within(main).getByRole("region", { name: PANEL });
    expect(header(panel)).toHaveTextContent("6 detected · 2 uncertain");
    expect(header(panel)).toHaveAttribute("aria-expanded", "false");
    expect(within(panel).queryByRole("list")).toBeNull();
    expect(within(panel).queryByText(WARNING)).toBeNull();
  });

  it("opens and closes from its header", async () => {
    const user = userEvent.setup();
    const main = await pick(hydrated());
    const panel = within(main).getByRole("region", { name: PANEL });

    await user.click(header(panel));
    expect(header(panel)).toHaveAttribute("aria-expanded", "true");
    expect(within(panel).getAllByRole("listitem")).toHaveLength(6);
    expect(panel).toHaveTextContent("ATS: Greenhouse · anticipated, not read from the form");
    expect(panel).toHaveTextContent("open question · up to 2000 characters");

    await user.click(header(panel));
    expect(within(panel).queryByRole("list")).toBeNull();
  });

  it("opens on F and focuses its header, in either case", async () => {
    const user = userEvent.setup();
    const main = await pick(hydrated());
    const panel = within(main).getByRole("region", { name: PANEL });

    await user.keyboard("F");

    expect(header(panel)).toHaveAttribute("aria-expanded", "true");
    expect(header(panel)).toHaveFocus();
    await user.click(header(panel));
    await user.keyboard("f");
    expect(header(panel)).toHaveAttribute("aria-expanded", "true");
  });

  it("ignores F in a text entry, with a modifier, and after a chord's first key", async () => {
    const user = userEvent.setup();
    const main = await pick(hydrated());
    const panel = within(main).getByRole("region", { name: PANEL });
    const entry = document.createElement("textarea");
    document.body.append(entry);

    entry.focus();
    await user.keyboard("f");
    expect(entry).toHaveValue("f");
    entry.remove();
    await user.keyboard("{Control>}f{/Control}{Alt>}f{/Alt}{Meta>}f{/Meta}");
    await user.keyboard("gf");

    expect(header(panel)).toHaveAttribute("aria-expanded", "false");
  });

  it("ignores F while a chord hold is taken, and once another handler prevented it", async () => {
    const user = userEvent.setup();
    const main = await pick(hydrated());
    const panel = within(main).getByRole("region", { name: PANEL });

    const release = holdChords();
    await user.keyboard("f");
    release();
    expect(header(panel)).toHaveAttribute("aria-expanded", "false");

    const prevent = (event: KeyboardEvent): void => event.preventDefault();
    window.addEventListener("keydown", prevent, { capture: true });
    await user.keyboard("f");
    window.removeEventListener("keydown", prevent, { capture: true });
    expect(header(panel)).toHaveAttribute("aria-expanded", "false");

    await user.keyboard("f");
    expect(header(panel)).toHaveAttribute("aria-expanded", "true");
  });

  it("adds no second ? to an uncertain label that asks a question", async () => {
    const user = userEvent.setup();
    const question = expectedField("Why do you want to work here?", {
      kind: "open_question",
      char_budget: 500,
      uncertain: true,
    });
    const main = await pick(hydrated({ ...greenhouse(), fields: [question] }));
    const panel = within(main).getByRole("region", { name: PANEL });
    await user.click(header(panel));

    const label = within(panel).getByText("Why do you want to work here?");
    expect(label).toHaveClass("italic");
    expect(panel).not.toHaveTextContent("??");
  });

  it("marks an uncertain field italic with a trailing ? and describes its copy action", async () => {
    const user = userEvent.setup();
    const main = await pick(hydrated());
    const panel = within(main).getByRole("region", { name: PANEL });
    await user.click(header(panel));

    const label = within(panel).getByText("Cover letter?");
    expect(label).toHaveClass("italic");
    const copy = within(panel).getByRole("button", { name: "Copy Cover letter" });
    expect(copy).toHaveAccessibleDescription(/^Uncertain: anticipated from the ATS type/);
    const sure = within(panel).getByText("First name");
    expect(sure).not.toHaveClass("italic");
    expect(within(panel).getByRole("button", { name: "Copy First name" })).not.toHaveAttribute(
      "aria-describedby",
    );
    await user.tab();
    expect(document.activeElement?.getAttribute("aria-label")).toMatch(/^Copy /);
  });

  it("warns above the list when the ATS is not recognised, and blocks nothing", async () => {
    const user = userEvent.setup();
    const main = await pick(hydrated(unknownFieldList()));
    const panel = within(main).getByRole("region", { name: PANEL });

    const warning = within(panel).getByText(WARNING);
    expect(header(panel)).toHaveTextContent("8 detected · 8 uncertain");
    await user.click(header(panel));
    const list = within(panel).getByRole("list");
    expect(warning.compareDocumentPosition(list) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    for (const button of within(panel).getAllByRole("button")) expect(button).toBeEnabled();
    expect(panel).toHaveTextContent("ATS: unknown");
  });

  it("copies label: value, or the label alone, and shows the toast", async () => {
    const user = userEvent.setup();
    const write = vi.spyOn(navigator.clipboard, "writeText");
    const main = await pick(hydrated());
    const panel = within(main).getByRole("region", { name: PANEL });
    await user.click(header(panel));

    await user.click(within(panel).getByRole("button", { name: "Copy Email" }));
    await user.click(within(panel).getByRole("button", { name: "Copy Cover letter" }));

    expect(write.mock.calls).toEqual([["Email: alex@example.com"], ["Cover letter"]]);
    expect(await screen.findByText("Copied to clipboard")).toBeInTheDocument();
  });

  it("shows a refused copy as an error banner that tries again", async () => {
    const user = userEvent.setup();
    const write = vi
      .spyOn(navigator.clipboard, "writeText")
      .mockRejectedValueOnce(new Error("the document is not focused"));
    const main = await pick(hydrated());
    const panel = within(main).getByRole("region", { name: PANEL });
    await user.click(header(panel));

    await user.click(within(panel).getByRole("button", { name: "Copy Resume/CV" }));
    const banner = await within(panel).findByRole("alert");
    expect(banner).toHaveTextContent("Field not copied: the document is not focused.");

    await user.click(within(banner).getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(within(panel).queryByRole("alert")).toBeNull());
    expect(write).toHaveBeenLastCalledWith("Resume/CV: C:\\cv\\Alex - CV.docx");
  });

  it("is absent from a snippet-only Offer, which shows the paste form", async () => {
    const main = await pick(fakeApp([offer(6, { field_list: greenhouse() })]));

    expect(within(main).queryByRole("region", { name: PANEL })).toBeNull();
    expect(within(main).getByRole("region", { name: "Full text" })).toBeInTheDocument();
  });

  it("keeps the field list out of the list rows", async () => {
    const app = hydrated();
    await pick(app);

    const listed = await (await app.fetcher("/api/offers", { method: "GET" })).json();
    expect(listed.data[0]).not.toHaveProperty("field_list");
  });
});

describe("reading the field list", () => {
  it.each([
    ["an unknown ATS", { ats: "taleo" }],
    ["an empty registry version", { registry_version: "" }],
    ["an unknown kind", { fields: [expectedField("X", { kind: "essay" as never })] }],
    ["a zero budget", { fields: [expectedField("X", { char_budget: 0 })] }],
    ["a negative budget", { fields: [expectedField("X", { char_budget: -5 })] }],
    ["a fractional budget", { fields: [expectedField("X", { char_budget: 2.5 })] }],
    ["a NaN budget", { fields: [expectedField("X", { char_budget: Number.NaN })] }],
    ["a missing list", null],
  ])("rejects %s", async (_, change) => {
    const fieldList = change === null ? null : { ...greenhouse(), ...change };
    const app = fakeApp([offer(5, { hydration: "pasted", field_list: fieldList as never })]);

    await expect(readOffer(5, app.fetcher)).rejects.toThrow();
  });

  it("accepts a well-formed list", async () => {
    const app = hydrated();

    await expect(readOffer(5, app.fetcher)).resolves.toMatchObject({ field_list: greenhouse() });
  });
});

describe("the clipboard helper", () => {
  it("writes through the given clipboard", async () => {
    const writeText = vi.fn(async () => undefined);

    await copyText("First name: Alex", { writeText });

    expect(writeText).toHaveBeenCalledWith("First name: Alex");
  });

  it("refuses when there is no clipboard", async () => {
    await expect(copyText("x", null)).rejects.toThrow(NO_CLIPBOARD);
  });

  it("appends ? to an uncertain label only once", () => {
    expect(shownLabel(expectedField("Website", { uncertain: true }))).toBe("Website?");
    expect(shownLabel(expectedField("Why here?", { uncertain: true }))).toBe("Why here?");
    expect(shownLabel(expectedField("Email"))).toBe("Email");
  });

  it("builds label: value, or the label alone", () => {
    expect(fieldClipboardText(expectedField("Email", { value: "a@b.c" }))).toBe("Email: a@b.c");
    expect(fieldClipboardText(expectedField("Why this role"))).toBe("Why this role");
  });
});
