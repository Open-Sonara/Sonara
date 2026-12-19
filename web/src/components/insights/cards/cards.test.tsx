import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { insightsStatus } from "@/lib/insights/fixtures";
import { cardContent, cardOptions, cardPreview, designSummary, embed, INK, keptCard, linkList, notFound } from "@/lib/insights/w5/fixtures";
import type { CardAsk } from "@/lib/insights/w5/types";
import { serve, show, stubObjectUrls, stubSelect, violations } from "../sharing/test-server";
import { CardMaker } from "./card-maker";
import { MyDesigns } from "./designs";
import { readDomains } from "./embed-dialog";
import { KeptCards, KeptCardView } from "./kept-cards";

const toasts = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }));
vi.mock("next/link", () => ({ default: ({ href, children, ...rest }: { href: string; children: ReactNode }) => <a href={href} {...rest}>{children}</a> }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions: ["library.stream", "insights.use", "playlists.create"] }) }));
vi.mock("sonner", () => ({ toast: toasts }));

const picture = new Blob(["png"], { type: "image/png" });
const base = { "GET /insights/cards/options": cardOptions(), "POST /insights/cards/preview": cardPreview(), "POST /insights/cards/picture": picture, "GET /insights/links": linkList() };

beforeEach(() => {
  toasts.success.mockReset();
  toasts.error.mockReset();
  stubObjectUrls();
  stubSelect();
});
afterEach(() => void vi.unstubAllGlobals());

const choose = async (field: string, option: string) => {
  await userEvent.click(await screen.findByRole("combobox", { name: field }));
  await userEvent.click(await screen.findByRole("option", { name: option }));
};

describe("making a card", () => {
  it("shows it as it will be, with what it rests on and as text", async () => {
    const server = serve(base);
    show(<CardMaker />);
    expect(await screen.findByRole("img", { name: /Top artists.*Nina Simone/ })).toBeInTheDocument();
    expect(screen.getByText("Counted from 121 plays.")).toBeInTheDocument();
    expect(within(screen.getByTestId("card-text")).getByText("فيروز")).toBeInTheDocument();
    expect(server.made("POST", "/insights/cards/preview")[0].body).toMatchObject({ card: { kind: "top_artists", hide: true, include_imported: false }, design: INK });
    expect(screen.getByRole("switch", { name: /Leave out what you hide/ })).toBeChecked();
    expect(await violations()).toEqual([]);
  });

  it("asks again for what is chosen, and only keeps it when told to", async () => {
    const server = serve({ ...base, "POST /insights/cards": keptCard() });
    show(<CardMaker />);
    await screen.findByRole("img");
    await choose("What it shows", "Listening time");
    expect(screen.queryByRole("combobox", { name: "How many" })).toBeNull(); // not a ranking
    await waitFor(() => expect((server.made("POST", "/insights/cards/preview").at(-1)?.body as { card: CardAsk }).card.kind).toBe("listening_time"));
    await waitFor(() => expect(screen.getByTestId("card-keep")).toBeEnabled());
    expect(server.made("POST", "/insights/cards")).toHaveLength(0);
    await userEvent.click(screen.getByTestId("card-keep"));
    await waitFor(() => expect(toasts.success).toHaveBeenCalledWith("Kept. It stays as it is now."));
    expect(server.made("POST", "/insights/cards")[0].body).toMatchObject({ card: { kind: "listening_time" } });
  });

  it("says why there's no card, and what couldn't be drawn", async () => {
    const server = serve({ ...base, "POST /insights/cards/preview": cardPreview({ content: null, reason: "too_little", message: "There are only 12 plays in this time." }) });
    const first = show(<CardMaker />);
    expect(await screen.findByTestId("card-empty")).toHaveTextContent("There are only 12 plays in this time. Choose a longer time");
    expect(server.made("POST", "/insights/cards/picture")).toHaveLength(0);
    first.unmount();
    server.now({ "POST /insights/cards/preview": cardPreview({ notes: ["Some letters of a name can't be drawn."] }) });
    show(<CardMaker />);
    expect(await screen.findByTestId("card-notes")).toHaveTextContent("Some letters of a name can't be drawn.");
  });

  it("says which color is drawn as another one, and takes it when asked", async () => {
    const readable = { ...INK, colors: { ...INK.colors, text: "#f2f2f2" } };
    const dim = { ...INK, colors: { ...INK.colors, text: "#222222" } };
    serve({ ...base, "GET /insights/cards/options": cardOptions({ designs: [designSummary({ design: dim })] }), "POST /insights/cards/preview": cardPreview({ design: readable, changed: ["colors.text"] }) });
    show(<CardMaker />);
    await userEvent.click(await screen.findByTestId("design-change"));
    expect(await screen.findByText(/Too close to the background to be read/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Use #f2f2f2" }));
    expect(screen.getByRole("textbox", { name: "Text color" })).toHaveValue("#f2f2f2");
    expect(await screen.findByTestId("design-save")).toBeInTheDocument(); // it's a design of one's own now
  });

  it("waits for a subject, and doesn't offer to share what others didn't agree to", async () => {
    const server = serve({ ...base, "GET /blend/blends": { items: [{ id: "b1", name: "Ana + Ben" }] }, "GET /blends": { items: [{ id: "b1", name: "Ana + Ben" }], next_cursor: null } });
    show(<CardMaker start={{ kind: "blend", period: { preset: "last_month" } }} />);
    expect(await screen.findByText("Choose a Blend to see the card.")).toBeInTheDocument();
    expect(server.made("POST", "/insights/cards/preview")).toHaveLength(0);
    await choose("Blend", "Ana + Ben");
    expect(await screen.findByText(/A Blend’s card is only for you/)).toBeInTheDocument();
    expect(screen.queryByTestId("insights-share")).toBeNull();
    expect(screen.queryByTestId("card-embed")).toBeNull();
  });

  it("lets somebody without the permission download, and nothing more", async () => {
    serve({ ...base, "GET /insights/status": insightsStatus({ can_create: false }) });
    show(<CardMaker />);
    await screen.findByRole("img");
    expect(screen.getByTestId("card-download")).toBeInTheDocument();
    for (const id of ["card-keep", "insights-share", "card-embed", "design-save"]) expect(screen.queryByTestId(id)).toBeNull();
  });
});

describe("a card on a website", () => {
  it("is for the sites somebody names, without today and their name", async () => {
    const server = serve({ ...base, "POST /insights/embeds/preview": { card: { content: cardContent(), pictures: {}, design: INK, name: null, through: null, message: null }, problems: [], hidden: [] }, "POST /insights/links/picture": picture, "POST /insights/embeds": embed() });
    show(<CardMaker />);
    await userEvent.click(await screen.findByTestId("card-embed"));
    await userEvent.type(await screen.findByRole("textbox", { name: /Only on these sites/ }), "https://Music.example/blog");
    await waitFor(() => expect(screen.getByTestId("embed-save")).toBeEnabled());
    await userEvent.click(screen.getByTestId("embed-save"));
    expect(await screen.findByTestId("embed-code")).toHaveValue('<script async src="http://localhost:3000/api/v1/public/insights/embeds/ins_x.js"></script>');
    expect(server.made("POST", "/insights/embeds")[0].body).toMatchObject({ allowed_domains: ["music.example"], expires_at: null, options: { delay_days: 1, show_name: false, card: { hide: true } } });
    await userEvent.click(screen.getByRole("button", { name: "Done" }));
    await waitFor(() => expect(screen.getByTestId("card-embed")).toHaveFocus());
  });

  it("reads the sites however they're written", () => {
    expect(readDomains("music.example, https://Blog.example/a\n\nmusic.example")).toEqual(["music.example", "blog.example"]);
  });
});

describe("designs of one's own", () => {
  const mine = designSummary({ ref: "d1", name: "Night", own: true, is_default: false });

  it("can be added from a file, with the reason when one can't be read", async () => {
    const server = serve({ ...base, "POST /insights/cards/designs": mine });
    show(<MyDesigns />);
    const field = await screen.findByTestId("design-file");
    await userEvent.upload(field, new File(["not json"], "x.json", { type: "application/json" }));
    await waitFor(() => expect(toasts.error).toHaveBeenCalledWith("This isn’t a card design: the file can’t be read."));
    expect(server.made("POST", "/insights/cards/designs")).toHaveLength(0);
    await userEvent.upload(field, new File(['{"format":"sonara-card"}'], "night.json", { type: "application/json" }));
    await waitFor(() => expect(toasts.success).toHaveBeenCalledWith("Added “Night”"));
    expect(server.made("POST", "/insights/cards/designs")[0].body).toEqual({ file: { format: "sonara-card" } });
  });

  it("can be deleted, and focus goes to what is left", async () => {
    const server = serve({ ...base, "GET /insights/cards/options": cardOptions({ designs: [designSummary(), mine] }) });
    server.now({ "DELETE /insights/cards/designs/d1": () => void server.now({ "GET /insights/cards/options": cardOptions() }) });
    show(<MyDesigns />);
    await userEvent.click(await screen.findByRole("button", { name: "More for “Night”" }));
    await userEvent.click(await screen.findByRole("menuitem", { name: "Delete" }));
    await userEvent.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "Delete" }));
    expect(await screen.findByText(/None yet/)).toBeInTheDocument();
    await waitFor(() => expect(screen.getByRole("heading", { name: "Your designs" })).toHaveFocus());
  });
});

describe("cards that are kept", () => {
  it("are listed with where they came from", async () => {
    serve({ "GET /insights/cards": { items: [keptCard(), keptCard({ id: "k2", title: "March", origin: "flow" })], next_cursor: null } });
    show(<KeptCards />);
    const cards = await screen.findAllByTestId("kept-card");
    expect(cards[0]).toHaveAttribute("href", `/insights/shared?card=${keptCard().id}`);
    expect(cards[1]).toHaveTextContent("Made by a workflow on Dec 1, 2026");
  });

  it("can be deleted, and say so when they're gone", async () => {
    const id = keptCard().id;
    const server = serve({ ...base, [`GET /insights/cards/${id}`]: keptCard() });
    server.now({ [`DELETE /insights/cards/${id}`]: undefined });
    const onGone = vi.fn();
    const first = show(<KeptCardView id={id} onGone={onGone} />);
    await userEvent.click(await screen.findByTestId("kept-card-delete"));
    server.now({ [`DELETE /insights/cards/${id}`]: () => undefined });
    await userEvent.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(onGone).toHaveBeenCalled());
    first.unmount();
    server.now({ [`GET /insights/cards/${id}`]: notFound() });
    show(<KeptCardView id={id} onGone={onGone} />);
    expect(await screen.findByText("This card isn’t there any more")).toBeInTheDocument();
  });
});
