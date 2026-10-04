import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { App } from "../src/App";
import { deferred, fakeSettings, osColourScheme, quietMorning, greenOnboarding } from "./support";
import type { UiSettings } from "../src/api/settings";

function theme(): string | undefined {
  return document.documentElement.dataset["theme"];
}

function toggle(): HTMLElement {
  return screen.getByRole("button", { name: /switch to/ });
}

describe("the colour mode", () => {
  it("follows a dark OS on first launch, with no stored preference", async () => {
    osColourScheme(true);
    const settings = fakeSettings(null);

    render(<App onboarding={greenOnboarding()} settings={settings} morning={quietMorning()} />);

    await waitFor(() => expect(toggle()).toHaveTextContent("LAMPLIGHT"));
    expect(theme()).toBe("lamplight");
    expect(toggle()).toHaveAccessibleName("Lamplight — switch to Daylight");
    expect(settings.saved).toEqual([]);
  });

  it("follows a light OS on first launch", async () => {
    osColourScheme(false);

    render(<App onboarding={greenOnboarding()} settings={fakeSettings(null)} morning={quietMorning()} />);

    await waitFor(() => expect(toggle()).toHaveTextContent("DAYLIGHT"));
    expect(theme()).toBe("daylight");
    expect(toggle()).toHaveAccessibleName("Daylight — switch to Lamplight");
    expect(toggle()).not.toHaveAttribute("aria-pressed");
  });

  it("lets a stored preference win over the OS", async () => {
    osColourScheme(true);

    render(<App onboarding={greenOnboarding()} settings={fakeSettings("daylight")} morning={quietMorning()} />);

    await waitFor(() => expect(toggle()).toHaveTextContent("DAYLIGHT"));
    expect(theme()).toBe("daylight");
  });

  it("follows later OS changes until the user picks, then ignores them", async () => {
    const os = osColourScheme(false);
    const settings = fakeSettings(null);
    render(<App onboarding={greenOnboarding()} settings={settings} morning={quietMorning()} />);
    await waitFor(() => expect(theme()).toBe("daylight"));

    act(() => os.set(true));
    expect(theme()).toBe("lamplight");
    expect(toggle()).toHaveTextContent("LAMPLIGHT");

    fireEvent.click(toggle());
    expect(theme()).toBe("daylight");
    act(() => os.set(false));
    act(() => os.set(true));

    expect(theme()).toBe("daylight");
    await waitFor(() => expect(settings.saved).toEqual(["daylight"]));
  });

  it("ignores OS changes once a stored preference is read", async () => {
    const os = osColourScheme(false);
    render(<App onboarding={greenOnboarding()} settings={fakeSettings("daylight")} morning={quietMorning()} />);
    await waitFor(() => expect(theme()).toBe("daylight"));
    await act(async () => {
      await Promise.resolve();
    });

    act(() => os.set(true));

    expect(theme()).toBe("daylight");
  });

  it("flips data-theme in the same tick as the click, then stores the pick", async () => {
    osColourScheme(false);
    const settings = fakeSettings(null);
    render(<App onboarding={greenOnboarding()} settings={settings} morning={quietMorning()} />);
    await waitFor(() => expect(theme()).toBe("daylight"));

    fireEvent.click(toggle());

    expect(theme()).toBe("lamplight");
    expect(toggle()).toHaveTextContent("LAMPLIGHT");
    expect(toggle()).toHaveAccessibleName("Lamplight — switch to Daylight");
    await waitFor(() => expect(settings.saved).toEqual(["lamplight"]));
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it.each(["{Enter}", " "])("toggles from the keyboard with %j", async (key) => {
    osColourScheme(false);
    const settings = fakeSettings(null);
    const user = userEvent.setup();
    render(<App onboarding={greenOnboarding()} settings={settings} morning={quietMorning()} />);
    await waitFor(() => expect(theme()).toBe("daylight"));

    await user.tab(); // RUN WATCHER, then the toggle
    await user.tab();
    expect(toggle()).toHaveFocus();
    await user.keyboard(key);

    expect(theme()).toBe("lamplight");
    await waitFor(() => expect(settings.saved).toEqual(["lamplight"]));
  });

  it("keeps the new mode and shows an error banner atop the main pane when the save fails", async () => {
    osColourScheme(false);
    render(<App onboarding={greenOnboarding()} settings={fakeSettings(null, { failSaves: true })} morning={quietMorning()} />);
    await waitFor(() => expect(theme()).toBe("daylight"));

    fireEvent.click(toggle());

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(
      "Colour mode not saved: the encrypted store could not be read or written. " +
        "It holds until the page is reloaded.",
    );
    expect(alert.closest("main")).not.toBeNull();
    expect(alert.closest("header")).toBeNull();
    expect(theme()).toBe("lamplight");
    expect(toggle()).toHaveTextContent("LAMPLIGHT");
  });

  it("clears the error once a later save succeeds", async () => {
    osColourScheme(false);
    const settings = fakeSettings(null, { failSaves: true });
    render(<App onboarding={greenOnboarding()} settings={settings} morning={quietMorning()} />);
    await waitFor(() => expect(theme()).toBe("daylight"));
    fireEvent.click(toggle());
    await screen.findByRole("alert");

    settings.save = (next) => Promise.resolve({ theme: next });
    fireEvent.click(toggle());

    await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
    expect(theme()).toBe("daylight");
  });

  it("keeps the user's pick when the stored preference arrives after it", async () => {
    osColourScheme(false);
    const read = deferred<UiSettings>();
    const settings = { ...fakeSettings(null), read: () => read.promise };
    render(<App onboarding={greenOnboarding()} settings={settings} morning={quietMorning()} />);

    fireEvent.click(toggle());
    await act(async () => {
      read.resolve({ theme: "daylight" });
      await read.promise;
    });

    expect(theme()).toBe("lamplight");
  });

  it("stores rapid picks one at a time, in order", async () => {
    osColourScheme(false);
    const order: string[] = [];
    const first = deferred<{ theme: "lamplight" }>();
    const settings = {
      read: () => Promise.resolve<UiSettings>({ theme: null }),
      save: (next: "daylight" | "lamplight") => {
        order.push(`start ${next}`);
        if (next === "lamplight") return first.promise.then((value) => {
          order.push("end lamplight");
          return value;
        });
        order.push("end daylight");
        return Promise.resolve({ theme: next });
      },
    };
    render(<App onboarding={greenOnboarding()} settings={settings} morning={quietMorning()} />);
    await waitFor(() => expect(theme()).toBe("daylight"));

    fireEvent.click(toggle());
    fireEvent.click(toggle());
    await act(async () => {
      await Promise.resolve();
    });
    expect(order).toEqual(["start lamplight"]);
    await act(async () => {
      first.resolve({ theme: "lamplight" });
      await first.promise;
    });

    await waitFor(() =>
      expect(order).toEqual(["start lamplight", "end lamplight", "start daylight", "end daylight"]),
    );
    expect(theme()).toBe("daylight");
  });

  it("keeps following the OS when the stored preference cannot be read", async () => {
    osColourScheme(true);
    const settings = { ...fakeSettings(null), read: () => Promise.reject(new Error("down")) };

    render(<App onboarding={greenOnboarding()} settings={settings} morning={quietMorning()} />);

    await waitFor(() => expect(theme()).toBe("lamplight"));
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("recovers from a save that throws synchronously", async () => {
    osColourScheme(false);
    const saved: string[] = [];
    let calls = 0;
    const settings = {
      read: () => Promise.resolve<UiSettings>({ theme: null }),
      save: (next: "daylight" | "lamplight") => {
        calls += 1;
        if (calls === 1) throw new Error("the app did not answer");
        saved.push(next);
        return Promise.resolve({ theme: next });
      },
    };
    render(<App onboarding={greenOnboarding()} settings={settings} morning={quietMorning()} />);
    await waitFor(() => expect(theme()).toBe("daylight"));

    fireEvent.click(toggle());
    expect(await screen.findByRole("alert")).toHaveTextContent("the app did not answer");
    fireEvent.click(toggle());

    await waitFor(() => expect(saved).toEqual(["daylight"]));
    await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
  });

  it("shows an earlier failure while a later save is still pending", async () => {
    osColourScheme(false);
    const second = deferred<{ theme: "daylight" }>();
    let calls = 0;
    const settings = {
      read: () => Promise.resolve<UiSettings>({ theme: null }),
      save: (next: "daylight" | "lamplight") => {
        calls += 1;
        return calls === 1
          ? Promise.reject(new Error("store down"))
          : second.promise.then(() => ({ theme: next }));
      },
    };
    render(<App onboarding={greenOnboarding()} settings={settings} morning={quietMorning()} />);
    await waitFor(() => expect(theme()).toBe("daylight"));

    fireEvent.click(toggle());
    fireEvent.click(toggle());

    expect(await screen.findByRole("alert")).toHaveTextContent("store down");
    await act(async () => {
      second.resolve({ theme: "daylight" });
      await second.promise;
    });
    await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
  });

  it("shows the failure of a save that follows a success", async () => {
    osColourScheme(false);
    let calls = 0;
    const settings = {
      read: () => Promise.resolve<UiSettings>({ theme: null }),
      save: (next: "daylight" | "lamplight") => {
        calls += 1;
        return calls === 1
          ? Promise.resolve({ theme: next })
          : Promise.reject(new Error("store down"));
      },
    };
    render(<App onboarding={greenOnboarding()} settings={settings} morning={quietMorning()} />);
    await waitFor(() => expect(theme()).toBe("daylight"));

    fireEvent.click(toggle());
    fireEvent.click(toggle());

    expect(await screen.findByRole("alert")).toHaveTextContent("store down");
    expect(theme()).toBe("daylight");
  });

  it("names the app when a save fails without a reason", async () => {
    osColourScheme(false);
    const settings = {
      read: () => Promise.resolve<UiSettings>({ theme: null }),
      save: () => Promise.reject(new Error("")),
    };
    render(<App onboarding={greenOnboarding()} settings={settings} morning={quietMorning()} />);
    await waitFor(() => expect(theme()).toBe("daylight"));

    fireEvent.click(toggle());

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Colour mode not saved: the app did not answer.",
    );
  });
});

describe("the first paint", () => {
  it("keeps the shell hidden until the stored mode is read", async () => {
    osColourScheme(false);
    document.documentElement.dataset["themePending"] = "";
    const read = deferred<UiSettings>();
    render(<App onboarding={greenOnboarding()} settings={{ ...fakeSettings(null), read: () => read.promise }} morning={quietMorning()} />);

    expect(document.documentElement.dataset["themePending"]).toBe("");
    await act(async () => {
      read.resolve({ theme: "lamplight" });
      await read.promise;
    });

    expect(theme()).toBe("lamplight");
    expect(document.documentElement.dataset["themePending"]).toBeUndefined();
  });

  it("shows the shell when the read fails", async () => {
    osColourScheme(false);
    document.documentElement.dataset["themePending"] = "";

    render(
      <App onboarding={greenOnboarding()} settings={{ ...fakeSettings(null), read: () => Promise.reject(new Error("x")) }} morning={quietMorning()} />,
    );

    await waitFor(() =>
      expect(document.documentElement.dataset["themePending"]).toBeUndefined(),
    );
  });

  it("shows the shell after 300 ms when the read hangs", () => {
    vi.useFakeTimers();
    try {
      osColourScheme(false);
      document.documentElement.dataset["themePending"] = "";
      render(
        <App onboarding={greenOnboarding()} settings={{ ...fakeSettings(null), read: () => new Promise(() => undefined) }} morning={quietMorning()} />,
      );

      act(() => vi.advanceTimersByTime(299));
      expect(document.documentElement.dataset["themePending"]).toBe("");
      act(() => vi.advanceTimersByTime(1));
      expect(document.documentElement.dataset["themePending"]).toBeUndefined();
    } finally {
      vi.useRealTimers();
    }
  });
});
