import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { insightsStatus } from "@/lib/insights/fixtures";
import { cardOptions, cardPreview, embed, keptCard, link, linkList, notFound, share, sharePreview } from "@/lib/insights/w5/fixtures";
import { serve, show, stubObjectUrls, violations } from "../sharing/test-server";
import { MethodologyProvider } from "../methodology";
import { SharedPage, viewOf } from "./shared-page";

const nav = vi.hoisted(() => ({ search: "", replace: vi.fn() }));
const toasts = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }));
vi.mock("next/link", () => ({ default: ({ href, children, ...rest }: { href: string; children: ReactNode }) => <a href={href} {...rest}>{children}</a> }));
vi.mock("next/navigation", () => ({ useRouter: () => nav, useSearchParams: () => new URLSearchParams(nav.search), usePathname: () => "/insights/shared" }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions: ["library.stream", "insights.use", "playlists.create"] }) }));
vi.mock("sonner", () => ({ toast: toasts }));

const page = () =>
  show(
    <MethodologyProvider>
      <SharedPage />
    </MethodologyProvider>,
  );

const shares = (...items: ReturnType<typeof share>[]) => ({ items, next_cursor: null, roles: [{ code: "user", name: "Member" }] });

beforeEach(() => {
  nav.search = "";
  nav.replace.mockReset();
  toasts.success.mockReset();
  toasts.error.mockReset();
  stubObjectUrls();
});
afterEach(() => void vi.unstubAllGlobals());

describe("the parts of the page", () => {
  it("follow the address", () => {
    const at = (query: string) => viewOf(new URLSearchParams(query));
    expect([at(""), at("view=sharing"), at("view=profile"), at("view=nonsense"), at("card=1"), at("share=1"), at("dashboard=1"), at("run=1&view=profile")]).toEqual(["cards", "sharing", "profile", "cards", "cards", "with-me", "sharing", "sharing"]);
  });

  it("show no card to make to somebody who played nothing yet", async () => {
    serve({ "GET /insights/status": insightsStatus({ history: { first_day: null, last_day: null, counted_through: null, counting: false } }), "GET /insights/cards/options": cardOptions() });
    page();
    expect(await screen.findByText("Nothing played yet")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Cards" })).toHaveAttribute("aria-current", "page");
  });
});

describe("what you share", () => {
  beforeEach(() => void (nav.search = "view=sharing"));

  it("is in one list, with who has it, how often it was opened and until when", async () => {
    serve({
      "GET /insights/shares": shares(share(), share({ id: "s2", title: "أغانٍ", kind: "card", role: "user", people: [], state: "outdated" })),
      "GET /insights/links": linkList({ items: [link({ uses: 2, last_used_on: "2026-12-17", expires_at: "2099-01-17T10:00:00Z" }), link({ id: "l2", label: "Old", state: "expired", expires_at: "2026-12-01T10:00:00Z" })] }),
      "GET /insights/embeds": { items: [embed()], limit: 10 },
    });
    page();
    const [mine, role] = await screen.findAllByTestId("share-row");
    expect(mine).toHaveTextContent("My listening");
    expect(mine).toHaveTextContent("Dashboard · Ben · since Dec 10, 2026 · until you stop it");
    expect(role).toHaveTextContent("Everyone with the role Member");
    expect(role).toHaveTextContent("You hide something now that you didn’t hide then");
    const [open, over] = await screen.findAllByTestId("link-row");
    expect(open).toHaveTextContent("Card, as it was then · made Dec 10, 2026 · opened 2 times, last on Dec 17, 2026 · ends Jan 17, 2099");
    expect(within(open).getByRole("button", { name: "Stop sharing “For the forum”" })).toBeInTheDocument();
    expect(within(over).getByRole("button", { name: "Take off the list: “Old”" })).toBeInTheDocument();
    expect(within(over).queryByRole("button", { name: /Change/ })).toBeNull(); // its time is over, so a new link
    expect(await screen.findByTestId("embed-row")).toHaveTextContent("Favorite artist");
    expect(await violations()).toEqual([]);
  });

  it("stops after a question, and what has stopped is taken off the list", async () => {
    const server = serve({ "GET /insights/shares": shares(share()), "GET /insights/links": linkList(), "GET /insights/embeds": { items: [], limit: 10 } });
    const id = share().id;
    server.now({
      [`DELETE /insights/shares/${id}`]: () => {
        server.now({ "GET /insights/shares": shares(share({ state: "revoked" })) });
        return share({ state: "revoked" });
      },
    });
    page();
    await userEvent.click(await screen.findByRole("button", { name: "Stop sharing “My listening”" }));
    const dialog = await screen.findByRole("alertdialog");
    expect(dialog).toHaveAccessibleName("Stop sharing “My listening”?");
    expect(server.made("DELETE", `/insights/shares/${id}`)).toHaveLength(0);
    await userEvent.click(within(dialog).getByRole("button", { name: "Stop sharing" }));
    const off = await screen.findByRole("button", { name: "Take off the list: “My listening”" });
    expect(toasts.success).toHaveBeenCalledWith("Not shared any more");
    server.now({
      [`DELETE /insights/shares/${id}`]: () => {
        server.now({ "GET /insights/shares": shares() });
        return null;
      },
    });
    await userEvent.click(off); // without a question: nobody sees it any more
    expect(await screen.findByText("You share nothing with people here.")).toBeInTheDocument();
    expect(screen.queryByRole("alertdialog")).toBeNull();
    expect(screen.getByRole("heading", { name: "With people here" })).toHaveFocus(); // its row is gone
  });

  it("takes one whose time is over off in one step, though the server needs two", async () => {
    const server = serve({ "GET /insights/shares": shares(), "GET /insights/links": linkList({ items: [link({ state: "expired" })] }), "GET /insights/embeds": { items: [], limit: 10 } });
    let asked = 0;
    server.now({
      [`DELETE /insights/links/${link().id}`]: () => {
        if (++asked === 1) return link({ state: "revoked" });
        server.now({ "GET /insights/links": linkList() });
        return null;
      },
    });
    page();
    await userEvent.click(await screen.findByRole("button", { name: "Take off the list: “For the forum”" }));
    expect(await screen.findByText("You have no links.")).toBeInTheDocument();
    expect(asked).toBe(2);
  });

  it("gives focus back to what opened a dialog, also from a menu", async () => {
    serve({ "GET /insights/shares": shares(share()), "GET /insights/links": linkList(), "GET /insights/embeds": { items: [embed()], limit: 10 } });
    page();
    const stop = await screen.findByRole("button", { name: "Stop sharing “My listening”" });
    await userEvent.click(stop);
    await userEvent.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(stop).toHaveFocus());
    const more = await screen.findByRole("button", { name: "More for “Favorite artist”" });
    await userEvent.click(more);
    await userEvent.click(await screen.findByRole("menuitem", { name: "Lines to copy" }));
    expect(await screen.findByTestId("embed-code")).toHaveValue('<script async src="http://localhost:3000/api/v1/public/insights/embeds/ins_x.js"></script>');
    await userEvent.keyboard("{Escape}");
    await waitFor(() => expect(more).toHaveFocus());
  });

  it("changes a link's name without touching its end", async () => {
    const server = serve({ "GET /insights/shares": shares(), "GET /insights/links": linkList({ items: [link()] }), "GET /insights/embeds": { items: [], limit: 10 }, [`PATCH /insights/links/${link().id}`]: link({ label: "For Cem" }) });
    page();
    await userEvent.click(await screen.findByRole("button", { name: "Change “For the forum”" }));
    const name = await screen.findByLabelText(/Name for your list/);
    await userEvent.clear(name);
    await userEvent.type(name, "For Cem");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(toasts.success).toHaveBeenCalledWith("Link changed"));
    expect(server.made("PATCH", `/insights/links/${link().id}`)[0].body).toEqual({ label: "For Cem" });
  });

  it("says why links open nothing while they're turned off", async () => {
    serve({ "GET /insights/shares": shares(), "GET /insights/links": linkList({ available: false, reason: "This server doesn't allow public pages and links.", items: [link({ state: "off" })] }), "GET /insights/embeds": { items: [], limit: 10 } });
    page();
    expect(await screen.findByTestId("links-unavailable")).toHaveTextContent("This server doesn't allow public pages and links. Your links open nothing until then.");
  });

  it("opens the dialog for what another page linked here with", async () => {
    nav.search = "dashboard=d1";
    serve({ "GET /insights/shares": shares(), "GET /insights/links": linkList(), "GET /insights/embeds": { items: [], limit: 10 }, "GET /insights/dashboards/d1": { id: "d1", name: "My listening" }, "POST /insights/shares/preview": sharePreview() });
    page();
    expect(await screen.findByRole("dialog", { name: "Share “My listening”" })).toBeInTheDocument();
    await userEvent.keyboard("{Escape}");
    expect(nav.replace).toHaveBeenCalledWith("/insights/shared?view=sharing");
  });

  it("says when that isn't there any more, or somebody may not share", async () => {
    nav.search = "report=r1";
    const server = serve({ "GET /insights/shares": shares(), "GET /insights/links": linkList(), "GET /insights/embeds": { items: [], limit: 10 }, "GET /insights/reports/r1": notFound() });
    const first = page();
    expect(await screen.findByTestId("share-gone")).toBeInTheDocument();
    first.unmount();
    server.now({ "GET /insights/status": insightsStatus({ can_create: false }) });
    page();
    expect(await screen.findByTestId("share-no-permission")).toBeInTheDocument();
  });
});

describe("shared with me", () => {
  const owner = { id: "a", username: "ana", display_name: "Ana" };
  const one = { id: "w1", kind: "setup", title: "Morning music", owner, created_at: "2026-12-10T10:00:00Z", expires_at: null };
  const setup = { ...one, content: { setup: { kind: "dashboard", name: "Morning music", description: "", file: {} } } };

  it("says that nothing is, or lists it", async () => {
    nav.search = "view=with-me";
    const server = serve({ "GET /insights/shared-with-me": { items: [], next_cursor: null } });
    const first = page();
    expect(await screen.findByText("Nothing is shared with you")).toBeInTheDocument();
    first.unmount();
    server.now({ "GET /insights/shared-with-me": { items: [one], next_cursor: null } });
    page();
    expect(await screen.findByRole("link", { name: /Morning music/ })).toHaveAttribute("href", "/insights/shared?share=w1");
  });

  it("adds a setup to one's own after saying what won't work here", async () => {
    nav.search = "share=w1";
    const used = { kind: "dashboard", id: "d9", name: "Mine", widgets: 3, unmatched: [{ widget: "w", title: "Top tracks", field: "artist", kind: "artist", name: "Nina Simone", reason: "missing" }], problems: [] };
    const server = serve({ "GET /insights/shared-with-me/w1": setup, "POST /insights/shared-with-me/w1/use": used });
    page();
    expect(await screen.findByRole("heading", { name: "Morning music" })).toHaveFocus();
    await userEvent.click(await screen.findByTestId("use-setup-open"));
    expect(await screen.findByTestId("setup-differences")).toHaveTextContent("Top tracks: “Nina Simone” isn’t in this library");
    await userEvent.click(screen.getByTestId("use-setup-submit"));
    expect(await screen.findByRole("dialog", { name: "Added" })).toBeInTheDocument();
    expect(server.made("POST", "/insights/shared-with-me/w1/use").map((c) => c.body)).toEqual([{ preview: true }, { name: "Morning music" }]);
    expect(await violations()).toEqual([]);
  });

  it("says only that it isn't shared any more when it's gone", async () => {
    nav.search = "share=w2";
    serve({ "GET /insights/shared-with-me/w2": notFound() });
    page();
    expect(await screen.findByText("This isn’t shared with you any more")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Shared with me", current: false })).toBeInTheDocument();
  });
});

describe("a kept card", () => {
  it("opens from a notification, with its file to download", async () => {
    nav.search = `card=${keptCard().id}`;
    serve({ [`GET /insights/cards/${keptCard().id}`]: keptCard(), "GET /insights/cards/options": cardOptions(), "POST /insights/cards/preview": cardPreview() });
    page();
    expect(await screen.findByRole("heading", { name: "Top artists, November 2026" })).toBeInTheDocument();
    expect(await screen.findByRole("img", { name: /Top artists/ })).toHaveAttribute("src", `/api/v1/insights/cards/${keptCard().id}.png`);
  });
});
