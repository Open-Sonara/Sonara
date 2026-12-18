import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { insightsPreferences } from "./fixtures";
import { insightsKeys } from "./keys";
import type { InsightsPreferences } from "./types";
import { forgetShown, LOOKED_AT_MS, SEND_AFTER_MS, useShown } from "./use-shown";

const { shown } = vi.hoisted(() => ({ shown: vi.fn() }));
vi.mock("./api", async (original) => ({ ...(await original<typeof import("./api")>()), insightsApi: { shown, preferences: vi.fn(() => new Promise(() => undefined)) } }));

type Entry = { ratio: number; height: number; screen?: number };
let observers: { elements: Element[]; tell: (entry: Entry) => void }[] = [];

class Observer {
  elements: Element[] = [];
  constructor(callback: IntersectionObserverCallback) {
    const tell = ({ ratio, height, screen = 800 }: Entry) =>
      callback([{ isIntersecting: ratio > 0, intersectionRatio: ratio, intersectionRect: { height }, rootBounds: { height: screen } } as unknown as IntersectionObserverEntry], this as unknown as IntersectionObserver);
    observers.push({ elements: this.elements, tell });
  }
  observe(element: Element) {
    this.elements.push(element);
  }
  disconnect() {
    this.elements.length = 0;
  }
}

function look(testId: string, entry: Entry) {
  const element = screen.getByTestId(testId);
  act(() => observers.filter((o) => o.elements.includes(element)).forEach((o) => o.tell(entry)));
}

function List({ name, made }: { name: string | null; made?: unknown }) {
  return <div ref={useShown("mix", name, made)} data-testid={name ?? "none"} />;
}

function draw(children: React.ReactNode, changes: Partial<InsightsPreferences> = {}) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  client.setQueryData(insightsKeys.preferences, insightsPreferences({ available: true, enabled: true, record_outcomes: true, ...changes }));
  const wrap = (nodes: React.ReactNode) => <QueryClientProvider client={client}>{nodes}</QueryClientProvider>;
  const view = render(wrap(children));
  return { ...view, again: (nodes: React.ReactNode) => view.rerender(wrap(nodes)) };
}

const SEEN = { ratio: 0.8, height: 200 };

describe("useShown", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.stubGlobal("IntersectionObserver", Observer);
    observers = [];
    forgetShown();
    shown.mockReset().mockResolvedValue({ recordings: 1 });
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it("sends what was looked at for a second, together", () => {
    draw(
      <>
        <List name="daily-1" />
        <List name="daily-2" />
        <List name="daily-3" />
      </>,
    );
    look("daily-1", SEEN);
    look("daily-2", SEEN);
    look("daily-3", { ratio: 0.2, height: 50 }); // its edge
    act(() => void vi.advanceTimersByTime(LOOKED_AT_MS));
    expect(shown).not.toHaveBeenCalled();
    act(() => void vi.advanceTimersByTime(SEND_AFTER_MS));
    expect(shown).toHaveBeenCalledTimes(1);
    expect(shown.mock.calls[0][0]).toEqual([
      { surface: "mix", set: "daily-1" },
      { surface: "mix", set: "daily-2" },
    ]);
  });

  it("doesn't count what was only scrolled past, and counts half a screen of a long list", () => {
    draw(
      <>
        <List name="past" />
        <List name="long" />
      </>,
    );
    look("past", SEEN);
    look("long", { ratio: 0.1, height: 420 });
    act(() => void vi.advanceTimersByTime(LOOKED_AT_MS / 2));
    look("past", { ratio: 0, height: 0 });
    act(() => void vi.advanceTimersByTime(LOOKED_AT_MS + SEND_AFTER_MS));
    expect(shown.mock.calls.map((c) => c[0])).toEqual([[{ surface: "mix", set: "long" }]]);
  });

  it("tells a list again only when it was made again", () => {
    const wait = () => act(() => void vi.advanceTimersByTime(LOOKED_AT_MS + SEND_AFTER_MS));
    const view = draw(<List name="daily-1" made="monday" />);
    look("daily-1", SEEN);
    wait();
    view.again(<p>another page</p>);
    view.again(<List name="daily-1" made="monday" />);
    look("daily-1", SEEN);
    wait();
    expect(shown).toHaveBeenCalledTimes(1);
    view.again(<List name="daily-1" made="refreshed" />);
    look("daily-1", SEEN);
    wait();
    expect(shown).toHaveBeenCalledTimes(2);
  });

  it("sends what is waiting when the page is left, and a failed request stays quiet", () => {
    shown.mockRejectedValue(new Error("offline"));
    draw(<List name="daily-1" />);
    look("daily-1", SEEN);
    act(() => void vi.advanceTimersByTime(LOOKED_AT_MS));
    vi.spyOn(document, "visibilityState", "get").mockReturnValue("hidden");
    act(() => void document.dispatchEvent(new Event("visibilitychange")));
    expect(shown).toHaveBeenCalledWith([{ surface: "mix", set: "daily-1" }], { keepalive: true });
  });

  it.each([{ record_outcomes: false }, { enabled: false }, { available: false }])("watches nothing with %o", (changes) => {
    draw(<List name="daily-1" />, changes);
    expect(observers).toEqual([]);
  });

  it("says nothing of a list without a name", () => {
    draw(<List name={null} />);
    expect(observers).toEqual([]);
  });
});
