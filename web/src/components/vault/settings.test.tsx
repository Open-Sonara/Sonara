import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { CodeText, VaultSettingsPage } from "./settings";
import { destination, fake, IDS, invalid, job, notificationPrefs, protectionRule, protectionRules, vaultKey, vaultSettings } from "./test-fixtures";

let permissions: string[] = ["vault.use"];
let passwordSet = true;
const toasts = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn(), warning: vi.fn(), message: vi.fn() }));
const saved = vi.hoisted(() => ({ files: [] as { filename: string; text: string }[] }));

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn(), replace: vi.fn() }), useSearchParams: () => new URLSearchParams(), usePathname: () => "/vault/settings", useParams: () => ({}) }));
vi.mock("sonner", () => ({ toast: toasts }));
vi.mock("@/lib/auth/auth-provider", () => ({
  useCurrentUser: () => ({ id: IDS.me, username: "zoey", permissions, password_set: passwordSet }),
  useAuth: () => ({ user: { id: IDS.me, username: "zoey", permissions, password_set: passwordSet }, features: {} }),
}));
vi.mock("@/lib/vault/download", async (original) => ({
  ...(await original<typeof import("@/lib/vault/download")>()),
  saveTextFile: (filename: string, text: string) => saved.files.push({ filename, text }),
}));
vi.mock("@/lib/api/client", async (original) => {
  const actual = await original<typeof import("@/lib/api/client")>();
  const { fakeClient } = await import("./test-fixtures");
  return { ...actual, ...fakeClient() };
});

let client: QueryClient;
function wrap(children: ReactNode) {
  client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(<QueryClientProvider client={client}>{children}</QueryClientProvider>);
}

const MANAGER = ["vault.use", "vault.restore", "vault.manage"];
const KIT = "AGE-SECRET-KEY-1QQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQ";
const HINT = "Generate an offline key with `age-keygen -pq=false -o offline-key.txt` on another computer, keep that file there, and paste the public key it prints (age1…).";

function managerRoutes() {
  fake.on("GET", "/vault/notifications", notificationPrefs());
  fake.on("GET", "/vault/keys", { items: [vaultKey()], offline_key_hint: HINT });
  fake.on("GET", "/vault/protection", protectionRules());
  fake.on("GET", "/vault/settings", vaultSettings());
  fake.on("GET", "/vault/destinations", { items: [destination(), destination({ id: IDS.remote, name: "Offsite S3", kind: "location" })] });
}

/** Everything React Query holds, as text. */
function cached(): string {
  return JSON.stringify([client.getQueryCache().getAll().map((q) => q.state.data), client.getMutationCache().getAll().map((m) => [m.state.data, m.state.variables])]);
}

beforeAll(() => {
  Element.prototype.hasPointerCapture ??= () => false;
  Element.prototype.releasePointerCapture ??= () => undefined;
  Element.prototype.scrollIntoView ??= () => undefined;
});

beforeEach(() => {
  permissions = ["vault.use"];
  passwordSet = true;
  saved.files.length = 0;
  fake.reset();
  vi.clearAllMocks();
});

describe("Vault settings for everyone", () => {
  it("shows only the person’s notifications, and asks nothing of the manager endpoints", async () => {
    fake.on("GET", "/vault/notifications", notificationPrefs());
    wrap(<VaultSettingsPage />);
    expect(await screen.findByTestId("vault-notifications")).toBeInTheDocument();
    expect(screen.getByTestId("vault-digests-off")).toHaveTextContent("digests are off on this server");
    expect(screen.getByText("An operation blocked by its protection")).toBeInTheDocument();
    expect(screen.getByText(/for people who manage backups/)).toBeInTheDocument();
    expect(fake.calls.map((c) => c.path)).toEqual(["/vault/notifications"]);
  });

  it("says that muting Vault notifications silences critical ones too", async () => {
    fake.on("GET", "/vault/notifications", notificationPrefs({ muted: true }));
    wrap(<VaultSettingsPage />);
    const muted = await screen.findByTestId("vault-notifications-muted");
    expect(muted).toHaveTextContent("critical ones included");
    expect(within(muted).getByRole("link", { name: "Notification settings" })).toHaveAttribute("href", "/settings/notifications");
  });

  it("lists what a digest counts when the person gets one", async () => {
    fake.on("GET", "/vault/notifications", notificationPrefs({ digests_available: true, frequency: "daily", default_frequency: "daily", digest_lines: [{ key: "restores_finished", events: ["vault.restore_completed"] }] }));
    wrap(<VaultSettingsPage />);
    expect(await screen.findByText("Your daily digest counts")).toBeInTheDocument();
    expect(screen.getByText("Your restores that finished")).toBeInTheDocument();
    expect(screen.getByTestId("vault-notification-frequency")).toHaveTextContent("Server default (daily digest)");
  });
});

describe("Encryption keys", () => {
  it("warns about a key without a recovery copy and lists what protects the others", async () => {
    permissions = MANAGER;
    managerRoutes();
    fake.on("GET", "/vault/keys", {
      items: [vaultKey(), vaultKey({ key_id: "vk_old", label: "Old key", status: "retired", retired_at: "2026-11-01T00:00:00Z", recovery_paths: ["kit", "offline"], independent_recovery: true, kit_exported_at: "2026-10-01T00:00:00Z", offline_recipients: [{ label: "Safe", recipient: "age1abc", added_at: null }] })],
      offline_key_hint: HINT,
    });
    wrap(<VaultSettingsPage />);
    const cards = await screen.findAllByTestId("vault-key");
    expect(within(cards[0]).getByTestId("key-no-recovery")).toHaveTextContent("no recovery copy");
    expect(within(cards[0]).getByTestId("key-rotate")).toBeInTheDocument();
    expect(within(cards[1]).queryByTestId("key-no-recovery")).not.toBeInTheDocument();
    expect(within(cards[1]).getAllByText("Retired")).toHaveLength(2); // the badge and the date
    expect(within(cards[1]).getByTestId("key-recovery-paths")).toHaveTextContent("Recovery kit downloaded");
    expect(within(cards[1]).queryByTestId("key-rotate")).not.toBeInTheDocument();
  });

  it("downloads the recovery kit as a file after the password, and keeps none of it", async () => {
    permissions = MANAGER;
    managerRoutes();
    let attempts = 0;
    fake.on("POST", "/vault/keys/vk_0123456789ab/kit", (body: unknown) => {
      attempts += 1;
      if ((body as { current_password: string }).current_password !== "right password") throw invalid({ current_password: ["is incorrect"] });
      return { key_id: "vk_0123456789ab", filename: "sonara-vault-recovery-kit-vk_0123456789ab.txt", kit: KIT };
    });
    wrap(<VaultSettingsPage />);
    const user = userEvent.setup();
    await user.click(await screen.findByTestId("key-kit"));
    const dialog = await screen.findByTestId("kit-dialog");
    const download = within(dialog).getByTestId("kit-download");
    expect(download).toBeDisabled();
    await user.type(within(dialog).getByLabelText("Your password"), "wrong");
    await user.click(within(dialog).getByTestId("kit-confirm"));
    await user.click(download);
    expect(await within(dialog).findByText("That password isn’t right.")).toBeInTheDocument();
    expect(within(dialog).getByLabelText("Your password")).toHaveValue("");
    expect(saved.files).toHaveLength(0);
    await user.type(within(dialog).getByLabelText("Your password"), "right password");
    await user.click(download);
    await waitFor(() => expect(saved.files).toEqual([{ filename: "sonara-vault-recovery-kit-vk_0123456789ab.txt", text: KIT }]));
    expect(attempts).toBe(2);
    expect(fake.sent("POST", "/vault/keys/vk_0123456789ab/kit")[1].body).toEqual({ confirm: true, current_password: "right password" });
    await waitFor(() => expect(screen.queryByTestId("kit-dialog")).not.toBeInTheDocument());
    expect(cached()).not.toContain(KIT);
    expect(cached()).not.toContain("right password");
  });

  it("asks only for the confirmation when the account has no password", async () => {
    permissions = MANAGER;
    passwordSet = false;
    managerRoutes();
    fake.on("POST", "/vault/keys/vk_0123456789ab/kit", { key_id: "vk_0123456789ab", filename: "kit.txt", kit: KIT });
    wrap(<VaultSettingsPage />);
    const user = userEvent.setup();
    await user.click(await screen.findByTestId("key-kit"));
    const dialog = await screen.findByTestId("kit-dialog");
    expect(within(dialog).queryByLabelText("Your password")).not.toBeInTheDocument();
    await user.click(within(dialog).getByTestId("kit-confirm"));
    await user.click(within(dialog).getByTestId("kit-download"));
    await waitFor(() => expect(saved.files).toHaveLength(1));
  });

  it("sets a passphrase only once it meets the rules, and keeps none of it", async () => {
    permissions = MANAGER;
    managerRoutes();
    fake.on("PUT", "/vault/keys/vk_0123456789ab/passphrase", vaultKey({ passphrase_set_at: "2026-12-11T00:00:00Z", recovery_paths: ["passphrase"], independent_recovery: true }));
    wrap(<VaultSettingsPage />);
    const user = userEvent.setup();
    await user.click(await screen.findByTestId("key-passphrase"));
    const dialog = await screen.findByTestId("passphrase-dialog");
    const save = within(dialog).getByTestId("passphrase-save");
    await user.type(within(dialog).getByLabelText("Passphrase"), "zoey 123");
    expect(save).toBeDisabled();
    expect(within(dialog).getByText(/Doesn’t contain your username/)).toHaveTextContent("(not met)");
    await user.clear(within(dialog).getByLabelText("Passphrase"));
    await user.type(within(dialog).getByLabelText("Passphrase"), "correct horse battery");
    await user.type(within(dialog).getByLabelText("Repeat the passphrase"), "correct horse batter");
    expect(within(dialog).getByText("The passphrases don’t match.")).toBeInTheDocument();
    expect(save).toBeDisabled();
    await user.type(within(dialog).getByLabelText("Repeat the passphrase"), "y");
    await user.click(save);
    await waitFor(() => expect(fake.sent("PUT", "/vault/keys/vk_0123456789ab/passphrase")).toHaveLength(1));
    expect(fake.sent("PUT", "/vault/keys/vk_0123456789ab/passphrase")[0].body).toEqual({ passphrase: "correct horse battery" });
    await waitFor(() => expect(screen.queryByTestId("passphrase-dialog")).not.toBeInTheDocument());
    expect(cached()).not.toContain("correct horse battery");
  });

  it("adds an offline key with the age-keygen instructions and refuses post-quantum keys", async () => {
    permissions = MANAGER;
    managerRoutes();
    fake.on("POST", "/vault/keys/vk_0123456789ab/recipients", vaultKey({ offline_recipients: [{ label: "Safe", recipient: "age1xyz", added_at: null }], recovery_paths: ["offline"], independent_recovery: true }));
    wrap(<VaultSettingsPage />);
    const user = userEvent.setup();
    await user.click(await screen.findByTestId("key-offline"));
    expect(await screen.findByText("age-keygen -pq=false -o offline-key.txt")).toBeInTheDocument();
    await user.type(screen.getByTestId("offline-recipient"), "age1pq1abc");
    expect(screen.getByText(/not a post-quantum/)).toBeInTheDocument();
    expect(screen.getByTestId("offline-add")).toBeDisabled();
    await user.clear(screen.getByTestId("offline-recipient"));
    await user.type(screen.getByTestId("offline-recipient"), "age1xyz");
    await user.click(screen.getByTestId("offline-add"));
    await waitFor(() => expect(fake.sent("POST", "/vault/keys/vk_0123456789ab/recipients")[0]?.body).toEqual({ recipient: "age1xyz", label: "Offline key" }));
  });

  it("rotates after saying what happens, and shows the rotation waiting for a recovery copy", async () => {
    permissions = MANAGER;
    managerRoutes();
    fake.on("POST", "/vault/keys/vk_0123456789ab/rotate", { job: job({ kind: "rotate_key", status: "queued" }) });
    wrap(<VaultSettingsPage />);
    const user = userEvent.setup();
    await user.click(await screen.findByTestId("key-rotate"));
    expect(await screen.findByText(/Existing backups aren’t re-encrypted/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Rotate" }));
    await waitFor(() => expect(fake.sent("POST", "/vault/keys/vk_0123456789ab/rotate")).toHaveLength(1));
  });

  it("follows a rotation that waits for the new key", async () => {
    permissions = MANAGER;
    managerRoutes();
    fake.on("GET", "/vault/keys", { items: [vaultKey({ rotation_job_id: IDS.job, recovery_paths: ["kit"], independent_recovery: true })], offline_key_hint: HINT });
    fake.on("GET", `/vault/jobs/${IDS.job}`, job({ kind: "rotate_key", status: "waiting", waiting_for: "key_not_exported" }));
    wrap(<VaultSettingsPage />);
    const rotation = await screen.findByTestId("key-rotation");
    expect(await within(rotation).findByText(/rotation waits until the new key has a recovery copy/)).toBeInTheDocument();
    expect(screen.queryByTestId("key-rotate")).not.toBeInTheDocument();
  });

  it("renders the server’s hint with its command as code", () => {
    render(<CodeText text="Run `age-keygen -pq=false` now" />);
    expect(screen.getByText("age-keygen -pq=false").tagName).toBe("CODE");
  });
});

describe("Protection rules", () => {
  it("shows what’s in force, which policy requires it, and saves a choice", async () => {
    permissions = MANAGER;
    managerRoutes();
    fake.on("GET", "/vault/protection", protectionRules([
      protectionRule({ kind: "library.organize", label: "Organizing files", protects: "media", default: "off", requirement: "required", source: "assignment", policies: [{ id: IDS.policy, name: "Nightly" }] }),
      protectionRule({ kind: "flow.checkpoint", label: "A workflow’s recovery point", protects: "database", default: "off", requirement: "off", configurable: false }),
    ]));
    fake.on("PUT", "/vault/protection", protectionRules([protectionRule({ kind: "library.organize", label: "Organizing files", setting: "best_effort", requirement: "required", source: "assignment" })]));
    fake.on("GET", "/vault/settings", vaultSettings());
    wrap(<VaultSettingsPage />);
    const section = await screen.findByRole("region", { name: "Protection for risky operations" });
    const rows = await within(section).findAllByTestId("protection-rule");
    expect(within(rows[0]).getByRole("link", { name: "Nightly" })).toHaveAttribute("href", `/vault/policies/${IDS.policy}`);
    expect(within(rows[0]).getByText(/assignment wins/)).toBeInTheDocument();
    expect(within(rows[1]).getByText(/Always recorded only/)).toBeInTheDocument();
    expect(within(rows[1]).queryByRole("combobox")).not.toBeInTheDocument();
    const user = userEvent.setup();
    await user.click(within(rows[0]).getByRole("combobox", { name: "Requirement for Organizing files" }));
    await user.click(await screen.findByRole("option", { name: "Best effort" }));
    await waitFor(() => expect(fake.sent("PUT", "/vault/protection")[0]?.body).toEqual({ requirements: { "library.organize": "best_effort" } }));
  });

  it("scrolls to the section a link names (#protection) once every section has loaded", async () => {
    permissions = MANAGER;
    managerRoutes();
    const scrolled: string[] = [];
    const spy = vi.spyOn(Element.prototype, "scrollIntoView").mockImplementation(function (this: Element) {
      // What was on the page when it scrolled: the keys above the section and the section's own rows.
      const count = (testid: string) => document.querySelectorAll(`[data-testid="${testid}"]`).length;
      scrolled.push(`${this.id}: ${count("vault-key")} key, ${count("protection-rule")} rules`);
    });
    window.history.replaceState(null, "", "#protection");
    try {
      wrap(<VaultSettingsPage />);
      await waitFor(() => expect(scrolled).toHaveLength(1));
      expect(scrolled[0]).toBe(`protection: 1 key, ${screen.getAllByTestId("protection-rule").length} rules`);
      // One request per endpoint: the page's readiness check shares the sections' queries.
      expect(fake.calls.filter((c) => c.path === "/vault/keys")).toHaveLength(1);
    } finally {
      window.history.replaceState(null, "", window.location.pathname);
      spy.mockRestore();
    }
  });
});

describe("Server settings", () => {
  it("saves over the settings as they are now, so protection rules aren’t sent back stale", async () => {
    permissions = MANAGER;
    managerRoutes();
    let reads = 0;
    fake.on("GET", "/vault/settings", () => {
      reads += 1;
      return vaultSettings(reads > 1 ? { protection: { "tracks.purge": "off" } } : {});
    });
    fake.on("PUT", "/vault/settings", (body: unknown) => body);
    wrap(<VaultSettingsPage />);
    const user = userEvent.setup();
    const days = await screen.findByTestId("setting-recycle_bin_days");
    await user.clear(days);
    await user.type(days, "60");
    await user.click(screen.getByTestId("settings-save"));
    await waitFor(() => expect(fake.sent("PUT", "/vault/settings")).toHaveLength(1));
    expect(fake.sent("PUT", "/vault/settings")[0].body).toMatchObject({ recycle_bin_days: 60, protection: { "tracks.purge": "off" }, timezone: "UTC" });
  });

  it("checks ranges before sending and shows the server’s field errors", async () => {
    permissions = MANAGER;
    managerRoutes();
    fake.on("PUT", "/vault/settings", () => {
      throw invalid({ timezone: ["unknown time zone"] });
    });
    wrap(<VaultSettingsPage />);
    const user = userEvent.setup();
    const jobs = await screen.findByTestId("setting-max_concurrent_jobs");
    await user.clear(jobs);
    await user.type(jobs, "9");
    await user.click(screen.getByTestId("settings-save"));
    expect(await screen.findByText("Enter a whole number from 1 to 4.")).toBeInTheDocument();
    expect(fake.sent("PUT", "/vault/settings")).toHaveLength(0);
    await user.clear(jobs);
    await user.type(jobs, "2");
    await user.clear(screen.getByTestId("setting-timezone"));
    await user.type(screen.getByTestId("setting-timezone"), "Mars/Base");
    await user.click(screen.getByTestId("settings-save"));
    expect(await screen.findByText("unknown time zone")).toBeInTheDocument();
  });

  it("shows loading and error states", async () => {
    permissions = MANAGER;
    managerRoutes();
    fake.on("GET", "/vault/settings", () => {
      throw invalid({});
    });
    wrap(<VaultSettingsPage />);
    expect(screen.getByText("Loading Vault settings")).toBeInTheDocument();
    expect(await screen.findByText("Couldn’t load the Vault settings")).toBeInTheDocument();
  });
});
