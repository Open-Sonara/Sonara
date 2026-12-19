import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";
import { linkPage, notFound, profilePage, reportPage } from "@/lib/insights/w5/fixtures";
import { forgetLink } from "@/lib/insights/w5/public-link";
import { serve, show, stubObjectUrls, violations } from "../sharing/test-server";
import { SharedLinkView } from "./shared-link-view";

vi.mock("next/link", () => ({ default: ({ href, children, ...rest }: { href: string; children: ReactNode }) => <a href={href} {...rest}>{children}</a> }));

const LINK = "/public/insights/link";
const picture = new Blob(["png"], { type: "image/png" });
const busy = () => new ApiError({ status: 503, code: "unavailable", message: "Busy", details: { reason: "busy" } });

beforeEach(() => {
  stubObjectUrls();
  window.history.replaceState(null, "", "/shared#a-token");
});
afterEach(() => {
  vi.unstubAllGlobals();
  forgetLink();
  window.history.replaceState(null, "", "/");
});

describe("the page a link opens", () => {
  it("shows a card with its picture and text, and asks nothing but that", async () => {
    const server = serve({ [`GET ${LINK}`]: linkPage(), [`GET ${LINK}/card.png`]: picture });
    show(<SharedLinkView />);
    expect(await screen.findByRole("heading", { level: 1, name: "Top artists" })).toBeInTheDocument();
    expect(await screen.findByRole("img", { name: /Nina Simone/ })).toHaveAttribute("src", expect.stringMatching(/^blob:/));
    expect(screen.getByText("Counted up to Dec 17, 2026.")).toBeInTheDocument();
    expect(server.calls.map((c) => `${c.method} ${c.path}${c.query}`)).toEqual([`GET ${LINK}`, `GET ${LINK}/card.png`]);
    for (const call of server.calls) expect(call.headers.get("X-Insights-Link")).toBe("a-token");
    expect(window.location.href).not.toContain("a-token");
    expect(document.body.innerHTML).not.toContain("a-token");
    expect(screen.queryAllByRole("link")).toEqual([]); // no way into the app
    expect(screen.queryByRole("navigation")).toBeNull();
    expect(await violations()).toEqual([]);
  });

  it("shows a report's charts and texts", async () => {
    serve({ [`GET ${LINK}`]: reportPage() });
    show(<SharedLinkView />);
    expect(await screen.findByRole("heading", { level: 1, name: "My year" })).toBeInTheDocument();
    expect(screen.getByText("From Ana · 1 January to 17 December 2026")).toBeInTheDocument();
    expect(screen.queryByText(/Counted up to/)).toBeNull(); // the days say it already
    expect(screen.getByRole("heading", { level: 2, name: "When" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { level: 3, name: "Days of the week" })).toBeInTheDocument();
    expect(screen.getByText("good")).toBeInTheDocument();
    expect(await violations()).toEqual([]);
  });

  it("shows a profile without saying why something is missing", async () => {
    serve({ [`GET ${LINK}`]: profilePage() });
    show(<SharedLinkView />);
    expect(await screen.findByRole("heading", { level: 1, name: "Listening statistics" })).toBeInTheDocument();
    expect(within(screen.getByTestId("profile-achievements")).getByText("August 2026")).toBeInTheDocument();
    expect(screen.getByTestId("profile-genres")).toHaveTextContent("There isn't enough to show here yet.");
    expect(await violations()).toEqual([]);
  });

  it("says one thing only about a link that has ended, whatever the reason", async () => {
    const server = serve({ [`GET ${LINK}`]: notFound() });
    show(<SharedLinkView />);
    const said = await screen.findByTestId("shared-link-ended");
    expect(said).toHaveTextContent("This link doesn’t work");
    expect(screen.queryByRole("button")).toBeNull(); // nothing to try again
    expect(server.calls).toHaveLength(1);
    expect(await violations()).toEqual([]);
  });

  it("asks for the link again when there is none, and asks the server nothing", async () => {
    window.history.replaceState(null, "", "/shared");
    const server = serve();
    show(<SharedLinkView />);
    expect(await screen.findByTestId("shared-link-none")).toHaveTextContent("Open the link again");
    expect(server.calls).toEqual([]);
  });

  it("waits while the server is still counting", async () => {
    let asked = 0;
    serve({ [`GET ${LINK}`]: () => (++asked < 3 ? busy() : reportPage()) });
    vi.useFakeTimers({ shouldAdvanceTime: true });
    show(<SharedLinkView />);
    await act(() => vi.advanceTimersByTimeAsync(10_000));
    vi.useRealTimers();
    expect(await screen.findByRole("heading", { level: 1, name: "My year" })).toBeInTheDocument();
    expect(asked).toBe(3);
  });

  it("can be tried again after too many tries, and reading starts at the title then", async () => {
    const server = serve({ [`GET ${LINK}`]: new ApiError({ status: 429, code: "rate_limited", message: "Slow down" }) });
    show(<SharedLinkView />);
    expect(await screen.findByTestId("shared-link-often")).toHaveTextContent("Too many tries");
    server.now({ [`GET ${LINK}`]: reportPage() });
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(screen.getByRole("heading", { level: 1, name: "My year" })).toHaveFocus());
  });

  it("still says everything on a card when the picture can't be drawn", async () => {
    serve({ [`GET ${LINK}`]: linkPage(), [`GET ${LINK}/card.png`]: new ApiError({ status: 500, code: "internal", message: "No" }) });
    show(<SharedLinkView />);
    expect(await screen.findByText(/The picture can’t be drawn now/)).toBeInTheDocument();
    expect(screen.getByTestId("card-text")).toHaveTextContent("Nina Simone");
  });

  it("is light on paper and as it was afterwards", async () => {
    serve({ [`GET ${LINK}`]: reportPage() });
    const root = document.documentElement;
    root.classList.add("dark");
    root.setAttribute("data-theme", "dark");
    show(<SharedLinkView />);
    await screen.findByRole("heading", { level: 1 });
    window.dispatchEvent(new Event("beforeprint"));
    expect([root.classList.contains("dark"), root.getAttribute("data-theme")]).toEqual([false, "light"]);
    window.dispatchEvent(new Event("afterprint"));
    expect([root.classList.contains("dark"), root.getAttribute("data-theme")]).toEqual([true, "dark"]);
    root.classList.remove("dark");
    root.removeAttribute("data-theme");
  });
});
