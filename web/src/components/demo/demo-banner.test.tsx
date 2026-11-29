import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { MeResponse } from "@/lib/api/types";
import { DEMO_ENDED_PATH } from "@/lib/auth/demo";
import { DemoBanner } from "./demo-banner";
import { DemoAware, DemoNote } from "./demo-reason";

const auth = vi.hoisted(() => ({ features: null as MeResponse["features"] | null, signOut: vi.fn() }));
vi.mock("@/lib/auth/auth-provider", () => ({ useAuth: () => auth }));

const RESTRICTED = {
  uploads: "Uploading files (playlist covers)",
  account: "Passwords, email, two-step sign-in, linked accounts (Spotify, TIDAL, single sign-on) and API keys",
  public_sharing: "Sharing playlists with other people, public profiles and widgets",
};

function asGuest(expiresAt: string) {
  auth.features = { offline_downloads: false, webhooks: true, single_sign_on: false, demo: { guest: true, expires_at: expiresAt, guest_hours: 3, restricted: RESTRICTED } };
}

beforeEach(() => {
  auth.signOut = vi.fn().mockResolvedValue(undefined);
  auth.features = null;
});

afterEach(() => {
  vi.useRealTimers();
});

describe("DemoBanner", () => {
  it("shows nothing for ordinary accounts", () => {
    auth.features = { offline_downloads: true, webhooks: true, single_sign_on: false, demo: { guest: false, expires_at: null, guest_hours: 3, restricted: {} } };
    const { container } = render(<DemoBanner />);
    expect(container).toBeEmptyDOMElement();
  });

  it("says when the guest is removed and how long is left", () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date(2026, 10, 28, 12, 19));
    asGuest(new Date(2026, 10, 28, 15, 0).toISOString());
    render(<DemoBanner />);
    const text = screen.getByTestId("demo-banner-text");
    expect(text).toHaveTextContent("You’re exploring the Sonara demo.");
    expect(text).toHaveTextContent(/Your account and everything you create are removed at 3:00\s?PM \(in 2 h 41 min\)\./);
    expect(screen.getByRole("region", { name: "Sonara demo" })).toBeInTheDocument();
  });

  it("links to the demo playlist when there is one", () => {
    asGuest(new Date(Date.now() + 2 * 3600_000).toISOString());
    auth.features!.demo!.playlist = { id: "0190f5a4-0000-7000-8000-0000000000aa", name: "Open Sounds" };
    render(<DemoBanner />);
    const link = screen.getByRole("link", { name: "Start with Open Sounds" });
    expect(link).toHaveAttribute("href", "/playlists/0190f5a4-0000-7000-8000-0000000000aa");
  });

  it("tells administrators why the demo playlist isn't set up", () => {
    auth.features = { offline_downloads: true, webhooks: true, single_sign_on: false, demo: { guest: false, expires_at: null, guest_hours: 3, restricted: {},
      playlist_status: { state: "error", message: "The demo playlist couldn't be set up: Acquisition is disabled in the server settings." } } };
    render(<DemoBanner />);
    expect(screen.getByTestId("demo-playlist-problem")).toHaveTextContent("Acquisition is disabled in the server settings.");
  });

  it("lists what isn't available in a popover", async () => {
    asGuest(new Date(Date.now() + 2 * 3600_000).toISOString());
    const user = userEvent.setup();
    render(<DemoBanner />);
    await user.click(screen.getByRole("button", { name: "Not available in the demo" }));
    const list = await screen.findByTestId("demo-restricted-list");
    for (const description of Object.values(RESTRICTED)) expect(within(list).getByText(description)).toBeInTheDocument();
  });

  it("ends the demo after confirming: signs out to the demo-ended note", async () => {
    asGuest(new Date(Date.now() + 2 * 3600_000).toISOString());
    const user = userEvent.setup();
    render(<DemoBanner />);
    await user.click(screen.getByRole("button", { name: "End demo" }));
    expect(auth.signOut).not.toHaveBeenCalled();
    await user.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "End demo" }));
    expect(auth.signOut).toHaveBeenCalledWith(DEMO_ENDED_PATH);
  });

  it("returns to the sign-in page when the time is up", () => {
    vi.useFakeTimers();
    asGuest(new Date(Date.now() + 90_000).toISOString());
    render(<DemoBanner />);
    expect(auth.signOut).not.toHaveBeenCalled();
    vi.advanceTimersByTime(91_000);
    expect(auth.signOut).toHaveBeenCalledWith(DEMO_ENDED_PATH);
  });
});

describe("restricted labels", () => {
  it("disable a guest's restricted control and say why", () => {
    asGuest(new Date(Date.now() + 3600_000).toISOString());
    render(
      <>
        <DemoAware feature="account">
          {(demo) => (
            <button type="button" disabled={demo.disabled} aria-describedby={demo["aria-describedby"]}>
              Change password
            </button>
          )}
        </DemoAware>
        <DemoAware feature="outbound">
          {(demo) => (
            <button type="button" disabled={demo.disabled}>
              Add webhook
            </button>
          )}
        </DemoAware>
      </>,
    );
    const password = screen.getByRole("button", { name: "Change password" });
    expect(password).toBeDisabled();
    expect(password).toHaveAccessibleDescription("Not available in the demo");
    // outbound isn't in this guest's restricted map
    expect(screen.getByRole("button", { name: "Add webhook" })).toBeEnabled();
    expect(screen.getAllByTestId("demo-restricted")).toHaveLength(1);
  });

  it("leave everyone else's controls alone", () => {
    render(
      <>
        <DemoAware feature="account">{(demo) => <button type="button" disabled={demo.disabled}>Change password</button>}</DemoAware>
        <DemoNote feature="uploads" />
      </>,
    );
    expect(screen.getByRole("button", { name: "Change password" })).toBeEnabled();
    expect(screen.queryByTestId("demo-restricted")).not.toBeInTheDocument();
  });
});
