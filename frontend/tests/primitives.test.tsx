/**
 * The shared primitives of the interaction contract (story 2.9): GhostButton,
 * InlineErrorBanner and the toast.
 */
import { act, render, renderHook, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { GhostButton } from "../src/components/GhostButton";
import { InlineErrorBanner } from "../src/components/InlineErrorBanner";
import { packageCopied, TOAST_COPY, toastText } from "../src/copy/toast";
import { TOAST_MS, ToastProvider, useToast } from "../src/toast/ToastProvider";

describe("the ghost button", () => {
  it("is a transparent, ink-bordered, sharp, mono data-tag button padded 12px 16px", () => {
    render(<GhostButton label="Check again" onClick={() => undefined} />);

    const button = screen.getByRole("button", { name: "Check again" });
    expect(button).toHaveAttribute("type", "button");
    expect(button).toHaveClass(
      "bg-transparent",
      "border",
      "border-rule",
      "rounded-none",
      "font-mono",
      "text-data-tag",
      "uppercase",
      "px-4",
      "py-3",
      "text-text-primary",
    );
  });

  it("inverts on hover, and a disabled one does not", () => {
    render(<GhostButton label="Import" onClick={() => undefined} disabled />);

    const button = screen.getByRole("button", { name: "Import" });
    expect(button).toHaveClass("hover:bg-text-primary", "hover:text-surface-base");
    expect(button).toHaveClass("disabled:hover:bg-transparent", "disabled:hover:text-text-annotation");
    expect(button).toBeDisabled();
  });

  it("acts on Enter and Space, from the keyboard", async () => {
    const onClick = vi.fn();
    const user = userEvent.setup();
    render(<GhostButton label="Dismiss" onClick={onClick} />);

    await user.tab();
    await user.keyboard("{Enter}");
    await user.keyboard(" ");

    expect(onClick).toHaveBeenCalledTimes(2);
  });
});

describe("the inline error banner", () => {
  it("is an alert: paper-aged, a 3px vermillion left border, ink serif prose, 12px 16px", () => {
    render(<InlineErrorBanner message="Offers not loaded: the store failed." />);

    const banner = screen.getByRole("alert");
    expect(banner).toHaveTextContent("Offers not loaded: the store failed.");
    expect(banner).toHaveClass(
      "bg-surface-card",
      "border-l-[length:var(--spacing-banner-rule)]",
      "border-l-state-error",
      "font-serif",
      "text-body-prose",
      "text-text-primary",
      "px-4",
      "py-3",
    );
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("carries an inline Retry ghost button when the site has a retry", async () => {
    const onRetry = vi.fn();
    render(<InlineErrorBanner message="Watcher not run." onRetry={onRetry} />);

    const retry = screen.getByRole("button", { name: "Retry" });
    expect(screen.getByRole("alert")).toContainElement(retry);
    expect(retry).toHaveClass("border-rule", "font-mono", "uppercase");
    await userEvent.click(retry);

    expect(onRetry).toHaveBeenCalledOnce();
  });

  it("names the site's own retry when given one", () => {
    render(<InlineErrorBanner message="x" onRetry={() => undefined} retryLabel="Check again" />);

    expect(screen.getByRole("button", { name: "Check again" })).toBeInTheDocument();
  });
});

function wrapper({ children }: { children: ReactNode }) {
  return <ToastProvider>{children}</ToastProvider>;
}

describe("the toast", () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it("reserves exactly the success copy", () => {
    expect(TOAST_COPY).toEqual([
      "Copied to clipboard",
      "Package exported",
      "Judge inspection saved",
      "Override recorded",
      "Restored",
    ]);
  });

  it("keeps one live region mounted, empty until a toast shows", () => {
    renderHook(() => useToast(), { wrapper });

    const region = screen.getByRole("status");
    expect(region).toHaveAttribute("data-part", "toast-region");
    expect(region).toBeEmptyDOMElement();
  });

  it("shows a line bottom-centre in ink inside the same region, gone after 2000 ms", () => {
    vi.useFakeTimers();
    const { result } = renderHook(() => useToast(), { wrapper });
    const region = screen.getByRole("status");

    act(() => result.current.show("Copied to clipboard"));

    expect(screen.getByRole("status")).toBe(region);
    expect(region).toHaveTextContent(/^Copied to clipboard$/);
    const toast = region.querySelector('[data-part="toast"]');
    expect(toast).toHaveClass(
      "fixed",
      "bottom-6",
      "left-1/2",
      "-translate-x-1/2",
      "bg-text-primary",
      "text-surface-base",
      "font-mono",
      "text-data-tag",
      "rounded-sm",
      "px-4",
      "py-2",
    );
    expect(region.querySelector("svg, img")).toBeNull();
    expect(TOAST_MS).toBe(2000);

    act(() => vi.advanceTimersByTime(TOAST_MS - 1));
    expect(region).toHaveTextContent("Copied to clipboard");
    act(() => vi.advanceTimersByTime(1));
    expect(screen.getByRole("status")).toBe(region);
    expect(region).toBeEmptyDOMElement();
  });

  it("replaces the current toast: never two at once, and the delay restarts", () => {
    vi.useFakeTimers();
    const { result } = renderHook(() => useToast(), { wrapper });
    const region = screen.getByRole("status");

    act(() => result.current.show("Copied to clipboard"));
    act(() => vi.advanceTimersByTime(1500));
    act(() => result.current.show("Restored"));

    expect(screen.getAllByRole("status")).toEqual([region]);
    expect(region.querySelectorAll('[data-part="toast"]')).toHaveLength(1);
    expect(region).toHaveTextContent(/^Restored$/);
    act(() => vi.advanceTimersByTime(1500));
    expect(region).toHaveTextContent("Restored");
    act(() => vi.advanceTimersByTime(500));
    expect(region).toBeEmptyDOMElement();
  });

  it("accepts no free text: a non-reserved string fails the type-check", () => {
    const { result } = renderHook(() => useToast(), { wrapper });
    const show = (text: string) =>
      // @ts-expect-error -- only the reserved copy is a ToastMessage.
      result.current.show(text);
    // @ts-expect-error -- an error is never a toast.
    const error = () => result.current.show("Offers not loaded");

    expect(typeof show).toBe("function");
    expect(typeof error).toBe("function");
  });

  it("shows Copy Package's typed variant, its host path in its own case", () => {
    const path = "/Users/Bruno/ProPulse/offers/x/v2/Bruno Guedes - CV.docx";
    const { result } = renderHook(() => useToast(), { wrapper });
    const region = screen.getByRole("status");

    act(() => result.current.show({ kind: "package-copied", hostPath: path }));

    expect(region).toHaveTextContent(`Copied to clipboard. CV exported to ${path}`);
    expect(region.querySelector('[data-part="toast-path"]')).toHaveClass("normal-case");
    expect(region.querySelectorAll('[data-part="toast"]')).toHaveLength(1);
    expect(packageCopied("/x")).toBe("Copied to clipboard. CV exported to /x");
    expect(toastText({ kind: "package-copied", hostPath: "/x" })).toBe(packageCopied("/x"));
    expect(toastText("Restored")).toBe("Restored");
  });

  it("accepts no other variant: an unknown kind or a free-text object fails the type-check", () => {
    const { result } = renderHook(() => useToast(), { wrapper });
    // @ts-expect-error -- only the package-copied kind exists.
    const other = () => result.current.show({ kind: "free-text", hostPath: "x" });
    // @ts-expect-error -- the typed variant carries a host path, not a message.
    const text = () => result.current.show({ kind: "package-copied", message: "Anything" });

    expect(typeof other).toBe("function");
    expect(typeof text).toBe("function");
  });

  it("needs its provider", () => {
    const { result } = renderHook(() => useToast());

    expect(() => result.current.show("Restored")).toThrow(/ToastProvider/);
  });
});
