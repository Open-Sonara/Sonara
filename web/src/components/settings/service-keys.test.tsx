import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";
import type { ServiceKeyField, ServiceKeyService, ServiceKeys as ServiceKeysData } from "@/lib/api/types";
import { ServiceKeys } from "./service-keys";

const auth = vi.hoisted(() => ({ permissions: ["system.manage"] as string[] }));
const api = vi.hoisted(() => ({ get: vi.fn(), save: vi.fn() }));
const toasts = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }));

vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions: auth.permissions }) }));
vi.mock("sonner", () => ({ toast: toasts }));
vi.mock("@/lib/api/endpoints", () => ({ serviceKeysApi: api }));

function field(over: Partial<ServiceKeyField> & Pick<ServiceKeyField, "name" | "label">): ServiceKeyField {
  return {
    secret: false,
    required: true,
    env: `SONARA_${over.name.toUpperCase()}`,
    source: null,
    value: null,
    hint: null,
    placeholder: null,
    max_length: 200,
    error: null,
    ...over,
  };
}

const SAVED_TOKEN = "never-sent-to-the-browser";

function services(): ServiceKeyService[] {
  return [
    {
      id: "audd",
      name: "AudD",
      description: "Paid recognition.",
      url: "https://dashboard.audd.io",
      configured: true,
      fields: [field({ name: "audd_api_token", label: "API token", secret: true, source: "settings" })],
    },
    {
      id: "acrcloud",
      name: "ACRCloud",
      description: "Paid recognition, asked after AudD.",
      url: "https://console.acrcloud.com",
      configured: false,
      fields: [
        field({ name: "acrcloud_host", label: "Host", source: "settings", value: "identify-eu-west-1.acrcloud.com", placeholder: "identify-eu-west-1.acrcloud.com" }),
        field({ name: "acrcloud_access_key", label: "Access key" }),
        field({ name: "acrcloud_access_secret", label: "Access secret", secret: true }),
      ],
    },
    {
      id: "jamendo",
      name: "Jamendo",
      description: "Creative Commons music.",
      url: "https://devportal.jamendo.com",
      configured: true,
      fields: [field({ name: "jamendo_client_id", label: "Client ID", source: "environment", value: "env-client-id" })],
    },
    {
      id: "musicbrainz",
      name: "MusicBrainz",
      description: "How to reach the operator.",
      url: null,
      configured: false,
      fields: [field({ name: "musicbrainz_contact", label: "Contact", required: false })],
    },
  ];
}

function renderKeys(ids?: string[]) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <ServiceKeys ids={ids} />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  auth.permissions = ["system.manage"];
  api.get.mockResolvedValue({ services: services() } satisfies ServiceKeysData);
  api.save.mockImplementation(async () => ({ services: services() }));
});

describe("ServiceKeys", () => {
  it("shows a saved secret as Saved, with Replace and Remove, and never a value", async () => {
    const { container } = renderKeys(["audd"]);
    const block = await screen.findByTestId("service-keys-audd");
    expect(within(block).getByRole("heading", { name: "AudD" })).toBeInTheDocument();
    expect(within(block).getByText("Set up")).toBeInTheDocument();
    expect(within(block).getByRole("link", { name: /Get a key for AudD/ })).toHaveAttribute("href", "https://dashboard.audd.io");
    const token = within(block).getByRole("group", { name: "API token" });
    expect(within(token).getByTestId("service-key-saved")).toHaveTextContent("Saved");
    expect(within(token).getByRole("button", { name: "Replace AudD API token" })).toBeInTheDocument();
    expect(within(token).getByRole("button", { name: "Remove AudD API token" })).toBeInTheDocument();
    expect(container.querySelector("input")).toBeNull();
    expect(container.innerHTML).not.toContain(SAVED_TOKEN);

    // Replace opens an empty password input for a new one.
    await userEvent.setup().click(within(token).getByRole("button", { name: "Replace AudD API token" }));
    const input = within(block).getByLabelText("API token");
    expect(input).toHaveAttribute("type", "password");
    expect(input).toHaveAttribute("autocomplete", "new-password");
    expect(input).toHaveAttribute("spellcheck", "false");
    expect(input).toHaveValue("");
    expect(input).toHaveFocus();
  });

  it("shows keys from the server's environment read-only, with their value when not secret", async () => {
    renderKeys(["jamendo"]);
    const block = await screen.findByTestId("service-keys-jamendo");
    expect(within(block).getByTestId("service-key-environment")).toHaveTextContent("Set by SONARA_JAMENDO_CLIENT_ID in the server’s environment");
    expect(within(block).getByText("env-client-id")).toBeInTheDocument();
    expect(within(block).queryByRole("textbox")).toBeNull();
    expect(within(block).queryByRole("button")).toBeNull();
  });

  it("sends only the fields that changed, and is disabled until something did", async () => {
    const user = userEvent.setup();
    renderKeys(["acrcloud"]);
    const block = await screen.findByTestId("service-keys-acrcloud");
    expect(within(block).getByText("Not set up")).toBeInTheDocument();
    expect(within(block).getByLabelText("Host")).toHaveValue("identify-eu-west-1.acrcloud.com");
    expect(within(block).getByLabelText("Access secret")).toHaveAttribute("type", "password");
    const save = within(block).getByRole("button", { name: "Save ACRCloud keys" });
    expect(save).toBeDisabled();
    await user.type(within(block).getByLabelText("Access key"), " abc ");
    expect(save).toBeEnabled();
    await user.click(save);
    await waitFor(() => expect(api.save).toHaveBeenCalledTimes(1));
    expect(api.save.mock.calls[0][0]).toEqual({ acrcloud_access_key: "abc" });
    await waitFor(() => expect(toasts.success).toHaveBeenCalledWith("ACRCloud access key saved"));
  });

  it("puts the server's 422 errors on their fields, and doesn't repeat them in the toast", async () => {
    api.save.mockRejectedValueOnce(
      new ApiError({
        status: 422,
        code: "validation_error",
        message: "values.acrcloud_host: a host name like identify-eu-west-1.acrcloud.com",
        details: { fields: { "values.acrcloud_host": ["a host name like identify-eu-west-1.acrcloud.com"] } },
      }),
    );
    const user = userEvent.setup();
    renderKeys(["acrcloud"]);
    const block = await screen.findByTestId("service-keys-acrcloud");
    const host = within(block).getByLabelText("Host");
    await user.clear(host);
    await user.type(host, "example.com");
    await user.click(within(block).getByRole("button", { name: "Save ACRCloud keys" }));
    expect(await within(block).findByRole("alert")).toHaveTextContent("A host name like identify-eu-west-1.acrcloud.com");
    expect(host).toHaveAttribute("aria-invalid", "true");
    expect(api.save.mock.calls[0][0]).toEqual({ acrcloud_host: "example.com" });
    expect(toasts.error).toHaveBeenCalledWith("Check the highlighted fields.");
    // Typing again clears it.
    await user.type(host, "x");
    expect(within(block).queryByRole("alert")).toBeNull();
  });

  it("removes a saved secret after confirming, by sending null", async () => {
    const user = userEvent.setup();
    renderKeys(["audd"]);
    const block = await screen.findByTestId("service-keys-audd");
    await user.click(within(block).getByRole("button", { name: "Remove AudD API token" }));
    const dialog = await screen.findByRole("alertdialog");
    expect(dialog).toHaveTextContent("Remove the AudD API token?");
    expect(api.save).not.toHaveBeenCalled();
    await user.click(within(dialog).getByRole("button", { name: "Remove" }));
    await waitFor(() => expect(api.save).toHaveBeenCalledWith({ audd_api_token: null }));
    await waitFor(() => expect(toasts.success).toHaveBeenCalledWith("AudD API token removed"));
  });

  it("calls keys nobody requires optional", async () => {
    renderKeys(["musicbrainz"]);
    const block = await screen.findByTestId("service-keys-musicbrainz");
    expect(within(block).getByText("Optional")).toBeInTheDocument();
    expect(within(block).queryByRole("link")).toBeNull();
    expect(within(block).getByText("SONARA_MUSICBRAINZ_CONTACT")).toBeInTheDocument();
  });

  it("says what the server reports about a service beyond its keys (Last.fm Pro), and nothing when all is well", async () => {
    const notice = "Last.fm now requires the API key’s owner to have Last.fm Pro for tag lookups (since 1 December 2026).";
    const lastfm: ServiceKeyService = {
      id: "lastfm",
      name: "Last.fm",
      description: "Last.fm tags fill in genres.",
      url: "https://www.last.fm/api/account/create",
      configured: true,
      fields: [field({ name: "lastfm_api_key", label: "API key", secret: true, source: "settings" })],
      notice,
    };
    api.get.mockResolvedValue({ services: [lastfm, ...services()] } satisfies ServiceKeysData);
    renderKeys(["lastfm", "audd"]);
    const block = await screen.findByTestId("service-keys-lastfm");
    expect(within(block).getByTestId("service-key-notice")).toHaveTextContent(notice);
    // The key itself is fine: still saved, with Replace and Remove.
    expect(within(block).getByTestId("service-key-saved")).toHaveTextContent("Saved");
    expect(within(screen.getByTestId("service-keys-audd")).queryByTestId("service-key-notice")).toBeNull();
  });

  it("renders nothing, and asks for nothing, without system.manage", () => {
    auth.permissions = ["metadata.edit"];
    const { container } = renderKeys();
    expect(container).toBeEmptyDOMElement();
    expect(api.get).not.toHaveBeenCalled();
  });
});
