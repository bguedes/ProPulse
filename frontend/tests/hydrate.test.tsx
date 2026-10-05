/**
 * Story 3.2 in the detail pane: a snippet-only Offer shows the paste form in place of its package,
 * with the reason stated; storing the text re-reads the detail; selecting stays a single GET.
 */
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { App } from "../src/App";
import { type Fetcher } from "../src/api/http";
import { hydrateOffer, MAX_POSTING_LENGTH, readOffer } from "../src/api/offers";
import { TEXT_FIELD_CLASSES, TextField } from "../src/components/TextField";
import { morningApi } from "../src/offers/useMorningList";
import { deferred, fakeApp, type FakeApp, offer } from "./morning-support";
import { fakeSettings, greenOnboarding, osColourScheme } from "./support";

const POSTING = "The full posting: a Solution Architect for a RAG platform, Paris hybrid.";
const APPLY_URL = "https://jobs.example.com/apply/7";
const CAREERS_URL = "https://careers.thalesgroup.com/fr/fr/job/R0281234/Architecte-IA";

function renderApp(app: FakeApp) {
  osColourScheme(false);
  return render(
    <App onboarding={greenOnboarding()} settings={fakeSettings(null)} morning={morningApi(app.fetcher)} />,
  );
}

async function pick(app: FakeApp, index = 0): Promise<HTMLElement> {
  const list = await screen.findByRole("listbox", { name: "Offers" });
  await waitFor(() => expect(within(list).queryAllByRole("option").length).toBeGreaterThan(0));
  await waitFor(() => expect(app.log).toContain("GET /api/watcher"));
  await userEvent.setup().click(within(list).getAllByRole("option")[index] as HTMLElement);
  const main = screen.getByRole("main");
  await within(main).findByRole("heading", { level: 2 });
  return main;
}

function digest(): FakeApp {
  return fakeApp([offer(7, { score: 61, score_band: "mid", description: null })]);
}

describe("the paste form", () => {
  it("replaces the package of a snippet-only Offer and states why, after a single GET", async () => {
    const app = digest();
    renderApp(app);
    const list = await screen.findByRole("listbox", { name: "Offers" });
    await waitFor(() => expect(within(list).queryAllByRole("option").length).toBe(1));
    await waitFor(() => expect(app.log).toContain("GET /api/watcher"));
    const before = app.log.length;

    await userEvent.setup().click(within(list).getByRole("option"));

    const main = screen.getByRole("main");
    const form = await within(main).findByRole("region", { name: "Full text" });
    expect(app.log.slice(before)).toEqual(["GET /api/offers/7"]);
    expect(form).toHaveTextContent("Offer #7 has only a snippet: paste its full text below");
    expect(form).toHaveTextContent("uv run python -m companion offer hydrate 7, before adapting");
    const posting = within(form).getByRole("textbox", { name: /Full posting/ });
    expect(posting).toHaveAttribute("maxLength", String(MAX_POSTING_LENGTH));
    expect(form).toHaveTextContent("0 / 100 000 characters");
    expect(within(form).getByRole("textbox", { name: /Full posting/ })).toHaveValue("");
    expect(within(form).getByRole("textbox", { name: /Apply URL, optional/ })).toHaveValue("");
    expect(within(form).getByRole("button", { name: "Store the text" })).toBeDisabled();
    // The one link is the listing URL, to a new tab (story 9.1); selecting opened nothing.
    expect([...main.querySelectorAll("a")].map((link) => link.getAttribute("target"))).toEqual(["_blank"]);
  });

  it("is absent from a hydrated Offer, which shows its apply URL as a link to a new tab", async () => {
    const app = fakeApp([offer(8, { hydration: "pasted", apply_url: APPLY_URL })]);
    renderApp(app);

    const main = await pick(app);

    expect(within(main).queryByRole("region", { name: "Full text" })).toBeNull();
    const url = within(main).getByRole("link", { name: APPLY_URL });
    expect(url).toHaveAttribute("href", APPLY_URL);
    expect(url).toHaveAttribute("target", "_blank");
    expect(url).toHaveAttribute("rel", "noopener noreferrer");
  });

  it("stores the text and the URL, reads the detail again, announces it and focuses the heading", async () => {
    const app = digest();
    const user = userEvent.setup();
    renderApp(app);
    const main = await pick(app);
    const form = within(main).getByRole("region", { name: "Full text" });
    await user.type(within(form).getByRole("textbox", { name: /Full posting/ }), POSTING);
    await user.type(within(form).getByRole("textbox", { name: /Apply URL/ }), APPLY_URL);
    expect(form).toHaveTextContent(`${POSTING.length} / 100 000 characters`);
    const before = app.log.length;

    await user.click(within(form).getByRole("button", { name: "Store the text" }));

    await waitFor(() => expect(within(main).queryByRole("region", { name: "Full text" })).toBeNull());
    expect(app.log[before]).toBe("POST /api/offers/7/hydrate");
    expect(app.log.slice(before)).toContain("GET /api/offers/7");
    expect(app.bodies.at(-1)).toEqual({ text: POSTING, apply_url: APPLY_URL });
    await waitFor(() => expect(within(main).getByRole("heading", { level: 2 })).toHaveFocus());
    const status = screen.getByText("Text stored, queued for scoring.");
    expect(status).toHaveAttribute("role", "status");
    // A hydrated Offer's pane is now its Application Brief (story 3.9B).
    expect(within(main).getByText("Application Brief · File № 007")).toBeInTheDocument();
    expect(app.log.slice(before)).toContain("GET /api/offers/7/brief");
    expect(within(main).getByText(APPLY_URL)).toBeInTheDocument();
    expect(app.log.filter((line) => line.startsWith("POST")).length).toBe(1);
  });

  it("sends a blank apply URL as none, and trims a padded one", async () => {
    const app = digest();
    const user = userEvent.setup();
    renderApp(app);
    const main = await pick(app);
    const form = within(main).getByRole("region", { name: "Full text" });
    await user.type(within(form).getByRole("textbox", { name: /Full posting/ }), POSTING);
    await user.type(within(form).getByRole("textbox", { name: /Apply URL/ }), "   ");

    await user.click(within(form).getByRole("button", { name: "Store the text" }));

    await waitFor(() => expect(app.log).toContain("POST /api/offers/7/hydrate"));
    expect(app.bodies.at(-1)).toEqual({ text: POSTING, apply_url: null });
    const sent: string[] = [];
    const fetcher: Fetcher = (input, init) => {
      sent.push(String(init?.body));
      return app.fetcher(input, init);
    };
    await hydrateOffer(7, POSTING, `  ${APPLY_URL}\n`, fetcher);
    expect(JSON.parse(sent[0] ?? "{}")).toEqual({ text: POSTING, apply_url: APPLY_URL });
  });

  it("sends no second post before the detail is read again", async () => {
    const app = digest();
    const read = deferred<void>();
    const user = userEvent.setup();
    renderApp(app);
    const main = await pick(app);
    const form = within(main).getByRole("region", { name: "Full text" });
    await user.type(within(form).getByRole("textbox", { name: /Full posting/ }), POSTING);
    app.detailGates.set(7, read);
    const button = within(form).getByRole("button", { name: "Store the text" });

    await user.click(button);
    await waitFor(() => expect(app.log.slice(-1)[0]).toBe("GET /api/offers/7"));
    await user.click(button);

    expect(button).toBeDisabled();
    expect(app.log.filter((line) => line === "POST /api/offers/7/hydrate").length).toBe(1);
    read.resolve();
    await waitFor(() => expect(within(main).queryByRole("region", { name: "Full text" })).toBeNull());
  });

  it("keeps another Offer usable while one is being stored", async () => {
    const app = fakeApp([
      offer(7, { score: 61, score_band: "mid", description: null }),
      offer(6, { score: 50, score_band: "low", description: null }),
    ]);
    const gate = deferred<void>();
    app.hydrateGate = gate;
    const user = userEvent.setup();
    renderApp(app);
    const main = await pick(app, 0);
    const first = within(main).getByRole("region", { name: "Full text" });
    await user.type(within(first).getByRole("textbox", { name: /Full posting/ }), POSTING);
    await user.click(within(first).getByRole("button", { name: "Store the text" }));
    await waitFor(() => expect(app.log).toContain("POST /api/offers/7/hydrate"));

    const rows = within(screen.getByRole("listbox", { name: "Offers" })).getAllByRole("option");
    await user.click(rows[1] as HTMLElement);

    const next = await within(main).findByRole("region", { name: "Full text" });
    await waitFor(() => expect(next).toHaveTextContent("offer hydrate 6"));
    const text = within(next).getByRole("textbox", { name: /Full posting/ });
    expect(text).toBeEnabled();
    await user.type(text, "B");
    expect(within(next).getByRole("button", { name: "Store the text" })).toBeEnabled();
    gate.resolve();
    await waitFor(() =>
      expect(app.offers.find((row) => row.display_no === 7)?.hydration).toBe("pasted"),
    );
    expect(within(main).getByRole("region", { name: "Full text" })).toHaveTextContent(
      "offer hydrate 6",
    );
  });

  it("waits while the store is in flight", async () => {
    const app = digest();
    const gate = deferred<void>();
    app.hydrateGate = gate;
    const user = userEvent.setup();
    renderApp(app);
    const main = await pick(app);
    const form = within(main).getByRole("region", { name: "Full text" });
    const text = within(form).getByRole("textbox", { name: /Full posting/ });
    await user.type(text, POSTING);

    await user.click(within(form).getByRole("button", { name: "Store the text" }));

    await waitFor(() => expect(text).toBeDisabled());
    expect(within(form).getByRole("button", { name: "Store the text" })).toBeDisabled();
    gate.resolve();
    await waitFor(() => expect(within(main).queryByRole("region", { name: "Full text" })).toBeNull());
  });

  it("names a refusal inline, keeps the text, and its retry stores it again", async () => {
    const app = digest();
    app.hydrateRefusal = { status: 422, code: "invalid_input", message: "apply_url: must name a host" };
    const user = userEvent.setup();
    renderApp(app);
    const main = await pick(app);
    const form = within(main).getByRole("region", { name: "Full text" });
    const text = within(form).getByRole("textbox", { name: /Full posting/ });
    await user.type(text, POSTING);
    await user.click(within(form).getByRole("button", { name: "Store the text" }));

    const banner = await within(form).findByRole("alert");
    expect(banner).toHaveTextContent("Text not stored: apply_url: must name a host.");
    expect(text).toHaveValue(POSTING);

    app.hydrateRefusal = null;
    await user.click(within(banner).getByRole("button"));

    await waitFor(() => expect(within(main).queryByRole("region", { name: "Full text" })).toBeNull());
    expect(app.log.filter((line) => line === "POST /api/offers/7/hydrate").length).toBe(2);
  });

  it("keeps a refusal against its Offer: none on another, back on its own", async () => {
    const app = fakeApp([
      offer(7, { score: 61, score_band: "mid", description: null }),
      offer(6, { score: 50, score_band: "low", description: null }),
    ]);
    app.hydrateRefusal = { status: 500, code: "store_unavailable", message: "the store failed" };
    const user = userEvent.setup();
    renderApp(app);
    const main = await pick(app, 0);
    const form = within(main).getByRole("region", { name: "Full text" });
    await user.type(within(form).getByRole("textbox", { name: /Full posting/ }), POSTING);
    await user.click(within(form).getByRole("button", { name: "Store the text" }));
    await within(form).findByRole("alert");

    await user.click(within(screen.getByRole("listbox", { name: "Offers" })).getAllByRole("option")[1] as HTMLElement);

    const next = await within(main).findByRole("region", { name: "Full text" });
    await waitFor(() => expect(next).toHaveTextContent("offer hydrate 6"));
    expect(within(next).queryByRole("alert")).toBeNull();
    expect(within(next).getByRole("textbox", { name: /Full posting/ })).toHaveValue("");

    const rows = within(screen.getByRole("listbox", { name: "Offers" })).getAllByRole("option");
    await user.click(rows[0] as HTMLElement);

    await waitFor(() =>
      expect(within(main).getByRole("region", { name: "Full text" })).toHaveTextContent(
        "offer hydrate 7",
      ),
    );
    expect(await within(main).findByRole("alert")).toHaveTextContent(
      "Text not stored: the store failed.",
    );
  });

  it("offers no retry once the text is blank", async () => {
    const app = digest();
    app.hydrateRefusal = { status: 500, code: "store_unavailable", message: "the store failed" };
    const user = userEvent.setup();
    renderApp(app);
    const main = await pick(app);
    const form = within(main).getByRole("region", { name: "Full text" });
    const text = within(form).getByRole("textbox", { name: /Full posting/ });
    await user.type(text, POSTING);
    await user.click(within(form).getByRole("button", { name: "Store the text" }));
    const banner = await within(form).findByRole("alert");
    expect(within(banner).getByRole("button")).toBeInTheDocument();

    await user.clear(text);

    expect(within(form).getByRole("alert")).toBeInTheDocument();
    expect(within(within(form).getByRole("alert")).queryByRole("button")).toBeNull();
    expect(app.log.filter((line) => line.startsWith("POST")).length).toBe(1);
  });

  it("says a careers link is enough, and submits a URL alone (story 8.4c)", async () => {
    const app = digest();
    const user = userEvent.setup();
    renderApp(app);
    const main = await pick(app);
    const form = within(main).getByRole("region", { name: "Full text" });
    expect(form).toHaveTextContent("A link on a careers site ProPulse reads is enough");
    const button = within(form).getByRole("button", { name: "Store the text" });
    expect(button).toBeDisabled();

    await user.type(within(form).getByRole("textbox", { name: /Apply URL/ }), CAREERS_URL);
    expect(button).toBeEnabled();
    const before = app.log.length;
    await user.click(button);

    await waitFor(() => expect(within(main).queryByRole("region", { name: "Full text" })).toBeNull());
    expect(app.log[before]).toBe("POST /api/offers/7/hydrate");
    expect(app.bodies.at(-1)).toEqual({ text: "", apply_url: CAREERS_URL });
    expect(app.offers.find((row) => row.display_no === 7)?.hydration).toBe("driven");
    expect(within(main).getByText("Application Brief · File № 007")).toBeInTheDocument();
  });

  it("names a URL it cannot read inline and keeps the typed URL", async () => {
    const app = digest();
    app.hydrateRefusal = {
      status: 422,
      code: "apply_url_not_readable",
      message: "ProPulse can't read careers.unknown.com: paste the posting text too.",
    };
    const user = userEvent.setup();
    renderApp(app);
    const main = await pick(app);
    const form = within(main).getByRole("region", { name: "Full text" });
    const url = within(form).getByRole("textbox", { name: /Apply URL/ });
    await user.type(url, "https://careers.unknown.com/job/1");

    await user.click(within(form).getByRole("button", { name: "Store the text" }));

    const banner = await within(form).findByRole("alert");
    expect(banner).toHaveTextContent(
      "Text not stored: ProPulse can't read careers.unknown.com: paste the posting text too.",
    );
    expect(banner.textContent).not.toContain("too..");
    expect(url).toHaveValue("https://careers.unknown.com/job/1");
    expect(within(form).getByRole("textbox", { name: /Full posting/ })).toHaveValue("");
    expect(app.offers.find((row) => row.display_no === 7)?.hydration).toBe("snippet_only");
  });

  it("leaves the keyboard layer alone while typing: `s` is a letter, not the dream chord", async () => {
    const app = digest();
    const user = userEvent.setup();
    renderApp(app);
    const main = await pick(app);
    const text = within(main).getByRole("textbox", { name: /Full posting/ });

    await user.type(text, "skills");

    expect(text).toHaveValue("skills");
    expect(app.log.some((line) => line.startsWith("PUT"))).toBe(false);
  });
});

describe("the text field primitive", () => {
  it("is labelled, tokens only, sharp and ink-bordered", async () => {
    const onChange = vi.fn();
    render(<TextField label="Apply URL" hint="Never opened." value="" onChange={onChange} />);

    const field = screen.getByRole("textbox", { name: /Apply URL/ });
    expect(field.className).toContain(TEXT_FIELD_CLASSES);
    expect(TEXT_FIELD_CLASSES).toContain("rounded-none");
    expect(TEXT_FIELD_CLASSES).toContain("border-rule");
    expect(field).toHaveAttribute("type", "url");
    await userEvent.setup().type(field, "x");
    expect(onChange).toHaveBeenCalledWith("x");
  });

  it("is a textarea when multi-line", () => {
    render(<TextField label="Full posting" value="a" onChange={() => undefined} multiline />);

    expect(screen.getByRole("textbox", { name: "Full posting" }).tagName).toBe("TEXTAREA");
  });
});

describe("the hydrate client", () => {
  function answering(data: unknown): Fetcher {
    return () =>
      Promise.resolve(
        new Response(JSON.stringify({ ok: true, error: null, meta: {}, data }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      );
  }

  it("posts the text with the app's client header and answers the stored Offer", async () => {
    const stored = offer(7, { hydration: "pasted", description: POSTING });
    const calls: [string, RequestInit | undefined][] = [];
    const fetcher: Fetcher = (input, init) => {
      calls.push([input, init]);
      return answering({ previous_hydration: "snippet_only", application_created: true, offer: stored })(
        input,
        init,
      );
    };

    await expect(hydrateOffer(7, POSTING, "", fetcher)).resolves.toEqual(stored);

    const [path, init] = calls[0] ?? ["", undefined];
    expect(path).toBe("/api/offers/7/hydrate");
    expect(init?.method).toBe("POST");
    expect(new Headers(init?.headers).get("X-ProPulse-Client")).toBe("app");
    expect(JSON.parse(String(init?.body))).toEqual({ text: POSTING, apply_url: null });
  });

  it.each([
    ["no data object", ["x"]],
    ["no Offer", { previous_hydration: "snippet_only" }],
    ["an apply URL that is not a string", { offer: offer(7, { apply_url: 7 as unknown as string }) }],
  ])("refuses an unreadable answer: %s", async (_, data) => {
    await expect(hydrateOffer(7, POSTING, "", answering(data))).rejects.toMatchObject({
      code: "unreadable",
    });
  });

  it("reads a detail's apply URL", async () => {
    const stored = offer(7, { apply_url: APPLY_URL });

    await expect(readOffer(7, answering(stored))).resolves.toEqual(stored);
  });
});
