import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { connectForm, credentialKinds, moduleFields, signInPage, signIns, wizardReturn } from "@/lib/migration/connect";
import type { ConnectionResult } from "@/lib/migration/types";
import { fake, IDS, plan, provider, source } from "../test-fixtures";
import { AccountConnect, FolderConnect, ModuleConnect, OAuthConnect, ServerConnect, StorageConnect, UploadConnect } from "./connect";

let permissions: string[] = ["migration.use", "migration.manage"];
let search = new URLSearchParams();
const router = vi.hoisted(() => ({ push: vi.fn(), replace: vi.fn() }));
const toasts = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn(), message: vi.fn() }));

vi.mock("next/navigation", () => ({ useRouter: () => router, useSearchParams: () => search, usePathname: () => "/migration/new", useParams: () => ({}) }));
vi.mock("sonner", () => ({ toast: toasts }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: IDS.me, permissions }), useAuth: () => ({ user: { id: IDS.me, permissions } }) }));
vi.mock("@/lib/api/client", async (original) => {
  const actual = await original<typeof import("@/lib/api/client")>();
  const { fakeClient } = await import("../test-fixtures");
  return { ...actual, ...fakeClient() };
});

function wrap(children: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(<QueryClientProvider client={client}>{children}</QueryClientProvider>);
}

const PLAN_PATH = `/migration/plans/${IDS.plan}`;
const OK: ConnectionResult = { ok: true, detail: null, version: null, installation_id: null, account_ref: null };
const failing = (detail: string): ConnectionResult => ({ ok: false, detail, version: null, installation_id: null, account_ref: null });
const back = vi.fn();

/** The source types as the server's catalog declares them (`GET /migration/providers`). */
const TYPES = {
  files: provider({ id: "files", name: "Playlist files", scopes: ["personal", "server"], auth_methods: ["upload"], export_formats: ["m3u", "m3u8", "pls", "xspf", "csv", "json", "txt", "nsp"] }),
  bundle: provider({ id: "sonara_bundle", name: "Sonara migration bundle", scopes: ["personal", "server"], auth_methods: ["upload"], export_formats: ["sonara-migration.zip"] }),
  lastfm: provider({ id: "lastfm", name: "Last.fm", scopes: ["personal"], auth_methods: ["username"] }),
  listenbrainz: provider({ id: "listenbrainz", name: "ListenBrainz", scopes: ["personal"], auth_methods: ["username", "token", "upload"], export_formats: ["zip", "jsonl", "jspf"] }),
  subsonic: provider({ id: "subsonic", name: "Subsonic and Navidrome", scopes: ["server"], auth_methods: ["api_key", "password"] }),
  jellyfin: provider({ id: "jellyfin", name: "Jellyfin", scopes: ["server"], auth_methods: ["api_key"] }),
  plex: provider({ id: "plex", name: "Plex", scopes: ["server"], auth_methods: ["plex_pin", "token"] }),
  spotify: provider({ id: "spotify_api", name: "Spotify", scopes: ["personal"], auth_methods: ["oauth"] }),
  tidal: provider({ id: "tidal_api", name: "TIDAL", scopes: ["personal"], auth_methods: ["oauth"] }),
  folder: provider({ id: "filesystem", name: "Folder, NAS or mounted share", scopes: ["server"], auth_methods: ["path"] }),
  s3: provider({ id: "s3", name: "S3 bucket", scopes: ["server"], auth_methods: ["storage_location"] }),
  module: provider({ id: "module:org.example.lib:library", name: "Example library", scopes: ["server"], auth_methods: ["module"], module_id: "org.example.lib", config_schema: { url: { type: "string", title: "Address", required: true }, api_key: { type: "string", title: "API key", secret: true, required: true } } }),
};

/** A source saved by the fake server, a draft made from it. */
function serveSaving(over: Parameters<typeof source>[0] = {}, tests: ConnectionResult[] = [OK]) {
  let n = 0;
  fake.on("POST", "/migration/sources", source(over));
  fake.on("PATCH", `/migration/sources/${IDS.source}`, source(over));
  fake.on("POST", `/migration/sources/${IDS.source}/test`, () => tests[Math.min(n++, tests.length - 1)]);
  fake.on("POST", "/migration/plans", plan());
  fake.on("POST", `${PLAN_PATH}/wizard`, plan());
}

const savedTo = () => waitFor(() => expect(router.replace).toHaveBeenCalledWith(`/migration/new?plan=${IDS.plan}`));

beforeEach(() => {
  permissions = ["migration.use", "migration.manage"];
  search = new URLSearchParams();
  fake.reset();
  vi.clearAllMocks();
});

describe("how each source type connects", () => {
  it("follows the server's auth methods", () => {
    expect(Object.fromEntries(Object.entries(TYPES).map(([k, p]) => [k, connectForm(p)]))).toEqual({
      files: "upload", bundle: "upload", lastfm: "account", listenbrainz: "account", subsonic: "server", jellyfin: "server", plex: "server",
      spotify: "oauth", tidal: "oauth", folder: "folder", s3: "storage", module: "module",
    }); // prettier-ignore
    expect(connectForm(provider({ auth_methods: [] }))).toBeNull();
    expect(credentialKinds(TYPES.subsonic)).toEqual(["api_key", "password"]);
    expect(credentialKinds(TYPES.plex)).toEqual(["token"]);
    expect(credentialKinds(TYPES.files)).toEqual([]);
    expect(credentialKinds(TYPES.module)).toEqual(["api_key", "token", "password"]);
    expect(signIns(TYPES.plex)).toEqual(["plex_pin", "token"]);
    expect(moduleFields(TYPES.module)).toEqual([
      { key: "url", label: "Address", description: null, secret: false, required: true },
      { key: "api_key", label: "API key", description: null, secret: true, required: true },
    ]);
    expect(wizardReturn("spotify_api")).toBe("/migration/new?source=spotify_api");
    expect(wizardReturn("tidal_api", IDS.plan)).toBe(`/migration/new?plan=${IDS.plan}&source=tidal_api`);
  });
});

describe("export uploads", () => {
  it("uploads playlist files with the folder they were in, and saves the draft", async () => {
    fake.on("POST", "/migration/uploads", { id: "up-1", filename: "mix.m3u8", size_bytes: 512, sha256: null, detected_kind: "m3u8", state: "ready", created_at: "2026-12-01T10:00:00Z", expires_at: null });
    serveSaving({ adapter: "files", upload_ids: ["up-1"], credential: null });
    wrap(<UploadConnect provider={TYPES.files} onBack={back} />);
    expect(screen.queryByTestId("migration-bundle-upload")).not.toBeInTheDocument();
    await userEvent.upload(screen.getByTestId("upload-input"), new File(["#EXTM3U\n"], "mix.m3u8", { type: "audio/x-mpegurl" }));
    expect(await screen.findByRole("list", { name: "Uploaded files" })).toHaveTextContent("mix.m3u8");
    await userEvent.type(screen.getByRole("textbox", { name: /Folder the playlists were in/ }), "/home/ana/Music");
    await userEvent.click(screen.getByRole("button", { name: "Continue" }));
    await savedTo();
    expect(fake.sent("POST", "/migration/sources")[0].body).toEqual({ adapter: "files", name: "mix.m3u8", upload_ids: ["up-1"], settings: { playlist_folder: "/home/ana/Music" } });
  });

  it("offers the bundle upload for Sonara bundles only, in place of the plain one", () => {
    wrap(<UploadConnect provider={TYPES.bundle} onBack={back} />);
    expect(screen.getByTestId("migration-bundle-upload")).toBeInTheDocument();
    expect(screen.queryByRole("textbox", { name: /Folder the playlists were in/ })).not.toBeInTheDocument();
  });
});

describe("an account by its user name", () => {
  it("connects Last.fm by name alone, with no credential", async () => {
    serveSaving({ adapter: "lastfm", account_ref: "ana", credential: null });
    wrap(<AccountConnect provider={TYPES.lastfm} onBack={back} />);
    expect(screen.queryByLabelText(/token/)).not.toBeInTheDocument();
    await userEvent.type(screen.getByRole("textbox", { name: "Your Last.fm user name" }), "ana");
    await userEvent.click(screen.getByRole("button", { name: "Connect and continue" }));
    await savedTo();
    expect(fake.sent("POST", "/migration/sources")[0].body).toEqual({ adapter: "lastfm", account_ref: "ana" });
  });

  it("sends ListenBrainz's token once and corrects a mistyped name in place", async () => {
    serveSaving({ adapter: "listenbrainz", account_ref: "anna" }, [failing("ListenBrainz has no user named anna."), OK]);
    wrap(<AccountConnect provider={TYPES.listenbrainz} onBack={back} />);
    const name = screen.getByRole("textbox", { name: /Your ListenBrainz user name/ });
    await userEvent.type(name, "anna");
    const token = screen.getByLabelText(/Your ListenBrainz token/);
    await userEvent.type(token, "lb-token-123456");
    await userEvent.click(screen.getByRole("button", { name: "Connect and continue" }));
    expect(await screen.findByTestId("connect-failure")).toHaveTextContent("ListenBrainz has no user named anna.");
    expect(fake.sent("POST", "/migration/sources")[0].body).toEqual({ adapter: "listenbrainz", account_ref: "anna", credential: { kind: "token", secret: "lb-token-123456" } });
    expect(token).toHaveValue("");
    expect(document.body.innerHTML).not.toContain("lb-token-123456");

    await userEvent.clear(name);
    await userEvent.type(name, "ana");
    await userEvent.click(screen.getByRole("button", { name: "Connect and continue" }));
    await savedTo();
    expect(fake.sent("PATCH", `/migration/sources/${IDS.source}`)[0].body).toEqual({ account_ref: "ana" });
    expect(fake.sent("POST", "/migration/sources")).toHaveLength(1);
  });
});

describe("a server", () => {
  it("sends a user name and password as the credential only, clears them, and corrects the source in place", async () => {
    serveSaving({ adapter: "subsonic", scope: "server" }, [failing("Wrong username or password."), OK]);
    wrap(<ServerConnect provider={TYPES.subsonic} onBack={back} />);
    await userEvent.type(screen.getByRole("textbox", { name: "Address" }), "https://music.example.org");
    await userEvent.click(screen.getByRole("radio", { name: "User name and password" }));
    const username = screen.getByLabelText("User name");
    const password = screen.getByLabelText("Password");
    await userEvent.type(username, "alice");
    await userEvent.type(password, "hunter2");
    await userEvent.click(screen.getByRole("button", { name: "Connect and continue" }));
    expect(await screen.findByTestId("connect-failure")).toHaveTextContent("Wrong username or password.");
    const created = fake.sent("POST", "/migration/sources")[0].body as Record<string, unknown>;
    expect(created).toEqual({ adapter: "subsonic", base_url: "https://music.example.org", credential: { kind: "password", secret: "hunter2", extra: { username: "alice" } } });
    expect(created).not.toHaveProperty("account_ref");
    expect(username).toHaveValue("");
    expect(password).toHaveValue("");
    expect(document.body.innerHTML).not.toContain("hunter2");

    await userEvent.type(username, "alice");
    await userEvent.type(password, "correct horse");
    await userEvent.click(screen.getByRole("button", { name: "Connect and continue" }));
    await savedTo();
    expect(fake.sent("POST", "/migration/sources")).toHaveLength(1);
    expect(fake.sent("PATCH", `/migration/sources/${IDS.source}`)[0].body).toEqual({ base_url: "https://music.example.org", settings: {}, credential: { kind: "password", secret: "correct horse", extra: { username: "alice" } } });
    expect(fake.sent("POST", `${PLAN_PATH}/wizard`)[0].body).toEqual({ step: "connection", data: { source_id: IDS.source } });
  });

  it("sends an API key with a certificate authority, and a refused certificate check only with its warning", async () => {
    serveSaving({ adapter: "jellyfin", scope: "server" });
    wrap(<ServerConnect provider={TYPES.jellyfin} onBack={back} />);
    expect(screen.queryByRole("radio")).not.toBeInTheDocument();
    await userEvent.type(screen.getByRole("textbox", { name: "Address" }), "https://jellyfin.lan:8920");
    await userEvent.type(screen.getByLabelText("API key"), "jf-key-0123456789");
    await userEvent.type(screen.getByRole("textbox", { name: /User ID/ }), "u-42");
    await userEvent.click(screen.getByText("Connection security (optional)"));
    const ca = screen.getByRole("textbox", { name: /Your own certificate authority/ });
    await userEvent.type(ca, "-----BEGIN CERTIFICATE-----");
    expect(screen.queryByRole("note")).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("checkbox", { name: /Don’t check the server’s HTTPS certificate/ }));
    expect(screen.getByRole("note")).toHaveTextContent("could read the credential");
    await userEvent.click(screen.getByRole("button", { name: "Connect and continue" }));
    await savedTo();
    expect(fake.sent("POST", "/migration/sources")[0].body).toEqual({
      adapter: "jellyfin", base_url: "https://jellyfin.lan:8920", settings: { tls_verify: false, user_id: "u-42" },
      credential: { kind: "api_key", secret: "jf-key-0123456789", ca_pem: "-----BEGIN CERTIFICATE-----" },
    }); // prettier-ignore
    expect(ca).toHaveValue("-----BEGIN CERTIFICATE-----"); // public, kept for a retry
    expect(screen.getByLabelText("API key", { selector: "input[type=password]" })).toHaveValue("");
  });

  it("signs in to Plex with a code, checking until it's approved; the token never reaches the page", async () => {
    serveSaving({ adapter: "plex", scope: "server", credential: null });
    fake.on("POST", `/migration/sources/${IDS.source}/plex/pin`, { pin_id: "pin-1", code: "K7Q2", auth_url: "https://app.plex.tv/auth#?code=K7Q2", expires_at: "2026-12-01T10:15:00Z" });
    let checks = 0;
    fake.on("POST", `/migration/sources/${IDS.source}/plex/pin/pin-1`, () => ({ state: ++checks < 2 ? "waiting" : "connected" }));
    wrap(<ServerConnect provider={TYPES.plex} onBack={back} pollInterval={5} />);
    expect(screen.getByRole("radio", { name: "Sign in with Plex" })).toBeChecked();
    expect(screen.queryByLabelText("Access token", { selector: "input[type=password]" })).not.toBeInTheDocument();
    await userEvent.type(screen.getByRole("textbox", { name: "Address" }), "http://plex.lan:32400");
    await userEvent.click(screen.getByRole("button", { name: "Continue to the Plex sign-in" }));
    expect(await screen.findByTestId("plex-code")).toHaveTextContent("K7Q2");
    const link = screen.getByRole("link", { name: /Open Plex’s sign-in page/ });
    expect(link).toHaveAttribute("href", "https://app.plex.tv/auth#?code=K7Q2");
    expect(link).toHaveAttribute("target", "_blank");
    await savedTo();
    expect(fake.sent("POST", "/migration/sources")[0].body).toEqual({ adapter: "plex", base_url: "http://plex.lan:32400" });
    expect(checks).toBe(2);
    expect(fake.sent("POST", `/migration/sources/${IDS.source}/test`)).toHaveLength(1);
  });

  it("says when the Plex code expired and starts again", async () => {
    serveSaving({ adapter: "plex", scope: "server", credential: null });
    let pins = 0;
    fake.on("POST", `/migration/sources/${IDS.source}/plex/pin`, () => ({ pin_id: `pin-${++pins}`, code: `CODE${pins}`, auth_url: "https://app.plex.tv/auth", expires_at: "2026-12-01T10:15:00Z" }));
    fake.on("POST", `/migration/sources/${IDS.source}/plex/pin/pin-1`, { state: "expired" });
    fake.on("POST", `/migration/sources/${IDS.source}/plex/pin/pin-2`, { state: "waiting" });
    wrap(<ServerConnect provider={TYPES.plex} onBack={back} pollInterval={5} />);
    await userEvent.type(screen.getByRole("textbox", { name: "Address" }), "http://plex.lan:32400");
    await userEvent.click(screen.getByRole("button", { name: "Continue to the Plex sign-in" }));
    expect(await screen.findByText("The code expired before it was approved.")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Start the sign-in again" }));
    expect(await screen.findByTestId("plex-code")).toHaveTextContent("CODE2");
    expect(router.replace).not.toHaveBeenCalled();
  });

  it("can paste a Plex token instead", async () => {
    serveSaving({ adapter: "plex", scope: "server" });
    wrap(<ServerConnect provider={TYPES.plex} onBack={back} />);
    await userEvent.type(screen.getByRole("textbox", { name: "Address" }), "http://plex.lan:32400");
    await userEvent.click(screen.getByRole("radio", { name: "Access token" }));
    await userEvent.type(screen.getByLabelText("Access token", { selector: "input[type=password]" }), "plex-token-0123456");
    await userEvent.click(screen.getByRole("button", { name: "Connect and continue" }));
    await savedTo();
    expect(fake.sent("POST", "/migration/sources")[0].body).toMatchObject({ adapter: "plex", credential: { kind: "token", secret: "plex-token-0123456" } });
    expect(fake.sent("POST", `/migration/sources/${IDS.source}/plex/pin`)).toHaveLength(0);
  });
});

describe("a streaming service", () => {
  const connection = (over: Record<string, unknown> = {}) => ({ configured: true, connected: true, status: "connected", provider_account_id: "pa-1", display_name: "Ana", library_access: false, missing_scopes: ["user-library-read"], ...over });

  it("asks to allow library access with a sign-in that comes back here, or continues with playlists", async () => {
    const open = vi.spyOn(signInPage, "open").mockImplementation(() => undefined);
    fake.on("GET", "/migration/connections", { spotify: connection(), tidal: connection({ configured: false, connected: false, provider_account_id: null }) });
    fake.on("POST", "/migration/connections/spotify/authorize", { authorize_url: "https://accounts.spotify.com/authorize?state=s1" });
    serveSaving({ adapter: "spotify_api", provider_account_id: "pa-1", credential: null });
    wrap(<OAuthConnect provider={TYPES.spotify} onBack={back} planId={IDS.plan} />);
    expect(await screen.findByTestId("oauth-state")).toHaveTextContent("To import your saved tracks and albums, followed artists and recent plays, allow library access");
    await userEvent.click(screen.getByRole("button", { name: "Allow library access" }));
    await waitFor(() => expect(open).toHaveBeenCalledWith("https://accounts.spotify.com/authorize?state=s1"));
    expect(fake.sent("POST", "/migration/connections/spotify/authorize")[0].body).toEqual({ return_to: `/migration/new?plan=${IDS.plan}&source=spotify_api` });

    await userEvent.click(screen.getByRole("button", { name: "Continue with playlists only" }));
    await waitFor(() => expect(fake.sent("POST", `${PLAN_PATH}/wizard`)).toHaveLength(1));
    expect(fake.sent("POST", "/migration/sources")[0].body).toEqual({ adapter: "spotify_api", provider_account_id: "pa-1" });
    expect(fake.sent("POST", "/migration/plans")).toHaveLength(0); // a template's draft gets the source
  });

  it("shows how the sign-in ended, and says when the service isn't set up", async () => {
    search = new URLSearchParams({ source: "tidal_api", tidal: "error", message: "You declined." });
    fake.on("GET", "/migration/connections", { spotify: connection(), tidal: connection({ configured: false, connected: false, provider_account_id: null }) });
    wrap(<OAuthConnect provider={TYPES.tidal} onBack={back} />);
    expect(await screen.findByRole("alert")).toHaveTextContent("TIDAL sign-in: You declined.");
    expect(screen.getByTestId("oauth-state")).toHaveTextContent("TIDAL isn't set up on this server. An administrator adds it under Settings, Integrations.");
    expect(screen.queryByRole("button", { name: /Continue/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Connect TIDAL/ })).not.toBeInTheDocument();
  });
});

describe("a folder or a bucket on this server", () => {
  it("checks a folder, then points the source at a library folder in place", async () => {
    fake.on("GET", "/library/roots", { items: [{ id: "root-1", name: "Shared", path: "/music/shared" }, { id: "root-2", name: "In the bucket", path: "storage://loc-1" }] });
    serveSaving({ adapter: "filesystem", scope: "server", credential: null }, [failing("The folder isn't there. Is the share mounted?"), OK]);
    wrap(<FolderConnect provider={TYPES.folder} onBack={back} />);
    await userEvent.type(screen.getByRole("textbox", { name: "Folder" }), "/music/old");
    await userEvent.click(screen.getByRole("button", { name: "Check the folder and continue" }));
    expect(await screen.findByTestId("connect-failure")).toHaveTextContent("The folder isn't there.");
    expect(fake.sent("POST", "/migration/sources")[0].body).toEqual({ adapter: "filesystem", settings: { path: "/music/old" } });

    await userEvent.click(screen.getByRole("radio", { name: "One of Sonara’s library folders" }));
    const libraries = screen.getByRole("group", { name: "Library folder" });
    expect(within(libraries).queryByRole("radio", { name: "In the bucket" })).not.toBeInTheDocument();
    await userEvent.click(within(libraries).getByRole("radio", { name: "Shared" }));
    await userEvent.click(screen.getByRole("button", { name: "Check the folder and continue" }));
    await savedTo();
    expect(fake.sent("PATCH", `/migration/sources/${IDS.source}`)[0].body).toEqual({ library_root_id: "root-1" });
  });

  it("offers Sonara Storage's buckets, never a folder location", async () => {
    fake.on("GET", "/storage/locations", { items: [{ id: "loc-1", name: "Music bucket", bucket: "music", enabled: true, provider: { id: "p1", name: "Wasabi", kind: "s3", flavor: "wasabi" } }, { id: "loc-2", name: "Disk", bucket: null, enabled: true, provider: { id: "p2", name: "This server", kind: "local", flavor: "local" } }] });
    serveSaving({ adapter: "s3", scope: "server", credential: null, storage_location_id: "loc-1" });
    wrap(<StorageConnect provider={TYPES.s3} onBack={back} />);
    await userEvent.click(await screen.findByRole("radio", { name: "Music bucket" }));
    expect(screen.queryByRole("radio", { name: "Disk" })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Connect and continue" }));
    await savedTo();
    expect(fake.sent("POST", "/migration/sources")[0].body).toEqual({ adapter: "s3", storage_location_id: "loc-1" });
  });

  it("says where to add a bucket when there's none", async () => {
    fake.on("GET", "/storage/locations", { items: [] });
    wrap(<StorageConnect provider={TYPES.s3} onBack={back} />);
    expect(await screen.findByRole("link", { name: "Settings, Storage" })).toHaveAttribute("href", "/settings/storage");
    expect(screen.getByRole("button", { name: "Connect and continue" })).toBeDisabled();
  });
});

describe("a module's source type", () => {
  it("sends plain fields as settings and secret ones in the credential only", async () => {
    serveSaving({ adapter: TYPES.module.id, scope: "server" });
    wrap(<ModuleConnect provider={TYPES.module} onBack={back} />);
    expect(screen.queryByRole("textbox", { name: /^Name/ })).toBeInTheDocument();
    await userEvent.type(screen.getByRole("textbox", { name: "Address" }), "https://lib.example");
    const key = screen.getByLabelText("API key");
    await userEvent.type(key, "module-secret-1");
    await userEvent.click(screen.getByRole("button", { name: "Connect and continue" }));
    await savedTo();
    expect(fake.sent("POST", "/migration/sources")[0].body).toEqual({ adapter: TYPES.module.id, settings: { config: { url: "https://lib.example" } }, credential: { kind: "token", extra: { api_key: "module-secret-1" } } });
    expect(key).toHaveValue("");
  });
});
