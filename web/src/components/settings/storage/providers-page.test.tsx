import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { Credential, Provider } from "@/lib/storage/types";
import { ProviderDetailPage, credentialIdentity } from "./providers-page";

const api = vi.hoisted(() => ({
  flavors: vi.fn(),
  provider: vi.fn(),
  providers: vi.fn(),
  addCredential: vi.fn(),
  testCredential: vi.fn(),
  activateCredential: vi.fn(),
  deleteCredential: vi.fn(),
  updateProvider: vi.fn(),
  deleteProvider: vi.fn(),
}));
const toasts = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }));

vi.mock("sonner", () => ({ toast: toasts }));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn() }) }));
vi.mock("@/lib/storage/api", async (importOriginal) => ({ ...(await importOriginal<typeof import("@/lib/storage/api")>()), storageApi: api }));

function credential(over: Partial<Credential> & Pick<Credential, "id" | "state">): Credential {
  return { label: "", kind: "static", key_hint: "…7QX2", reference: {}, created_at: "2026-11-01T00:00:00Z", activated_at: null, last_used_at: null, ...over };
}

function provider(credentials: Credential[]): Provider {
  return {
    id: "p1",
    name: "Backblaze",
    kind: "s3",
    flavor: "b2",
    builtin: false,
    endpoint_url: "https://s3.eu-central-003.backblazeb2.com",
    region: "eu-central-003",
    addressing_style: "auto",
    allow_private_network: false,
    has_ca_certificate: false,
    connect_timeout_s: 5,
    read_timeout_s: 30,
    max_attempts: 3,
    options: {},
    credential: credentials.find((c) => c.state === "active") ?? null,
    credentials,
    locations: 1,
    last_test_at: null,
    last_test_ok: null,
    created_at: "2026-11-01T00:00:00Z",
  };
}

function renderPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <ProviderDetailPage id="p1" />
    </QueryClientProvider>,
  );
}

describe("provider credentials", () => {
  beforeEach(() => {
    for (const fn of Object.values(api)) fn.mockReset();
    api.flavors.mockResolvedValue({ items: [] });
  });

  it("identifies credentials by key hint or names, never values", () => {
    expect(credentialIdentity({ kind: "static", key_hint: "…7QX2", reference: {} })).toBe("…7QX2");
    expect(credentialIdentity({ kind: "env", key_hint: null, reference: { access_key_env: "B2_KEY", secret_env: "B2_SECRET" } })).toBe("B2_KEY, B2_SECRET");
    expect(credentialIdentity({ kind: "file", key_hint: null, reference: { access_key_file: "/run/secrets/a", secret_file: "/run/secrets/b" } })).toBe("/run/secrets/a, /run/secrets/b");
  });

  it("rotates: add a credential, test it, then activate it; retired ones can be deleted", async () => {
    const user = userEvent.setup();
    const active = credential({ id: "c1", state: "active", label: "Old key", activated_at: "2026-11-01T00:00:00Z" });
    const pending = credential({ id: "c2", state: "pending", label: "New key", key_hint: "…9ZZ1" });
    api.provider.mockResolvedValue(provider([active]));
    api.addCredential.mockImplementation(async () => {
      api.provider.mockResolvedValue(provider([active, pending]));
      return pending;
    });
    api.testCredential.mockResolvedValue({ ok: true, latency_ms: 300, steps: [{ key: "auth", label: "Sign in", ok: true, skipped: false, detail: null, duration_ms: 300 }], capabilities: {}, problems: [], warnings: [] });
    api.activateCredential.mockResolvedValue(provider([{ ...active, state: "retired", retired_at: "2026-11-30T00:00:00Z" } as Credential, { ...pending, state: "active" }]));
    renderPage();

    const section = await screen.findByRole("region", { name: "Credentials" });
    expect(within(section).getByTestId("credential-hint")).toHaveTextContent("…7QX2");

    await user.click(within(section).getByTestId("credential-add"));
    const dialog = await screen.findByRole("dialog");
    await user.type(within(dialog).getByLabelText(/Label/), "New key");
    await user.type(within(dialog).getByLabelText("Access key ID"), "AKIANEW9ZZ1");
    await user.type(within(dialog).getByLabelText("Secret access key"), "brand-new-secret");
    await user.click(within(dialog).getByTestId("credential-add-submit"));
    await waitFor(() => expect(api.addCredential).toHaveBeenCalledWith("p1", { kind: "static", access_key_id: "AKIANEW9ZZ1", secret_access_key: "brand-new-secret", label: "New key" }));

    const pendingRow = (await within(section).findAllByTestId("credential")).find((r) => r.getAttribute("data-state") === "pending");
    expect(pendingRow).toBeDefined();
    const row = pendingRow as HTMLElement;
    expect(within(row).getByTestId("credential-activate")).toBeDisabled();
    expect(within(row).getByText(/Test it first/)).toBeInTheDocument();
    await user.click(within(row).getByRole("button", { name: /^Test/ }));
    expect(await within(row).findByTestId("credential-test-report")).toHaveAttribute("data-ok", "true");
    expect(within(row).getByTestId("credential-activate")).toBeEnabled();
    await user.click(within(row).getByTestId("credential-activate"));
    const confirm = await screen.findByRole("alertdialog");
    await user.click(within(confirm).getByRole("button", { name: "Activate" }));
    await waitFor(() => expect(api.activateCredential).toHaveBeenCalledWith("p1", "c2"));
    // The retired credential can be deleted now; the active one can't.
    const retired = (await within(section).findAllByTestId("credential")).find((r) => r.getAttribute("data-state") === "retired") as HTMLElement;
    expect(within(retired).getByRole("button", { name: /Delete/ })).toBeInTheDocument();
    const nowActive = within(section).getAllByTestId("credential").find((r) => r.getAttribute("data-state") === "active") as HTMLElement;
    expect(within(nowActive).queryByRole("button", { name: /Delete/ })).not.toBeInTheDocument();
    expect(document.body.innerHTML).not.toContain("brand-new-secret");
  });

  it("keeps the built-in provider read-only", async () => {
    api.provider.mockResolvedValue({ ...provider([]), id: "builtin", name: "This server", kind: "local", flavor: "disk", builtin: true });
    renderPage();
    expect(await screen.findByTestId("provider-builtin")).toHaveTextContent("can’t be changed or deleted");
    expect(screen.queryByTestId("provider-delete")).not.toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Credentials" })).not.toBeInTheDocument();
  });
});
