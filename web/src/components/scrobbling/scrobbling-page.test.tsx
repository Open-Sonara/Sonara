import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";
import type { NotSentItem, ScrobbleAccount, Scrobbling } from "@/lib/scrobbling/scrobbling";
import { ScrobblingPage } from "./scrobbling-page";

const auth = vi.hoisted(() => ({ permissions: ["library.stream"] as string[], demo: false }));
const nav = vi.hoisted(() => ({ query: "", replace: vi.fn() }));
const toasts = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn(), info: vi.fn() }));
const api = vi.hoisted(() => ({
  get: vi.fn(),
  shareWhileHistoryOff: vi.fn(),
  connectListenBrainz: vi.fn(),
  authorizeLastfm: vi.fn(),
  change: vi.fn(),
  check: vi.fn(),
  notSent: vi.fn(),
  retry: vi.fn(),
  disconnect: vi.fn(),
  settings: vi.fn(),
  saveSettings: vi.fn(),
}));
const migration = vi.hoisted(() => ({ sources: vi.fn() }));

vi.mock("next/link", () => ({
  default: ({ href, children, ...rest }: { href: string; children: ReactNode }) => (
    <a href={href} {...rest}>
      {children}
    </a>
  ),
}));
vi.mock("next/navigation", () => ({
  useRouter: () => ({ replace: nav.replace }),
  useSearchParams: () => new URLSearchParams(nav.query),
}));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions: auth.permissions }) }));
vi.mock("@/lib/auth/use-demo", () => ({ useGuestDemo: () => (auth.demo ? { guest: true } : null) }));
vi.mock("sonner", () => ({ toast: toasts }));
vi.mock("@/lib/migration/api", async (original) => ({ ...(await original<typeof import("@/lib/migration/api")>()), migrationApi: migration }));
vi.mock("@/lib/scrobbling/scrobbling", async (original) => ({ ...(await original<typeof import("@/lib/scrobbling/scrobbling")>()), scrobblingApi: api }));

function account(over: Partial<ScrobbleAccount> = {}): ScrobbleAccount {
  return {
    id: "a1",
    service: "listenbrainz",
    server: null,
    name: "ListenBrainz",
    external_user: "ana",
    state: "ok",
    problem: null,
    problem_code: null,
    retry_at: null,
    connected_at: "2026-12-01T10:00:00Z",
    last_sent_at: null,
    sent: 0,
    waiting: 0,
    not_sent: 0,
    paused: false,
    now_playing: true,
    include_private: false,
    include_subsonic: false,
    include_explicit: true,
    sync_loved: false,
    ...over,
  };
}

function overview(over: Partial<Scrobbling> = {}): Scrobbling {
  return {
    enabled: true,
    services: [
      { id: "listenbrainz", name: "ListenBrainz", available: true, reason: null },
      { id: "lastfm", name: "Last.fm", available: true, reason: null },
      { id: "custom", name: "Your own server", available: true, reason: null },
    ],
    max_accounts: 10,
    history_enabled: true,
    share_while_history_off: false,
    accounts: [],
    ...over,
  };
}

const SERVER = { enabled: true, lastfm: true, listenbrainz: true, custom_servers: true, allow_private_networks: false };

function renderPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <ScrobblingPage />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  auth.permissions = ["library.stream"];
  auth.demo = false;
  nav.query = "";
  api.get.mockResolvedValue(overview());
  api.settings.mockResolvedValue(SERVER);
  migration.sources.mockResolvedValue({ items: [] });
});

describe("ScrobblingPage", () => {
  it("says that nothing is sent before anything is connected, and offers each service", async () => {
    renderPage();
    expect(await screen.findByText("No account connected. Nothing you play is sent anywhere.")).toBeVisible();
    for (const name of ["Connect ListenBrainz", "Connect Last.fm", "Connect your own server"]) expect(screen.getByRole("button", { name })).toBeEnabled();
    // the server's settings are for administrators, who alone may read them
    expect(screen.queryByTestId("scrobbling-server")).toBeNull();
    expect(api.settings).not.toHaveBeenCalled();
  });

  it("says how plays come from these services, to people who may use Migration", async () => {
    auth.permissions = ["library.stream", "migration.use"];
    migration.sources.mockResolvedValue({
      items: [
        { id: "s1", adapter: "listenbrainz", name: "ana at ListenBrainz", state: "active", last_error: null },
        { id: "s2", adapter: "lastfm", name: "Old account", state: "disconnected", last_error: null },
        { id: "s3", adapter: "navidrome", name: "Navidrome", state: "active", last_error: null },
      ],
    });
    renderPage();
    const list = await screen.findByRole("list", { name: "Services Sonara reads plays from" });
    expect(within(list).getAllByRole("link")).toHaveLength(1);
    expect(within(list).getByRole("link", { name: /ana at ListenBrainz/ })).toHaveAttribute("href", "/migration/sources/s1");
    expect(screen.getByRole("link", { name: "Connect a source" })).toHaveAttribute("href", "/migration/new");
    expect(within(screen.getByTestId("scrobble-incoming")).getByRole("link", { name: "Privacy" })).toHaveAttribute("href", "/settings/privacy#history-import");
  });

  it("doesn't offer what somebody without Migration can't open", async () => {
    renderPage();
    await screen.findByText("No account connected. Nothing you play is sent anywhere.");
    expect(screen.queryByTestId("scrobble-incoming")).toBeNull();
    expect(migration.sources).not.toHaveBeenCalled();
  });

  it("connects ListenBrainz with a token, and shows the service's answer at the field", async () => {
    const user = userEvent.setup();
    api.connectListenBrainz.mockRejectedValueOnce(
      new ApiError({ status: 422, code: "validation_error", message: "Some fields are wrong.", details: { fields: { token: ["ListenBrainz doesn't know this token"] } } }),
    );
    api.connectListenBrainz.mockResolvedValueOnce(account());
    renderPage();
    const open = await screen.findByRole("button", { name: "Connect ListenBrainz" });
    await user.click(open);
    const dialog = await screen.findByRole("dialog", { name: "Connect ListenBrainz" });
    const token = within(dialog).getByLabelText("User token");
    expect(token).toHaveAttribute("type", "password");
    await user.click(within(dialog).getByRole("button", { name: "Connect" }));
    expect(within(dialog).getByText("Paste the token.")).toBeVisible();
    expect(api.connectListenBrainz).not.toHaveBeenCalled();
    await user.type(token, " wrong-token ");
    await user.click(within(dialog).getByRole("button", { name: "Connect" }));
    expect(await within(dialog).findByText("ListenBrainz doesn't know this token.")).toBeVisible();
    expect(api.connectListenBrainz).toHaveBeenLastCalledWith({ token: "wrong-token" });
    expect(token).toHaveAttribute("aria-invalid", "true");
    await user.click(within(dialog).getByRole("button", { name: "Connect" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(toasts.success).toHaveBeenCalledWith("Connected ana on ListenBrainz");
    await waitFor(() => expect(open).toHaveFocus());
  });

  it("asks for the address of a server of your own", async () => {
    const user = userEvent.setup();
    api.connectListenBrainz.mockResolvedValue(account({ server: "https://plays.example.com", name: "plays.example.com" }));
    renderPage();
    await user.click(await screen.findByRole("button", { name: "Connect your own server" }));
    const dialog = await screen.findByRole("dialog", { name: "Connect your own server" });
    await user.type(within(dialog).getByLabelText("Address"), "plays.example.com");
    await user.type(within(dialog).getByLabelText("Token or API key"), "key-123");
    await user.click(within(dialog).getByRole("button", { name: "Connect" }));
    expect(within(dialog).getByText(/starting with https/)).toBeVisible();
    await user.clear(within(dialog).getByLabelText("Address"));
    await user.type(within(dialog).getByLabelText("Address"), "https://plays.example.com");
    await user.click(within(dialog).getByRole("button", { name: "Connect" }));
    await waitFor(() => expect(api.connectListenBrainz).toHaveBeenCalledWith({ token: "key-123", address: "https://plays.example.com" }));
  });

  it("says why Last.fm can't be connected, with the way to its keys only for administrators", async () => {
    const services = overview().services.map((s) => (s.id === "lastfm" ? { ...s, available: false, reason: "no_server_key" as const } : s));
    api.get.mockResolvedValue(overview({ services }));
    const first = renderPage();
    const row = await screen.findByTestId("scrobble-service-lastfm");
    expect(within(row).getByTestId("scrobble-unavailable")).toHaveTextContent("an administrator of this server has to add");
    expect(within(row).queryByRole("button")).toBeNull();
    expect(within(row).queryByRole("link")).toBeNull();
    first.unmount();
    auth.permissions = ["library.stream", "system.manage"];
    renderPage();
    expect(within(await screen.findByTestId("scrobble-service-lastfm")).getByRole("link", { name: "Add them" })).toHaveAttribute(
      "href",
      "/settings/integrations#service-keys-lastfm",
    );
  });

  it("shows what came back from Last.fm once and cleans the address", async () => {
    nav.query = "lastfm=error&message=Last.fm+didn%27t+confirm+the+sign-in.";
    renderPage();
    expect(await screen.findByRole("alert")).toHaveTextContent("Last.fm didn't confirm the sign-in.");
    expect(nav.replace).toHaveBeenCalledTimes(1);
    expect(nav.replace).toHaveBeenCalledWith("/settings/integrations/scrobbling", { scroll: false });
  });

  it("shows an account that has to be connected again, and connects the same server", async () => {
    const user = userEvent.setup();
    api.get.mockResolvedValue(
      overview({
        accounts: [
          account({ state: "disconnected", server: "https://plays.example.com", name: "plays.example.com", problem: "plays.example.com refuses the token.", waiting: 4 }),
        ],
      }),
    );
    renderPage();
    const card = await screen.findByTestId("scrobble-account");
    expect(within(card).getByTestId("scrobble-problem")).toHaveTextContent("plays.example.com refuses the token.");
    expect(within(card).getByTestId("scrobble-activity")).toHaveTextContent("Nothing sent yet · 4 waiting");
    await user.click(within(card).getByRole("button", { name: "Connect again: ana on plays.example.com" }));
    expect(within(await screen.findByRole("dialog")).getByLabelText("Address")).toHaveValue("https://plays.example.com");
  });

  it("saves each switch at once, and says why Subsonic plays are off by default", async () => {
    const user = userEvent.setup();
    api.get.mockResolvedValue(overview({ accounts: [account()] }));
    api.change.mockImplementation(async (_id: string, changes: Partial<ScrobbleAccount>) => account(changes));
    renderPage();
    await user.click(await screen.findByRole("button", { name: "What ListenBrainz gets" }));
    const subsonic = screen.getByRole("switch", { name: "Include plays from Subsonic apps" });
    expect(subsonic).not.toBeChecked();
    expect(subsonic).toHaveAccessibleDescription(/every play arrives twice/);
    expect(screen.getByRole("switch", { name: "Include private sessions" })).not.toBeChecked();
    await user.click(subsonic);
    expect(api.change).toHaveBeenCalledWith("a1", { include_subsonic: true });
    await waitFor(() => expect(subsonic).toBeChecked());
  });

  it("lists what wasn't sent with the reason, and sends one or all again", async () => {
    const user = userEvent.setup();
    const item = (over: Partial<NotSentItem>): NotSentItem => ({
      id: "i1",
      kind: "play",
      track_id: "t1",
      title: "Song",
      artist: "Band",
      started_at: "2026-12-10T10:00:00Z",
      reason: "ListenBrainz refused it.",
      reason_code: "refused",
      can_retry: true,
      ...over,
    });
    api.get.mockResolvedValue(overview({ accounts: [account({ not_sent: 3 })] }));
    api.notSent.mockResolvedValue([item({}), item({ id: "i2", title: "Other" }), item({ id: "i3", title: "Old", reason: "It waited too long.", can_retry: false })]);
    api.retry.mockResolvedValue({ retried: 2, left: 1 });
    renderPage();
    await user.click(await screen.findByRole("button", { name: "Not sent (3)" }));
    expect(await screen.findAllByTestId("scrobble-not-sent")).toHaveLength(3);
    expect(screen.getByText("It waited too long.")).toBeVisible();
    expect(screen.queryByRole("button", { name: "Send again: Old" })).toBeNull();
    await user.click(screen.getByRole("button", { name: "Send again: Other" }));
    expect(api.retry).toHaveBeenLastCalledWith("a1", ["i2"]);
    await user.click(await screen.findByRole("button", { name: "Send all again" }));
    await waitFor(() => expect(api.retry).toHaveBeenLastCalledWith("a1", undefined));
    expect(toasts.success).toHaveBeenLastCalledWith("Sending 2 again. 1 can’t be sent anymore.");
  });

  it("disconnects after asking, and the focus stays on the page's list", async () => {
    const user = userEvent.setup();
    api.get.mockResolvedValueOnce(overview({ accounts: [account({ waiting: 2 })] }));
    api.disconnect.mockResolvedValue(undefined);
    renderPage();
    await user.click(await screen.findByRole("button", { name: "Disconnect: ana on ListenBrainz" }));
    const confirm = await screen.findByRole("alertdialog");
    expect(confirm).toHaveTextContent("Sonara forgets the sign-in and the 2 waiting.");
    expect(api.disconnect).not.toHaveBeenCalled();
    await user.click(within(confirm).getByRole("button", { name: "Disconnect" }));
    expect(await screen.findByText("No account connected. Nothing you play is sent anywhere.")).toBeVisible();
    expect(api.disconnect).toHaveBeenCalledWith("a1");
    await waitFor(() => expect(screen.getByRole("group", { name: "Your scrobbling accounts" })).toHaveFocus());
  });

  it("lets a person send plays while their history is off", async () => {
    const user = userEvent.setup();
    api.get.mockResolvedValue(overview({ history_enabled: false }));
    api.shareWhileHistoryOff.mockResolvedValue(overview({ history_enabled: false, share_while_history_off: true }));
    renderPage();
    const share = await screen.findByRole("switch", { name: "Send plays to connected services while my history is off" });
    expect(share).not.toBeChecked();
    await user.click(share);
    expect(api.shareWhileHistoryOff.mock.calls[0][0]).toBe(true);
    await waitFor(() => expect(share).toBeChecked());
  });

  it("gives administrators the server's switches; one that does nothing is disabled", async () => {
    const user = userEvent.setup();
    auth.permissions = ["library.stream", "system.manage"];
    api.settings.mockResolvedValue({ ...SERVER, custom_servers: false });
    api.saveSettings.mockImplementation(async (value) => value);
    renderPage();
    const section = await screen.findByTestId("scrobbling-server");
    expect(within(section).getByRole("switch", { name: "Own servers on private networks" })).toBeDisabled();
    await user.click(within(section).getByRole("switch", { name: "Last.fm" }));
    expect(api.saveSettings.mock.calls[0][0]).toEqual({ ...SERVER, custom_servers: false, lastfm: false });
    await waitFor(() => expect(within(section).getByRole("switch", { name: "Last.fm" })).not.toBeChecked());
  });

  it("offers nothing to connect while scrobbling is off, and says so", async () => {
    api.get.mockResolvedValue(overview({ enabled: false }));
    renderPage();
    expect(await screen.findByTestId("scrobbling-off")).toHaveTextContent("An administrator turned scrobbling off");
    expect(screen.queryByTestId("scrobble-services")).toBeNull();
  });

  it("asks the server for nothing in the demo and without the permission to play", () => {
    auth.demo = true;
    const demo = renderPage();
    expect(screen.getByText("Not available in the demo")).toBeVisible();
    demo.unmount();
    auth.demo = false;
    auth.permissions = [];
    renderPage();
    expect(screen.getByText("Your account can’t play music")).toBeVisible();
    expect(api.get).not.toHaveBeenCalled();
  });
});
