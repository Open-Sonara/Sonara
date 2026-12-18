import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";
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
  pricingPresets: vi.fn(),
}));
const toasts = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }));

beforeAll(() => {
  // Radix Select uses pointer capture and scrolling, which jsdom lacks.
  Element.prototype.hasPointerCapture ??= () => false;
  Element.prototype.releasePointerCapture ??= () => undefined;
  Element.prototype.scrollIntoView ??= () => undefined;
});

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
    api.pricingPresets.mockResolvedValue({ items: [], notice: "" });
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

describe("provider prices", () => {
  const PRESET = {
    key: "b2",
    label: "Backblaze B2",
    flavors: ["b2"],
    as_of: "2025-06-01",
    url: "https://www.backblaze.com/cloud-storage/pricing",
    notes: ["Downloads are free up to three times the average data stored per month."],
    notice: "Providers change prices and add conditions Sonara doesn't model, so check your provider's current prices.",
    pricing: { currency: "USD", per_gb_month: 0.006, per_gb_egress: 0.01, per_1k_list: 0.004, per_1k_read: 0.0004, free_egress_multiple_of_stored: 3 },
  };

  beforeEach(() => {
    for (const fn of Object.values(api)) fn.mockReset();
    api.flavors.mockResolvedValue({ items: [] });
    api.pricingPresets.mockResolvedValue({ items: [PRESET], notice: PRESET.notice });
  });

  it("starts from a dated price list, labelled to check the provider's current prices, and saves the profile", async () => {
    const user = userEvent.setup();
    api.provider.mockResolvedValue({ ...provider([]), pricing: {} });
    api.updateProvider.mockImplementation(async (_id: string, body: { pricing: Record<string, unknown> }) => ({ ...provider([]), pricing: body.pricing }));
    renderPage();
    const editor = await screen.findByTestId("pricing-editor");
    await user.click(within(editor).getByRole("combobox", { name: /published prices/ }));
    await user.click(await screen.findByRole("option", { name: "Backblaze B2 (2025-06-01)" }));
    await user.click(within(editor).getByTestId("pricing-apply-preset"));
    const notice = await within(editor).findByTestId("pricing-preset-notice");
    expect(notice).toHaveTextContent("as published on 2025-06-01");
    expect(notice).toHaveTextContent("check your provider's current prices");
    expect(within(notice).getByRole("link", { name: "The provider’s price list" })).toHaveAttribute("href", PRESET.url);
    expect(within(editor).getByLabelText("Downloads per GiB (optional)")).toHaveValue("0.01");
    await user.click(within(editor).getByTestId("pricing-save"));
    await waitFor(() => expect(api.updateProvider).toHaveBeenCalled());
    const body = api.updateProvider.mock.calls[0][1] as { pricing: Record<string, unknown> };
    expect(body.pricing).toMatchObject({ currency: "USD", source: "preset", preset: "b2", preset_as_of: "2025-06-01", per_gb_egress: 0.01, free_egress_multiple_of_stored: 3 });
  });

  it("asks for a currency, and a price edited by hand makes the profile manual", async () => {
    const user = userEvent.setup();
    api.provider.mockResolvedValue({ ...provider([]), pricing: { source: "preset", preset: "b2", preset_as_of: "2025-06-01", currency: "USD", per_1k_class_a: 0.005 } });
    api.updateProvider.mockImplementation(async (_id: string, body: { pricing: Record<string, unknown> }) => ({ ...provider([]), pricing: body.pricing }));
    renderPage();
    const editor = await screen.findByTestId("pricing-editor");
    // the older class A price fills in both write and list
    expect(within(editor).getByLabelText("1,000 list requests (optional)")).toHaveValue("0.005");
    const currency = within(editor).getByLabelText("Currency");
    await user.clear(currency);
    await user.click(within(editor).getByTestId("pricing-save"));
    expect(await within(editor).findByText("Choose the currency of these prices.")).toBeInTheDocument();
    expect(api.updateProvider).not.toHaveBeenCalled();
    await user.type(currency, "eur");
    await user.clear(within(editor).getByLabelText("Storage per GiB-month (optional)"));
    await user.type(within(editor).getByLabelText("Storage per GiB-month (optional)"), "0.02");
    await user.click(within(editor).getByTestId("pricing-save"));
    await waitFor(() => expect(api.updateProvider).toHaveBeenCalled());
    const body = api.updateProvider.mock.calls[0][1] as { pricing: Record<string, unknown> };
    expect(body.pricing).toMatchObject({ currency: "EUR", source: "manual", per_gb_month: 0.02, per_1k_write: 0.005, per_1k_list: 0.005 });
    expect(body.pricing).not.toHaveProperty("preset");
    expect(body.pricing).not.toHaveProperty("per_1k_class_a");
  });

  it("says since when changed prices apply, keeps showing the earlier ones, and puts a wrong formula's message on it", async () => {
    const user = userEvent.setup();
    api.pricingPresets.mockResolvedValue({
      items: [],
      notice: "",
      formula: { variables: [{ key: "stored_gb", label: "GB-months stored" }], functions: [{ key: "max", label: "The largest of its values" }], max_length: 500 },
    });
    api.provider.mockResolvedValue({
      ...provider([]),
      pricing: { currency: "USD", unit: "gb", per_gb_month: 0.03, valid_from: "2026-11-20", history: [{ currency: "USD", per_gb_month: 0.01 }] },
    });
    api.updateProvider.mockRejectedValueOnce(
      new ApiError({ status: 422, code: "validation_error", message: "Check the fields.", details: { fields: { "pricing.formula": ["Character 1: stored isn't known."] } } }),
    );
    api.updateProvider.mockImplementationOnce(async (_id: string, body: { pricing: Record<string, unknown> }) => ({ ...provider([]), pricing: body.pricing }));
    renderPage();
    const editor = await screen.findByTestId("pricing-editor");
    expect(within(editor).getByTestId("pricing-earlier")).toHaveTextContent("Until Nov 19, 2026: Storage per GiB-month $0.01");
    expect(await within(editor).findByText("stored_gb")).toBeInTheDocument();
    const formula = within(editor).getByLabelText("Formula");
    await user.type(formula, "stored * 2");
    await user.click(within(editor).getByRole("combobox", { name: "These prices apply" }));
    await user.click(await screen.findByRole("option", { name: "From another day" }));
    await user.click(within(editor).getByTestId("pricing-save"));
    expect(await within(editor).findByText("Choose the first day these prices apply.")).toBeInTheDocument();
    expect(api.updateProvider).not.toHaveBeenCalled();
    await user.type(within(editor).getByLabelText("First day"), "2026-11-01");
    await user.click(within(editor).getByTestId("pricing-save"));
    expect(await within(editor).findByText("Character 1: stored isn't known.")).toBeInTheDocument();
    expect(formula).toHaveAttribute("aria-invalid", "true");
    await user.clear(formula);
    await user.type(formula, "stored_gb * 2");
    expect(within(editor).queryByText("Character 1: stored isn't known.")).not.toBeInTheDocument();
    await user.click(within(editor).getByTestId("pricing-save"));
    await waitFor(() => expect(api.updateProvider).toHaveBeenCalledTimes(2));
    const body = api.updateProvider.mock.calls[1][1] as { pricing: Record<string, unknown> };
    expect(body.pricing).toEqual({ currency: "USD", source: "manual", unit: "gb", per_gb_month: 0.03, formula: "stored_gb * 2", valid_from: "2026-11-01" });
  });
});
