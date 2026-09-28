/**
 * The global keyboard map (story 2.9): the chord registry, the layered Escape, and `g d` on the
 * dashboard.
 */
import { act, render, renderHook, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { App } from "../src/App";
import { COST_CAP_EXCEEDED, type Fetcher, readInit, requestData } from "../src/api/http";
import type { CostApi } from "../src/cost/useCostMeter";
import { CHORD_TIMEOUT_MS, chordPending, holdChords, registerChord } from "../src/keyboard/chords";
import { escapeDepth, useEscape } from "../src/keyboard/useEscape";
import { morningApi } from "../src/offers/useMorningList";
import { fakeApp, offer } from "./morning-support";
import { fakeSettings, greenOnboarding, osColourScheme } from "./support";

function press(key: string, target: Element = document.body, init: KeyboardEventInit = {}): KeyboardEvent {
  const event = new KeyboardEvent("keydown", { key, bubbles: true, cancelable: true, ...init });
  act(() => {
    target.dispatchEvent(event);
  });
  return event;
}

describe("the chord registry", () => {
  let unregister: (() => void)[] = [];
  const handler = vi.fn();

  beforeEach(() => {
    vi.useFakeTimers();
    handler.mockReset();
    unregister = [registerChord("g d", handler)];
  });

  afterEach(() => {
    for (const release of unregister) release();
    vi.useRealTimers();
  });

  it("runs the handler of a two-key sequence typed within 1000 ms", () => {
    press("g");
    vi.advanceTimersByTime(CHORD_TIMEOUT_MS);
    const second = press("d");

    expect(CHORD_TIMEOUT_MS).toBe(1000);
    expect(handler).toHaveBeenCalledOnce();
    expect(second.defaultPrevented).toBe(true);
  });

  it("lets a modifier-only keydown pass: g, then Shift+D, fires", () => {
    press("g");
    for (const key of ["Shift", "Control", "Alt", "Meta", "CapsLock"]) press(key);
    press("D", document.body, { shiftKey: true });

    expect(handler).toHaveBeenCalledOnce();
  });

  it("reports a pending first key until its second key or the timeout", () => {
    expect(chordPending()).toBe(false);
    press("g");
    expect(chordPending()).toBe(true);
    vi.advanceTimersByTime(CHORD_TIMEOUT_MS + 1);
    expect(chordPending()).toBe(false);
    press("g");
    press("s");
    expect(chordPending()).toBe(false);
  });

  it("does nothing when the second key comes too late", () => {
    press("g");
    vi.advanceTimersByTime(1200);
    press("d");

    expect(handler).not.toHaveBeenCalled();
  });

  it("does nothing for the second key alone, or another key in between", () => {
    press("d");
    press("g");
    press("x");
    press("d");

    expect(handler).not.toHaveBeenCalled();
  });

  it("stops after unregistering", () => {
    unregister.pop()?.();

    press("g");
    press("d");

    expect(handler).not.toHaveBeenCalled();
  });

  it("does nothing, and reports nothing, for a sequence nothing registered", () => {
    const errors = vi.spyOn(console, "error");
    for (const key of ["h", "a", "s"]) {
      press("g");
      const event = press(key);
      expect(event.defaultPrevented).toBe(false);
    }

    expect(handler).not.toHaveBeenCalled();
    expect(errors).not.toHaveBeenCalled();
  });

  it.each([
    ["Ctrl", { ctrlKey: true }],
    ["Alt", { altKey: true }],
    ["Meta", { metaKey: true }],
  ])("ignores keys pressed with %s", (_, modifier) => {
    press("g", document.body, modifier);
    press("d", document.body, modifier);
    press("g");
    press("d", document.body, modifier);

    expect(handler).not.toHaveBeenCalled();
  });

  it.each(["input", "textarea", "select", "contenteditable"])("ignores typing in a %s", (kind) => {
    const field =
      kind === "contenteditable" ? document.createElement("div") : document.createElement(kind);
    if (kind === "contenteditable") field.setAttribute("contenteditable", "true");
    document.body.append(field);

    press("g", field);
    press("d", field);

    expect(handler).not.toHaveBeenCalled();
    field.remove();
  });

  it("ignores a key a component already handled", () => {
    press("g");
    const handled = new KeyboardEvent("keydown", { key: "d", bubbles: true, cancelable: true });
    handled.preventDefault();
    act(() => {
      document.body.dispatchEvent(handled);
    });

    expect(handler).not.toHaveBeenCalled();
  });

  it("ignores every key while a hold is taken, and acts again once released", () => {
    const release = holdChords();
    press("g");
    press("d");
    expect(handler).not.toHaveBeenCalled();

    release();
    release(); // a second release changes nothing
    press("g");
    press("d");

    expect(handler).toHaveBeenCalledOnce();
  });

  it("refuses a duplicate or a malformed chord", () => {
    expect(() => registerChord("g d", () => undefined)).toThrow(/already registered/);
    expect(() => registerChord("gd", () => undefined)).toThrow(/two single keys/);
    expect(() => registerChord("g d x", () => undefined)).toThrow(/two single keys/);
  });
});

describe("the Escape stack", () => {
  it("lets only the latest active layer handle Escape, and stops there", () => {
    const first = vi.fn();
    const second = vi.fn();
    const one = renderHook(() => useEscape(first));
    const two = renderHook(() => useEscape(second));
    expect(escapeDepth()).toBe(2);

    const event = press("Escape");

    expect(second).toHaveBeenCalledOnce();
    expect(first).not.toHaveBeenCalled();
    expect(event.defaultPrevented).toBe(true);

    two.unmount();
    press("Escape");
    expect(first).toHaveBeenCalledOnce();
    one.unmount();
    expect(escapeDepth()).toBe(0);
  });

  it("skips an inactive layer, and puts a re-activated one on top", () => {
    const first = vi.fn();
    const second = vi.fn();
    const one = renderHook(({ active }) => useEscape(first, active), {
      initialProps: { active: true },
    });
    const two = renderHook(() => useEscape(second));

    one.rerender({ active: false });
    press("Escape");
    expect(second).toHaveBeenCalledOnce();

    one.rerender({ active: true });
    press("Escape");
    expect(first).toHaveBeenCalledOnce();
    expect(second).toHaveBeenCalledOnce();
    one.unmount();
    two.unmount();
  });

  it("calls the latest handler a layer was given", () => {
    const early = vi.fn();
    const late = vi.fn();
    const layer = renderHook(({ handler }) => useEscape(handler), {
      initialProps: { handler: early },
    });

    layer.rerender({ handler: late });
    press("Escape");

    expect(late).toHaveBeenCalledOnce();
    expect(early).not.toHaveBeenCalled();
    layer.unmount();
  });

  it("leaves an Escape another handler consumed, or one typed during composition", () => {
    const handler = vi.fn();
    const layer = renderHook(() => useEscape(handler));

    const consumed = new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true });
    consumed.preventDefault();
    act(() => {
      document.body.dispatchEvent(consumed);
    });
    press("Escape", document.body, { isComposing: true });

    expect(handler).not.toHaveBeenCalled();
    layer.unmount();
  });

  it("does nothing when no layer is active", () => {
    expect(press("Escape").defaultPrevented).toBe(false);
  });
});

const REFUSAL: Fetcher = () =>
  Promise.resolve(
    new Response(
      JSON.stringify({
        ok: false,
        data: null,
        error: { code: COST_CAP_EXCEEDED, message: "the monthly cost cap would be exceeded" },
        meta: {},
      }),
      { status: 503, headers: { "Content-Type": "application/json" } },
    ),
  );

const QUIET_COST: CostApi = {
  read: () =>
    Promise.resolve({ month: "2026-09", spent_micro_eur: 0, cap_micro_eur: 10_000_000, state: "ok" }),
};

async function dashboard() {
  osColourScheme(false);
  const app = fakeApp([
    offer(41, { score: 94, score_band: "high" }),
    offer(40, { score: 87, score_band: "high" }),
    offer(39, { score: 71, score_band: "mid" }),
  ]);
  const view = render(
    <App
      onboarding={greenOnboarding()}
      settings={fakeSettings(null)}
      morning={morningApi(app.fetcher)}
      cost={QUIET_COST}
    />,
  );
  const list = await screen.findByRole("listbox", { name: "Offers" });
  await waitFor(() => expect(within(list).getAllByRole("option")).toHaveLength(3));
  return { app, view, options: within(list).getAllByRole("option") };
}

describe("g d on the dashboard", () => {
  it("focuses the rail's listbox on the first Offer when none is selected", async () => {
    const { options } = await dashboard();
    const user = userEvent.setup();

    await user.keyboard("gd");

    expect(options[0]).toHaveFocus();
  });

  it("focuses the selected Offer", async () => {
    const { options } = await dashboard();
    const user = userEvent.setup();
    await user.click(options[2] as HTMLElement);
    await screen.findByRole("heading", { level: 2, name: "Role 39" });
    screen.getByRole("button", { name: "Run the Watcher now" }).focus();

    await user.keyboard("gd");

    expect(options[2]).toHaveFocus();
  });

  it("does nothing for g h, g a or g s, with no console error", async () => {
    const { options } = await dashboard();
    const errors = vi.spyOn(console, "error");
    const user = userEvent.setup();
    const toggle = screen.getByRole("button", { name: /switch to/ });
    toggle.focus();

    await user.keyboard("gh");
    await user.keyboard("ga");
    await user.keyboard("gs");

    expect(toggle).toHaveFocus();
    expect(options.some((option) => option === document.activeElement)).toBe(false);
    expect(errors).not.toHaveBeenCalled();
  });

  it("does not navigate while typing in an input", async () => {
    const { options } = await dashboard();
    const input = document.createElement("input");
    document.body.append(input);
    const user = userEvent.setup();
    input.focus();

    await user.keyboard("gd");

    expect(input).toHaveFocus();
    expect(input).toHaveValue("gd");
    expect(options[0]).not.toHaveFocus();
    input.remove();
  });

  it("is ignored while the cost cap modal is open; Esc closes it and focus returns", async () => {
    const { options } = await dashboard();
    const user = userEvent.setup();
    const origin = screen.getByRole("button", { name: "Run the Watcher now" });
    origin.focus();
    await act(async () => {
      await requestData(REFUSAL, "/api/offers/41/package", readInit()).catch(() => undefined);
    });
    const dialog = await screen.findByRole("dialog", { name: "Cost cap reached" });
    expect(dialog).toHaveFocus();

    await user.keyboard("gd");

    expect(dialog).toHaveFocus();
    expect(options[0]).not.toHaveFocus();
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(origin).toHaveFocus();

    await user.keyboard("gd");
    expect(options[0]).toHaveFocus();
  });

  it("lets g s alone in the rail: no dream save, while s by itself still toggles", async () => {
    const { app, options } = await dashboard();
    const user = userEvent.setup();
    await user.click(options[1] as HTMLElement);
    await screen.findByRole("heading", { level: 2, name: "Role 40" });
    expect(options[1]).toHaveFocus();

    await user.keyboard("gs");
    expect(app.log).not.toContain("PUT /api/offers/40/dream");

    await user.keyboard("s");
    await waitFor(() => expect(app.log).toContain("PUT /api/offers/40/dream"));
    expect(app.bodies).toEqual([{ is_dream: true }]);
  });

  it("unregisters g d when the dashboard unmounts", async () => {
    const { view, options } = await dashboard();
    const outside = document.createElement("button");
    document.body.append(outside);

    view.unmount();

    outside.focus();
    await userEvent.setup().keyboard("gd");
    expect(outside).toHaveFocus();
    expect(options[0]).not.toHaveFocus();
    let again: (() => void) | undefined;
    expect(() => {
      again = registerChord("g d", () => undefined);
    }).not.toThrow();
    again?.();
    outside.remove();
  });
});
