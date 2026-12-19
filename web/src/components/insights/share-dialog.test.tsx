import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { insightsStatus } from "@/lib/insights/fixtures";
import { changed, INK, link, linkList, linkPreview, reportPage, share, sharePreview } from "@/lib/insights/w5/fixtures";
import { serve, show, stubObjectUrls, stubSelect, violations } from "./sharing/test-server";
import { ShareButton, ShareDialog, type ShareTarget } from "./share-dialog";

const toasts = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }));
vi.mock("next/link", () => ({ default: ({ href, children, ...rest }: { href: string; children: ReactNode }) => <a href={href} {...rest}>{children}</a> }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions: ["library.stream", "insights.use", "playlists.create"] }) }));
vi.mock("sonner", () => ({ toast: toasts }));

const DASHBOARD: ShareTarget = { kind: "dashboard", name: "My listening", dashboardId: "d1" };
const CARD: ShareTarget = { kind: "card", name: "Top artists", card: { kind: "top_artists", period: { preset: "last_month" }, hide: false }, design: INK };
const TOKEN = "Pg2Ts3Wo498N1DfdNHa_47RCttozJgyxjD0zDutrJAc";
const made = { link: link({ expires_at: "2027-01-17T10:00:00Z" }), token: TOKEN, url: `/shared#${TOKEN}` };
const shares = { items: [], next_cursor: null, roles: [{ code: "user", name: "Member" }] };
const people = { items: [{ id: "me", username: "me", display_name: "Me" }, { id: "b", username: "ben", display_name: "Ben" }] };
const picture = new Blob(["png"], { type: "image/png" });

const base = { "GET /insights/shares": shares, "GET /people": people, "GET /insights/links": linkList(), "POST /insights/shares/preview": sharePreview(), "POST /insights/links/preview": linkPreview({ page: reportPage() }), "POST /insights/links/picture": picture, "POST /insights/cards/picture": picture };

function dialog(target: ShareTarget) {
  const onOpenChange = vi.fn();
  return { onOpenChange, ...show(<ShareDialog target={target} open onOpenChange={onOpenChange} />) };
}

beforeEach(() => {
  toasts.success.mockReset();
  stubObjectUrls();
  stubSelect();
});
afterEach(() => void vi.unstubAllGlobals());

async function addBen() {
  await userEvent.type(await screen.findByTestId("share-search"), "be");
  const found = await screen.findAllByTestId("share-person");
  expect(found).toHaveLength(1); // not oneself
  await userEvent.click(found[0]);
}

describe("sharing with people", () => {
  it("shows what they get first, asks with whom, and sends what was looked at", async () => {
    const server = serve({ ...base, "POST /insights/shares": share() });
    const { onOpenChange } = dialog(DASHBOARD);
    await userEvent.click(await screen.findByRole("radio", { name: /Only its setup/ }));
    expect(await screen.findByText(/None of your numbers are in it/)).toBeInTheDocument();
    const submit = screen.getByTestId("share-submit");
    await waitFor(() => expect(submit).toBeEnabled());
    expect(await violations()).toEqual([]);
    await userEvent.click(submit);
    expect(screen.getByRole("alert")).toHaveTextContent("Choose with whom.");
    expect(server.made("POST", "/insights/shares")).toHaveLength(0);
    await addBen();
    await userEvent.click(submit);
    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false));
    expect(server.made("POST", "/insights/shares")[0].body).toEqual({ kind: "setup", dashboard_id: "d1", user_ids: ["b"], expires_at: null, digest: "first" });
  });

  it("shares nothing when the numbers changed, and shows the new ones", async () => {
    let shown = "first";
    const server = serve({ ...base, "POST /insights/shares/preview": () => sharePreview({ digest: shown }), "POST /insights/shares": changed() });
    const { onOpenChange } = dialog(DASHBOARD);
    await addBen();
    const submit = screen.getByTestId("share-submit");
    await waitFor(() => expect(submit).toBeEnabled());
    shown = "second";
    await userEvent.click(submit);
    expect(await screen.findByTestId("share-changed")).toHaveTextContent("nothing was shared");
    expect(onOpenChange).not.toHaveBeenCalled();
    await waitFor(() => expect(submit).toBeEnabled());
    server.now({ "POST /insights/shares": share() });
    await userEvent.click(submit);
    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false));
    expect(server.made("POST", "/insights/shares").map((c) => (c.body as { digest: string }).digest)).toEqual(["first", "second"]);
  });

  it("says what isn't part of it, and can't share what the server refuses", async () => {
    serve({ ...base, "POST /insights/shares/preview": sharePreview({ problems: ["None of this can be shared."], left_out: [{ widget: "w", title: "Server load", code: "private", message: "About the server." }], hidden: [], permissions: ["system.manage"] }) });
    dialog(DASHBOARD);
    expect(await screen.findByTestId("sharing-problems")).toHaveTextContent("None of this can be shared.");
    expect(screen.getByTestId("sharing-left-out")).toHaveTextContent("Server load: About the server.");
    expect(screen.getByText(/only be shared with people who may see those/)).toBeInTheDocument();
    expect(screen.getByTestId("share-submit")).toBeDisabled();
  });

  it("offers a report that was never made only as its setup", async () => {
    const server = serve(base);
    dialog({ kind: "report", name: "Monthly", runId: null, reportId: "r1" });
    expect(await screen.findByRole("radio", { name: /This report/ })).toBeDisabled();
    expect(screen.getByRole("radio", { name: /Only its setup/ })).toBeChecked();
    await waitFor(() => expect(server.made("POST", "/insights/shares/preview")[0].body).toEqual({ kind: "setup", report_id: "r1" }));
    await userEvent.click(screen.getByTestId("share-link-tab"));
    expect(await screen.findByTestId("share-link-unavailable")).toHaveTextContent("Run it first");
    expect(server.made("POST", "/insights/links/preview")).toHaveLength(0);
  });
});

describe("sharing with a link", () => {
  it("shows the address once, and keeps it nowhere else", async () => {
    const server = serve({ ...base, "POST /insights/links": made });
    const { client, onOpenChange } = dialog(DASHBOARD);
    await userEvent.click(await screen.findByTestId("share-link-tab"));
    const submit = await screen.findByTestId("share-link-submit");
    expect(await screen.findByText("From Ana · 1 January to 17 December 2026")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "When" })).toBeInTheDocument();
    await waitFor(() => expect(submit).toBeEnabled());
    await userEvent.click(submit);
    expect(await screen.findByTestId("share-link-address")).toHaveValue(`http://localhost:3000/shared#${TOKEN}`);
    const sent = server.made("POST", "/insights/links")[0].body as Record<string, unknown>;
    // As private as it can be unless somebody says otherwise: today isn't in it, nor a name, nor imported plays; it ends.
    expect(sent).toMatchObject({ kind: "report", mode: "snapshot", dashboard_id: "d1", delay_days: 1, show_name: false, include_imported: false, label: "", digest: "first" });
    expect(Date.parse(String(sent.expires_at)) - Date.now()).toBeGreaterThan(29 * 86_400_000);
    expect(JSON.stringify(client.getQueryCache().getAll().map((q) => [q.queryKey, q.state.data]))).not.toContain(TOKEN);
    expect(localStorage.length + sessionStorage.length).toBe(0);
    await userEvent.click(screen.getByRole("button", { name: "Done" }));
    expect(onOpenChange).toHaveBeenCalledWith(false);
  });

  it("forgets the address with the dialog", async () => {
    serve({ ...base, "POST /insights/links": made });
    const { client, unmount } = dialog(DASHBOARD);
    await userEvent.click(await screen.findByTestId("share-link-tab"));
    await waitFor(() => expect(screen.getByTestId("share-link-submit")).toBeEnabled());
    await userEvent.click(screen.getByTestId("share-link-submit"));
    await screen.findByTestId("share-link-address");
    unmount();
    await act(() => new Promise((done) => setTimeout(done, 10)));
    expect(JSON.stringify(client.getMutationCache().getAll().map((m) => m.state.data))).not.toContain(TOKEN);
  });

  it("is counted without what somebody hides, also when their own card counts it", async () => {
    const server = serve({ ...base, "POST /insights/links/preview": linkPreview() });
    dialog(CARD);
    expect(screen.getByRole("note")).toHaveTextContent("what you share is counted without them");
    await userEvent.click(screen.getByTestId("share-link-tab"));
    expect(await screen.findByRole("img", { name: /Top artists/ })).toHaveAttribute("src", expect.stringMatching(/^blob:/));
    await userEvent.click(screen.getByRole("radio", { name: /kept up to date/ }));
    await waitFor(() => expect(server.made("POST", "/insights/links/preview").at(-1)?.body).toMatchObject({ mode: "live", card: { hide: true } }));
    for (const call of server.calls.filter((c) => c.method === "POST")) expect(call.body).toMatchObject({ card: { hide: true } });
  });

  it("says why there can't be one", async () => {
    const server = serve({ ...base, "GET /insights/links": linkList({ available: false, reason: "Your listening history is turned off." }) });
    dialog(DASHBOARD);
    await userEvent.click(await screen.findByTestId("share-link-tab"));
    expect(await screen.findByTestId("share-link-unavailable")).toHaveTextContent("Your listening history is turned off.");
    expect(server.made("POST", "/insights/links/preview")).toHaveLength(0);
  });

  it("ends when the server says links must, where that is sooner", async () => {
    const server = serve({ ...base, "GET /insights/links": linkList({ max_days: 14 }), "POST /insights/links": made });
    dialog(DASHBOARD);
    await userEvent.click(await screen.findByTestId("share-link-tab"));
    const until = await screen.findByRole("combobox", { name: "Until" });
    expect(until).toHaveTextContent("14 days, the most here");
    await waitFor(() => expect(screen.getByTestId("share-link-submit")).toBeEnabled());
    await userEvent.click(screen.getByTestId("share-link-submit"));
    await screen.findByTestId("share-link-address");
    expect(Date.parse(String((server.made("POST", "/insights/links")[0].body as { expires_at: string }).expires_at)) - Date.now()).toBeLessThan(14.01 * 86_400_000);
  });
});

describe("the button", () => {
  it("is only there for people who may share", async () => {
    const server = serve({ ...base, "GET /insights/status": insightsStatus({ can_create: false }) });
    const first = show(<ShareButton target={DASHBOARD} />);
    await waitFor(() => expect(server.made("GET", "/insights/status")).toHaveLength(1));
    expect(screen.queryByTestId("insights-share")).toBeNull();
    first.unmount();
    server.now({ "GET /insights/status": insightsStatus() });
    show(<ShareButton target={DASHBOARD} />);
    await userEvent.click(await screen.findByTestId("insights-share"));
    const opened = await screen.findByTestId("insights-share-dialog");
    expect(within(opened).getByRole("link", { name: "What you share" })).toHaveAttribute("href", "/insights/shared?view=sharing");
    await userEvent.keyboard("{Escape}");
    await waitFor(() => expect(screen.getByTestId("insights-share")).toHaveFocus());
  });
});
