import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";
import type { MeResponse, MeSubsonic, SubsonicCredential } from "@/lib/api/types";
import { ACCOUNT_SECTIONS, sectionVisible } from "./settings-nav";
import { CREDENTIAL_LIMIT, lastUsedText, serverAddress, SubsonicSettingsPage } from "./subsonic-settings";

const auth = vi.hoisted(() => ({ permissions: ["subsonic.use"] as string[], features: null as MeResponse["features"] | null }));
const api = vi.hoisted(() => ({ mine: vi.fn(), create: vi.fn(), revoke: vi.fn(), everyone: vi.fn(), revokeAny: vi.fn() }));
const toasts = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }));

vi.mock("next/link", () => ({ default: ({ href, children, ...rest }: { href: string; children: ReactNode }) => <a href={href} {...rest}>{children}</a> }));
vi.mock("@/lib/auth/auth-provider", () => ({
  useCurrentUser: () => ({ id: "me", permissions: auth.permissions }),
  useAuth: () => ({ features: auth.features }),
}));
vi.mock("sonner", () => ({ toast: toasts }));
vi.mock("@/lib/api/endpoints", () => ({ subsonicApi: api }));

const SECRET = "abcd-efgh-jkmn-pqrs-tuvw-xyz2";

function credential(over: Partial<SubsonicCredential> = {}): SubsonicCredential {
  return {
    id: "c1",
    kind: "password",
    name: "Phone",
    hint: "7QX2",
    created_at: "2026-12-01T10:00:00Z",
    last_used_at: null,
    last_client: null,
    revoked_at: null,
    ...over,
  };
}

function mine(over: Partial<MeSubsonic> = {}): MeSubsonic {
  return { enabled: true, token_auth: true, username: "alice", server_url: "https://music.example.org/", credentials: [], ...over };
}

function renderPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <SubsonicSettingsPage />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  auth.permissions = ["subsonic.use"];
  auth.features = null;
  api.mine.mockResolvedValue(mine());
});

describe("SubsonicSettingsPage", () => {
  it("shows the server address and username to type, each with a copy button that announces it worked", async () => {
    const user = userEvent.setup();
    renderPage();
    expect(await screen.findByTestId("subsonic-server-address")).toHaveTextContent("https://music.example.org");
    expect(screen.getByTestId("subsonic-username")).toHaveTextContent("alice");
    const address = screen.getByRole("group", { name: "Server address" });
    await user.click(within(address).getByRole("button", { name: "Copy server address" }));
    expect(await navigator.clipboard.readText()).toBe("https://music.example.org");
    expect(within(address).getByRole("status")).toHaveTextContent("Server address copied to the clipboard.");
    expect(within(address).getByRole("button", { name: "Copied" })).toBeInTheDocument();
    await user.click(within(screen.getByRole("group", { name: "Username" })).getByRole("button", { name: "Copy username" }));
    expect(await navigator.clipboard.readText()).toBe("alice");
    expect(screen.queryByTestId("subsonic-no-token")).toBeNull();
  });

  it("falls back to the website's own address and says when token sign-in is off", async () => {
    api.mine.mockResolvedValue(mine({ server_url: null, token_auth: false }));
    renderPage();
    expect(await screen.findByTestId("subsonic-server-address")).toHaveTextContent(window.location.origin);
    expect(screen.getByTestId("subsonic-no-token")).toHaveTextContent("doesn’t accept the older token sign-in");
  });

  it("creates an app password and shows its secret once, then only its last characters", async () => {
    const user = userEvent.setup();
    const created = credential({ id: "new", name: "Car", hint: "xyz2" });
    api.mine.mockResolvedValueOnce(mine()).mockResolvedValue(mine({ credentials: [created] }));
    api.create.mockResolvedValue({ credential: created, secret: SECRET });
    renderPage();
    expect(await screen.findByText("No app passwords or API keys yet.")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "New app password" }));
    const dialog = screen.getByTestId("subsonic-create-dialog");
    expect(within(dialog).getByRole("heading", { name: "New app password" })).toBeInTheDocument();
    expect(dialog).toHaveTextContent("Works in every Subsonic app");
    // A name is required.
    await user.click(within(dialog).getByRole("button", { name: "Create app password" }));
    expect(within(dialog).getByRole("alert")).toHaveTextContent("Give the app password a name.");
    expect(api.create).not.toHaveBeenCalled();

    await user.type(within(dialog).getByLabelText("Name"), "  Car ");
    await user.click(within(dialog).getByRole("button", { name: "Create app password" }));
    expect(api.create).toHaveBeenCalledWith({ name: "Car", kind: "password" });
    expect(await within(dialog).findByTestId("subsonic-secret")).toHaveTextContent(SECRET);
    expect(dialog).toHaveTextContent("you won’t see it again");
    expect(dialog).toHaveTextContent("connect to https://music.example.org as alice with this password");
    await user.click(within(dialog).getByRole("button", { name: "Copy app password" }));
    expect(await navigator.clipboard.readText()).toBe(SECRET);

    await user.click(within(dialog).getByRole("button", { name: "Done" }));
    await waitFor(() => expect(screen.queryByTestId("subsonic-create-dialog")).toBeNull());
    const row = await screen.findByTestId("subsonic-credential");
    expect(row).toHaveTextContent("Car");
    expect(row).toHaveTextContent("App password");
    expect(row).toHaveTextContent("••••xyz2");
    expect(row).toHaveTextContent("never used");
    expect(document.body.innerHTML).not.toContain(SECRET);
  });

  it("creates an API key, which needs no username", async () => {
    const user = userEvent.setup();
    const created = credential({ id: "k", kind: "api_key", name: "Feishin" });
    api.create.mockResolvedValue({ credential: created, secret: "sns_secretsecret" });
    renderPage();
    await user.click(await screen.findByRole("button", { name: "New API key" }));
    const dialog = screen.getByTestId("subsonic-create-dialog");
    expect(dialog).toHaveTextContent("newer apps that support OpenSubsonic API keys");
    await user.type(within(dialog).getByLabelText("Name"), "Feishin");
    await user.click(within(dialog).getByRole("button", { name: "Create API key" }));
    expect(api.create).toHaveBeenCalledWith({ name: "Feishin", kind: "api_key" });
    expect(await within(dialog).findByTestId("subsonic-secret")).toHaveTextContent("sns_secretsecret");
    expect(dialog).toHaveTextContent("No username is needed.");
  });

  it("shows the server's refusal when creating fails", async () => {
    const user = userEvent.setup();
    api.create.mockRejectedValue(new ApiError({ status: 409, code: "conflict", message: "You have 20 app passwords and API keys already." }));
    renderPage();
    await user.click(await screen.findByRole("button", { name: "New app password" }));
    const dialog = screen.getByTestId("subsonic-create-dialog");
    await user.type(within(dialog).getByLabelText("Name"), "One too many");
    await user.click(within(dialog).getByRole("button", { name: "Create app password" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("You have 20 app passwords and API keys already.");
    expect(within(dialog).queryByTestId("subsonic-secret")).toBeNull();
  });

  it("revokes after confirming, and deletes a revoked one", async () => {
    const user = userEvent.setup();
    const live = credential({ id: "live", name: "Phone", last_used_at: new Date(Date.now() - 5 * 60_000).toISOString(), last_client: "DSub" });
    const old = credential({ id: "old", kind: "api_key", name: "Old tablet", revoked_at: "2026-12-05T10:00:00Z" });
    api.mine.mockResolvedValue(mine({ credentials: [live, old] }));
    api.revoke.mockResolvedValue(undefined);
    renderPage();
    const rows = await screen.findAllByTestId("subsonic-credential");
    expect(rows[0]).toHaveTextContent("in DSub");
    expect(rows[1]).toHaveTextContent("Revoked");
    expect(within(rows[1]).queryByRole("button", { name: /^Revoke/ })).toBeNull();

    await user.click(within(rows[0]).getByRole("button", { name: "Revoke Phone" }));
    const confirm = await screen.findByRole("alertdialog");
    expect(confirm).toHaveTextContent("Revoke “Phone”?");
    expect(confirm).toHaveTextContent("wrong username or password");
    expect(api.revoke).not.toHaveBeenCalled();
    await user.click(within(confirm).getByRole("button", { name: "Revoke app password" }));
    expect(api.revoke).toHaveBeenCalledWith("live");
    await waitFor(() => expect(toasts.success).toHaveBeenCalledWith(expect.stringContaining("Revoked “Phone”")));

    await user.click(within(rows[1]).getByRole("button", { name: "Delete Old tablet" }));
    await waitFor(() => expect(api.revoke).toHaveBeenCalledWith("old"));
    expect(toasts.success).toHaveBeenCalledWith("Deleted “Old tablet”.");
  });

  it("stops offering new ones at the limit", async () => {
    const credentials = Array.from({ length: CREDENTIAL_LIMIT }, (_, i) => credential({ id: `c${i}`, name: `App ${i}` }));
    api.mine.mockResolvedValue(mine({ credentials }));
    renderPage();
    const button = await screen.findByRole("button", { name: "New app password" });
    expect(button).toBeDisabled();
    expect(button).toHaveAccessibleDescription(/You have 20 app passwords and API keys/);
    expect(screen.getByRole("button", { name: "New API key" })).toBeDisabled();
  });

  it("says Subsonic apps are turned off instead of the controls, and keeps revoking possible", async () => {
    api.mine.mockResolvedValue(mine({ enabled: false, credentials: [credential()] }));
    renderPage();
    const off = await screen.findByTestId("subsonic-off");
    expect(off).toHaveTextContent("Subsonic apps are turned off on this server");
    expect(off).toHaveTextContent("Ask your administrator");
    expect(screen.queryByTestId("subsonic-connect")).toBeNull();
    expect(screen.queryByRole("button", { name: "New app password" })).toBeNull();
    expect(screen.queryByRole("button", { name: "New API key" })).toBeNull();
    expect(screen.getByRole("button", { name: "Revoke Phone" })).toBeInTheDocument();
  });

  it("points administrators to the server setting when turned off", async () => {
    auth.permissions = ["subsonic.use", "system.manage"];
    api.mine.mockResolvedValue(mine({ enabled: false }));
    renderPage();
    const off = await screen.findByTestId("subsonic-off");
    expect(within(off).getByRole("link", { name: "Server settings → Subsonic apps" })).toHaveAttribute("href", "/settings/server?tab=subsonic");
    expect(screen.queryByTestId("subsonic-credentials")).toBeNull();
  });

  it("explains the missing permission without asking the server", async () => {
    auth.permissions = ["library.view", "library.stream"];
    renderPage();
    expect(screen.getByText("Your account can’t use Subsonic apps")).toBeInTheDocument();
    expect(api.mine).not.toHaveBeenCalled();
  });

  it("isn't available to demo guests", async () => {
    auth.features = { offline_downloads: false, webhooks: true, single_sign_on: false, demo: { guest: true, expires_at: null, guest_hours: 3, restricted: { account: "Passwords" } } };
    renderPage();
    expect(screen.getByText("Not available in the demo")).toBeInTheDocument();
    expect(api.mine).not.toHaveBeenCalled();
  });

  it("shows an error with a retry when the list can't load", async () => {
    api.mine.mockRejectedValue(new ApiError({ status: 500, code: "internal", message: "Database unavailable." }));
    renderPage();
    expect(await screen.findByText("Couldn’t load your Subsonic apps")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Try again" })).toBeInTheDocument();
  });
});

describe("helpers", () => {
  it("uses the public address, else the website's own, without a trailing slash", () => {
    expect(serverAddress("https://music.example.org/", "http://localhost:3000")).toBe("https://music.example.org");
    expect(serverAddress(null, "http://localhost:3000")).toBe("http://localhost:3000");
  });

  it("describes the last use with the app's name", () => {
    expect(lastUsedText({ last_used_at: null, last_client: null })).toBe("never used");
    expect(lastUsedText({ last_used_at: new Date().toISOString(), last_client: "Symfonium" })).toMatch(/^last used .+ in Symfonium$/);
  });

  it("lists Subsonic apps in the settings menu only with subsonic.use, and never for demo guests", () => {
    const section = ACCOUNT_SECTIONS.find((s) => s.href === "/settings/subsonic")!;
    expect(section.label).toBe("Subsonic apps");
    expect(sectionVisible(section, { permissions: ["subsonic.use"] }, false)).toBe(true);
    expect(sectionVisible(section, { permissions: ["library.stream"] }, false)).toBe(false);
    expect(sectionVisible(section, { permissions: ["subsonic.use"] }, true)).toBe(false);
    // Other sections stay listed for guests.
    const profile = ACCOUNT_SECTIONS.find((s) => s.href === "/settings/profile")!;
    expect(sectionVisible(profile, { permissions: [] }, true)).toBe(true);
  });
});
