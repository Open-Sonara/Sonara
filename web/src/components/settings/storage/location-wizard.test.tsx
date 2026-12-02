import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { Flavor, Provider, StorageLocation, TestReport } from "@/lib/storage/types";
import { LocationWizard } from "./location-wizard";
import { activeStorageSection } from "./storage-shell";

const api = vi.hoisted(() => ({
  flavors: vi.fn(),
  providers: vi.fn(),
  createProvider: vi.fn(),
  createLocation: vi.fn(),
  updateLocation: vi.fn(),
  testUnsaved: vi.fn(),
  testLocation: vi.fn(),
  location: vi.fn(),
  enableLocation: vi.fn(),
  addLibraryRoot: vi.fn(),
}));
const toasts = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }));

vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions: ["storage.manage", "library.manage"] }) }));
vi.mock("sonner", () => ({ toast: toasts }));
vi.mock("@/lib/api/endpoints", () => ({ settingsApi: { get: vi.fn().mockResolvedValue({ default_url_expiry_s: 600 }) } }));
vi.mock("@/lib/storage/api", async (importOriginal) => ({ ...(await importOriginal<typeof import("@/lib/storage/api")>()), storageApi: api }));

const R2: Flavor = {
  kind: "s3",
  flavor: "r2",
  label: "Cloudflare R2",
  description: "Object storage without download fees.",
  fields: [
    { key: "account_id", label: "Account ID", type: "string", required: true, placeholder: null, help: null, options: null },
    { key: "access_key_id", label: "Access key ID", type: "string", required: true, placeholder: null, help: null, options: null },
  ],
  defaults: { endpoint_url: null, region: "auto", addressing_style: "path" },
  capabilities: ["list", "read", "presigned_urls"],
  storage_classes: [],
  notes: [],
  module: null,
};
const DISK: Flavor = { ...R2, kind: "local", flavor: "disk", label: "This server", fields: [], defaults: { endpoint_url: null, region: null, addressing_style: null } };

const BUILTIN = { id: "builtin", name: "This server", kind: "local", flavor: "disk", builtin: true, credentials: [], credential: null, locations: 1 } as unknown as Provider;

const ACCOUNT = "0123456789abcdef0123456789abcdef";
const SECRET = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY";

function report(ok: boolean): TestReport {
  return {
    ok,
    latency_ms: 420,
    steps: ok
      ? [
          { key: "endpoint", label: "Reach the endpoint", ok: true, skipped: false, detail: null, duration_ms: 40 },
          { key: "list", label: "List the bucket", ok: true, skipped: false, detail: null, duration_ms: 80 },
          { key: "write", label: "Write a test file", ok: false, skipped: true, detail: "Read-only location", duration_ms: null },
        ]
      : [
          { key: "endpoint", label: "Reach the endpoint", ok: true, skipped: false, detail: null, duration_ms: 40 },
          { key: "list", label: "List the bucket", ok: false, skipped: false, detail: "The secret key is wrong (AccessDenied)", duration_ms: 90 },
        ],
    capabilities: ok ? { list: true, presigned_urls: true } : {},
    problems: [],
    warnings: [],
  };
}

function location(over: Partial<StorageLocation> = {}): StorageLocation {
  return {
    id: "loc1",
    name: "Music on R2",
    purpose: "library",
    provider: { id: "prov1", name: "Cloudflare R2", kind: "s3", flavor: "r2" },
    bucket: "my-music",
    prefix: "",
    base_path: null,
    mode: "read_only",
    enabled: false,
    quota_bytes: null,
    priority: 100,
    tier: "hot",
    media_types: [],
    storage_class: null,
    streaming_mode: "proxied",
    url_expiry_s: 600,
    max_concurrency: 4,
    requests_per_second: null,
    cache_policy: "default",
    fetch_for_analysis: true,
    pricing: {},
    thresholds: {},
    background_restricted: false,
    restricted_reason: null,
    health: { status: "unknown", checked_at: null, error: null, unavailable_since: null },
    capabilities: {},
    used_bytes: null,
    object_count: null,
    usage_checked_at: null,
    library_root: null,
    events: { enabled: false, configured: false },
    last_test_at: null,
    last_test_ok: null,
    created_at: "2026-11-30T00:00:00Z",
    ...over,
  };
}

function renderWizard() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <LocationWizard />
    </QueryClientProvider>,
  );
}

async function fillUpToTest(user: ReturnType<typeof userEvent.setup>) {
  await user.click(await screen.findByRole("radio", { name: /Cloudflare R2/ }));
  await user.click(screen.getByTestId("wizard-next"));
  await user.type(await screen.findByLabelText("Account ID"), ACCOUNT);
  await user.type(screen.getByLabelText("Access key ID"), "AKIAEXAMPLE7QX2");
  await user.type(screen.getByLabelText("Secret access key"), SECRET);
  await user.click(screen.getByTestId("wizard-next"));
  await user.type(await screen.findByLabelText("Location name"), "Music on R2");
  await user.type(screen.getByLabelText("Bucket"), "my-music");
  await user.click(screen.getByTestId("wizard-next"));
  await screen.findByTestId("wizard-step-test");
}

describe("the Add a storage location wizard", () => {
  beforeEach(() => {
    for (const fn of Object.values(api)) fn.mockReset();
    api.flavors.mockResolvedValue({ items: [DISK, R2] });
    api.providers.mockResolvedValue({ items: [BUILTIN] });
    window.localStorage.clear();
  });

  it("tests the unsaved connection, saves the provider and the location switched off, then enables it and adds the library", async () => {
    const user = userEvent.setup();
    api.testUnsaved.mockResolvedValue(report(true));
    api.createProvider.mockResolvedValue({ ...BUILTIN, id: "prov1", name: "Cloudflare R2", kind: "s3", flavor: "r2", builtin: false });
    api.createLocation.mockResolvedValue(location());
    api.testLocation.mockResolvedValue(report(true));
    api.location.mockResolvedValue(location({ last_test_ok: true, last_test_at: new Date().toISOString() }));
    api.enableLocation.mockResolvedValue(location({ enabled: true, last_test_ok: true, last_test_at: new Date().toISOString() }));
    api.addLibraryRoot.mockResolvedValue({ id: "root1", name: "Music on R2" });
    renderWizard();

    // The provider step gates on a choice.
    expect(await screen.findByTestId("wizard-next")).toBeDisabled();
    await fillUpToTest(user);

    // Can't continue before a passing test.
    expect(screen.getByTestId("wizard-next")).toBeDisabled();
    expect(screen.getByText("Run the connection test first.")).toBeInTheDocument();
    await user.click(screen.getByTestId("wizard-test"));
    const testReport = await screen.findByTestId("test-report");
    expect(within(testReport).getByTestId("test-summary")).toHaveTextContent("All 2 checks passed in 420 ms.");
    expect(within(testReport).getAllByTestId("test-step")).toHaveLength(3);
    const [provider, where] = api.testUnsaved.mock.calls[0];
    expect(provider).toMatchObject({ kind: "s3", flavor: "r2", endpoint_url: `https://${ACCOUNT}.r2.cloudflarestorage.com`, credential: { kind: "static", access_key_id: "AKIAEXAMPLE7QX2", secret_access_key: SECRET } });
    expect(where).toMatchObject({ name: "Music on R2", bucket: "my-music", prefix: "", url_expiry_s: 600 });

    // Changing the bucket makes the test stale.
    await user.click(screen.getByRole("button", { name: /Back/ }));
    await user.type(screen.getByLabelText("Bucket"), "-2");
    await user.click(screen.getByTestId("wizard-next"));
    expect(screen.getByTestId("wizard-next")).toBeDisabled();
    expect(screen.getByText("The connection changed since the last test. Test it again.")).toBeInTheDocument();
    await user.click(screen.getByTestId("wizard-test"));
    await waitFor(() => expect(screen.getByTestId("wizard-next")).toBeEnabled());

    await user.click(screen.getByTestId("wizard-next"));
    await screen.findByTestId("wizard-step-options");
    await user.click(screen.getByTestId("wizard-next"));
    expect(await screen.findByTestId("wizard-review")).toHaveTextContent("my-music-2/");
    await user.click(screen.getByTestId("wizard-save"));

    const done = await screen.findByTestId("wizard-done");
    expect(api.createProvider).toHaveBeenCalledTimes(1);
    expect(api.createLocation.mock.calls[0][0]).toMatchObject({ provider_id: "prov1", name: "Music on R2", bucket: "my-music-2", purpose: "library", mode: "read_only" });
    expect(api.testLocation).toHaveBeenCalledWith("loc1");
    expect(within(done).getByText("Saved “Music on R2”")).toBeInTheDocument();
    // Adding the library waits for the location to be enabled.
    expect(within(done).getByTestId("wizard-add-root")).toBeDisabled();
    await user.click(within(done).getByTestId("wizard-enable"));
    await waitFor(() => expect(api.enableLocation).toHaveBeenCalledWith("loc1"));
    await user.click(await within(done).findByTestId("wizard-add-root"));
    await waitFor(() => expect(api.addLibraryRoot).toHaveBeenCalledWith({ storage_location_id: "loc1", name: "Music on R2" }));
    // Secrets are never kept in the browser's storage.
    expect(window.localStorage.length).toBe(0);
    expect(document.body.innerHTML).not.toContain(SECRET);
  });

  it("shows the failed step and its message, and keeps Continue disabled", async () => {
    const user = userEvent.setup();
    api.testUnsaved.mockResolvedValue(report(false));
    renderWizard();
    await fillUpToTest(user);
    await user.click(screen.getByTestId("wizard-test"));
    const testReport = await screen.findByTestId("test-report");
    expect(testReport).toHaveAttribute("data-ok", "false");
    expect(within(testReport).getByTestId("test-summary")).toHaveTextContent("Failed at “List the bucket”: The secret key is wrong (AccessDenied)");
    const failed = within(testReport).getAllByTestId("test-step").find((s) => s.getAttribute("data-status") === "failed");
    expect(failed).toHaveTextContent("The secret key is wrong (AccessDenied)");
    expect(screen.getByTestId("wizard-next")).toBeDisabled();
    expect(screen.getByText("The test failed. Fix the problem and test again.")).toBeInTheDocument();
  });

  it("makes a folder on this server general storage and points to Library folders for music", async () => {
    const user = userEvent.setup();
    renderWizard();
    await user.click(await screen.findByRole("radio", { name: /This server/ }));
    await user.click(screen.getByTestId("wizard-next"));
    await user.click(screen.getByTestId("wizard-next"));
    const note = await screen.findByTestId("local-purpose-note");
    expect(within(note).getByRole("link", { name: "Settings → Library folders" })).toHaveAttribute("href", "/settings/library");
    expect(screen.queryByRole("radio", { name: /Music library/ })).not.toBeInTheDocument();
  });

  it("shows the connection's errors only after trying to continue", async () => {
    const user = userEvent.setup();
    renderWizard();
    await user.click(await screen.findByRole("radio", { name: /Cloudflare R2/ }));
    await user.click(screen.getByTestId("wizard-next"));
    expect(screen.queryByText("Enter the access key ID.")).not.toBeInTheDocument();
    await user.click(screen.getByTestId("wizard-next"));
    expect(await screen.findByText("Enter the access key ID.")).toBeInTheDocument();
    expect(screen.getByText("Enter the secret access key.")).toBeInTheDocument();
    expect(screen.getByTestId("wizard-step-connection")).toBeInTheDocument();
  });
});

describe("storage sub-navigation", () => {
  it("marks the section a page belongs to", () => {
    expect(activeStorageSection("/settings/storage")).toBe("/settings/storage");
    expect(activeStorageSection("/settings/storage/locations/new")).toBe("/settings/storage");
    expect(activeStorageSection("/settings/storage/locations/abc")).toBe("/settings/storage");
    expect(activeStorageSection("/settings/storage/providers/abc")).toBe("/settings/storage/providers");
    expect(activeStorageSection("/settings/storage/migrations/123/")).toBe("/settings/storage/migrations");
    expect(activeStorageSection("/settings/storage/usage")).toBe("/settings/storage/usage");
  });
});
