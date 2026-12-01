import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { LocationGateway, StorageLocation } from "@/lib/storage/types";
import { GatewaySettings } from "./gateway-settings";

const api = vi.hoisted(() => ({ updateLocation: vi.fn(), gatewayCheck: vi.fn() }));
const probe = vi.hoisted(() => vi.fn());
const toasts = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }));

vi.mock("sonner", () => ({ toast: toasts }));
vi.mock("./direct-check", () => ({ probeAudio: probe }));
vi.mock("@/lib/storage/api", async (importOriginal) => ({ ...(await importOriginal<typeof import("@/lib/storage/api")>()), storageApi: api }));

const SECRET = "s3cr3t-".repeat(6);

const GATEWAY: LocationGateway = {
  url: "https://media.example.com",
  secret: { id: "cred1", fingerprint: "sha256:1a2b3c4d", set_at: "2026-12-01T10:00:00Z", last_used_at: null },
  previous_secret: null,
  max_streams_per_user: 0,
  worker: { location_id: "loc1", bucket: "my-music", key_prefix: "library/" },
};

function location(over: Partial<StorageLocation> = {}): StorageLocation {
  return {
    id: "loc1",
    name: "Music on R2",
    purpose: "library",
    provider: { id: "prov1", name: "Cloudflare R2", kind: "s3", flavor: "r2" },
    bucket: "my-music",
    prefix: "library/",
    base_path: null,
    mode: "read_write",
    enabled: true,
    quota_bytes: null,
    priority: 100,
    tier: "hot",
    media_types: [],
    storage_class: null,
    streaming_mode: "proxied",
    url_expiry_s: 300,
    max_concurrency: 4,
    requests_per_second: null,
    cache_policy: "default",
    fetch_for_analysis: true,
    pricing: {},
    thresholds: {},
    background_restricted: false,
    restricted_reason: null,
    health: { status: "healthy", checked_at: null, error: null, unavailable_since: null },
    capabilities: { presigned_urls: true },
    used_bytes: null,
    object_count: null,
    usage_checked_at: null,
    library_root: null,
    events: { enabled: false, configured: false },
    gateway: null,
    last_test_at: null,
    last_test_ok: true,
    created_at: "2026-12-01T09:00:00Z",
    ...over,
  };
}

function wrap(node: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(<QueryClientProvider client={client}>{node}</QueryClientProvider>);
}

beforeEach(() => {
  vi.clearAllMocks();
});

describe("cloud gateway settings", () => {
  it("sets the gateway up with its address and secret, after checking them", async () => {
    const user = userEvent.setup();
    const onSaved = vi.fn();
    api.updateLocation.mockResolvedValue(location({ gateway: GATEWAY }));
    wrap(<GatewaySettings location={location()} onSaved={onSaved} />);
    expect(screen.getByTestId("gateway-limits")).toHaveTextContent("works for anyone who has it until it expires");
    await user.type(screen.getByLabelText("Worker address"), "http://media.example.com");
    await user.type(screen.getByLabelText("Shared secret"), "short");
    await user.click(screen.getByRole("button", { name: "Set up the gateway" }));
    expect(screen.getAllByRole("alert").map((a) => a.textContent)).toEqual([expect.stringMatching(/https address/), "Use 32 to 512 characters."]);
    expect(api.updateLocation).not.toHaveBeenCalled();

    await user.clear(screen.getByLabelText("Worker address"));
    await user.type(screen.getByLabelText("Worker address"), "https://media.example.com/");
    await user.clear(screen.getByLabelText("Shared secret"));
    await user.type(screen.getByLabelText("Shared secret"), SECRET);
    await user.type(screen.getByLabelText(/Devices streaming at once/), "2");
    await user.click(screen.getByRole("button", { name: "Set up the gateway" }));
    await waitFor(() =>
      expect(api.updateLocation).toHaveBeenCalledWith("loc1", { gateway: { url: "https://media.example.com", secret: SECRET, max_streams_per_user: 2 } }),
    );
    expect(onSaved).toHaveBeenCalled();
  });

  it("never shows the secret: only its fingerprint, and keeps it unless a new one is typed", async () => {
    const user = userEvent.setup();
    api.updateLocation.mockResolvedValue(location({ gateway: { ...GATEWAY, max_streams_per_user: 4 } }));
    wrap(<GatewaySettings location={location({ gateway: GATEWAY })} onSaved={vi.fn()} />);
    const field = screen.getByLabelText(/New shared secret/);
    expect(field).toHaveValue("");
    expect(field).toHaveAttribute("type", "password");
    expect(screen.getByTestId("gateway-status")).toHaveTextContent("sha256:1a2b3c4d");
    expect(screen.getByTestId("gateway-status")).toHaveTextContent("The Worker hasn’t reported to Sonara yet.");
    expect(screen.getByTestId("gateway-worker-settings")).toHaveTextContent('SONARA_LOCATION_ID = "loc1"');
    expect(screen.getByTestId("gateway-worker-settings")).not.toHaveTextContent("SECRET");
    expect(screen.getByRole("button", { name: "Save the gateway" })).toBeDisabled();
    await user.type(screen.getByLabelText(/Devices streaming at once/), "4");
    await user.click(screen.getByRole("button", { name: "Save the gateway" }));
    await waitFor(() => expect(api.updateLocation).toHaveBeenCalledWith("loc1", { gateway: { url: "https://media.example.com", max_streams_per_user: 4 } }));
  });

  it("retires the previous secret after a rotation", async () => {
    const user = userEvent.setup();
    const rotated = { ...GATEWAY, previous_secret: { id: "cred0", fingerprint: "sha256:00ff00ff", set_at: null, last_used_at: null } };
    api.updateLocation.mockResolvedValue(location({ gateway: GATEWAY }));
    wrap(<GatewaySettings location={location({ gateway: rotated })} onSaved={vi.fn()} />);
    const previous = screen.getByTestId("gateway-previous");
    expect(previous).toHaveTextContent("sha256:00ff00ff");
    await user.click(within(previous).getByRole("button", { name: /Stop accepting the previous secret/ }));
    await waitFor(() => expect(api.updateLocation).toHaveBeenCalledWith("loc1", { gateway: { url: "https://media.example.com", retire_previous: true } }));
  });

  it("can't be removed while music streams through it", async () => {
    const user = userEvent.setup();
    const { unmount } = wrap(<GatewaySettings location={location({ gateway: GATEWAY, streaming_mode: "gateway" })} onSaved={vi.fn()} />);
    expect(screen.getByTestId("gateway-remove")).toBeDisabled();
    expect(screen.getByText(/Choose another way to stream above/)).toBeInTheDocument();
    unmount();
    api.updateLocation.mockResolvedValue(location());
    wrap(<GatewaySettings location={location({ gateway: GATEWAY })} onSaved={vi.fn()} />);
    await user.click(screen.getByTestId("gateway-remove"));
    await user.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "Remove" }));
    await waitFor(() => expect(api.updateLocation).toHaveBeenCalledWith("loc1", { gateway: null }));
  });

  it("checks playback through the gateway in this browser", async () => {
    const user = userEvent.setup();
    api.gatewayCheck.mockResolvedValue({ url: "https://media.example.com/m/v1.x.y", expires_at: "2026-12-01T10:05:00Z" });
    probe.mockResolvedValueOnce("ok").mockResolvedValueOnce("error");
    wrap(<GatewaySettings location={location({ gateway: GATEWAY })} onSaved={vi.fn()} />);
    await user.click(screen.getByTestId("gateway-check"));
    expect(await screen.findByTestId("gateway-check-result")).toHaveTextContent("ALLOWED_ORIGINS");
    expect(probe).toHaveBeenNthCalledWith(2, "https://media.example.com/m/v1.x.y", { crossOrigin: true });
  });
});
