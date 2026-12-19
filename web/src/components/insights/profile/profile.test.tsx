import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { insightsStatus } from "@/lib/insights/fixtures";
import { insightsProfile, link, linkList, profilePage } from "@/lib/insights/w5/fixtures";
import type { InsightsProfile } from "@/lib/insights/w5/types";
import { serve, show, stubObjectUrls, stubSelect, violations } from "../sharing/test-server";
import { ProfilePage } from "./profile-page";

const toasts = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }));
vi.mock("next/link", () => ({ default: ({ href, children, ...rest }: { href: string; children: ReactNode }) => <a href={href} {...rest}>{children}</a> }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions: ["library.stream", "insights.use"] }) }));
vi.mock("sonner", () => ({ toast: toasts }));

const seen = { ...profilePage().profile, left_out: ["Plays of private sessions."], problems: [] };
const on = (over: Partial<InsightsProfile> = {}) => insightsProfile({ visibility: "unlisted", ...over, config: { ...insightsProfile().config, statistics: { top_artists: { on: true, limit: 5 } } } });

beforeEach(() => {
  toasts.success.mockReset();
  stubObjectUrls();
  stubSelect();
});
afterEach(() => void vi.unstubAllGlobals());

describe("the public profile", () => {
  it("is private with everything off until somebody says otherwise, and is seen before it is on", async () => {
    const server = serve({ "GET /insights/profile": insightsProfile(), "POST /insights/profile/preview": seen, "PUT /insights/profile": ({ body }: { body: object }) => ({ ...insightsProfile(), ...body }) });
    show(<ProfilePage />);
    expect(await screen.findByRole("radio", { name: /Private/ })).toBeChecked();
    for (const one of screen.getAllByRole("switch").filter((s) => s.closest("li"))) expect(one).not.toBeChecked();
    expect(screen.getByText(/Nothing is on the page/)).toBeInTheDocument();
    expect(server.made("POST", "/insights/profile/preview")).toHaveLength(0);
    expect(await screen.findByTestId("profile-save")).toBeDisabled();
    await userEvent.click(within(screen.getByTestId("profile-statistic-top_artists")).getByRole("switch"));
    const preview = await screen.findByTestId("profile-preview");
    expect(preview).toHaveTextContent("Listening statistics, from Ana");
    expect(preview).toHaveTextContent("1,000 plays");
    expect(server.made("PUT", "/insights/profile")).toHaveLength(0); // others see nothing of it yet
    expect(screen.getByText("Not saved yet: others don’t see this.")).toBeInTheDocument();
    expect(await violations()).toEqual([]);
    await userEvent.click(screen.getByRole("radio", { name: /Only with a link/ }));
    await userEvent.click(screen.getByTestId("profile-save"));
    await waitFor(() => expect(toasts.success).toHaveBeenCalledWith("Saved. Others see it like this now."));
    expect(server.made("PUT", "/insights/profile")[0].body).toMatchObject({ visibility: "unlisted", config: { delay_days: 1, statistics: { top_artists: { on: true, limit: 5 } } } });
    expect(await screen.findByTestId("profile-where")).toBeInTheDocument();
  });

  it("gives a statistic a time and a delay of its own", async () => {
    const server = serve({ "GET /insights/profile": on(), "POST /insights/profile/preview": seen });
    show(<ProfilePage />);
    const row = await screen.findByTestId("profile-statistic-top_artists");
    expect(row).toHaveTextContent("Last 365 days, top 5, without the last day");
    await userEvent.click(within(row).getByRole("button", { name: "Change Top artists" }));
    await userEvent.click(within(row).getByRole("combobox", { name: "Leave out" }));
    await userEvent.click(await screen.findByRole("option", { name: "The last week" }));
    expect(row).toHaveTextContent("without the last 7 days");
    await waitFor(() => expect(server.made("POST", "/insights/profile/preview").at(-1)?.body).toMatchObject({ statistics: { top_artists: { on: true, delay_days: 7 } } }));
    await userEvent.click(screen.getByRole("button", { name: "Undo changes" }));
    expect(screen.getByTestId("profile-save")).toBeDisabled();
  });

  it("makes a link that opens it, and gives focus back", async () => {
    const server = serve({ "GET /insights/profile": on(), "POST /insights/profile/preview": seen, "GET /insights/links": linkList(), "POST /insights/links": { link: link({ kind: "profile" }), token: "t", url: "/shared#t" } });
    show(<ProfilePage />);
    await userEvent.click(await screen.findByTestId("profile-link"));
    const submit = await screen.findByTestId("profile-link-submit");
    await waitFor(() => expect(submit).toBeEnabled());
    await userEvent.click(submit);
    expect(await screen.findByTestId("share-link-address")).toHaveValue("http://localhost:3000/shared#t");
    expect(server.made("POST", "/insights/links")[0].body).toMatchObject({ kind: "profile", mode: "live" });
    await userEvent.click(screen.getByRole("button", { name: "Done" }));
    await waitFor(() => expect(screen.getByTestId("profile-link")).toHaveFocus());
  });

  it("says where others find a public one, and what is missing for that", async () => {
    const server = serve({ "GET /insights/profile": on({ visibility: "public" }), "POST /insights/profile/preview": seen });
    const first = show(<ProfilePage />);
    expect(await screen.findByTestId("profile-no-handle")).toBeInTheDocument();
    first.unmount();
    server.now({ "GET /insights/profile": on({ visibility: "public", handle: "ana" }) });
    show(<ProfilePage />);
    expect(await screen.findByText(/\/ana\/.*statistics|\/statistics/)).toHaveTextContent("ana");
  });

  it("can only be made private while this server allows nothing public", async () => {
    serve({ "GET /insights/profile": on({ available: false, reason: "This server doesn't allow public pages and links." }), "POST /insights/profile/preview": seen });
    show(<ProfilePage />);
    expect(await screen.findByTestId("sharing-problems")).toHaveTextContent("This server doesn't allow public pages and links.");
    await waitFor(() => expect(screen.getByRole("radio", { name: /Private/ })).toBeEnabled());
    expect(screen.getByRole("radio", { name: /^Public/ })).toBeDisabled();
    expect(await screen.findByTestId("profile-link")).toBeDisabled();
  });

  it("can't be changed without the permission", async () => {
    serve({ "GET /insights/status": insightsStatus({ can_create: false }), "GET /insights/profile": on(), "POST /insights/profile/preview": seen });
    show(<ProfilePage />);
    expect(await screen.findByTestId("profile-no-permission")).toBeInTheDocument();
    expect(screen.getByRole("radio", { name: /Private/ })).toBeDisabled();
    expect(screen.queryByTestId("profile-save")).toBeNull();
  });
});
