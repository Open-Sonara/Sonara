import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { DirectorySetting, DirectorySettings } from "@/lib/modules/directory-settings";
import { addressProblem, bodyOf, summaryOf } from "@/lib/modules/directory-settings";
import { DirectorySettingsSection } from "./directory-settings";

const api = vi.hoisted(() => ({ get: vi.fn(), save: vi.fn(), reset: vi.fn() }));
const toasts = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }));
vi.mock("sonner", () => ({ toast: toasts }));
vi.mock("@/lib/modules/directory-settings", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/modules/directory-settings")>()),
  directorySettingsApi: api,
}));

const PROJECT = { url: "https://raw.githubusercontent.com/Open-Sonara/Sonara-Registry/main/registry.json", public_key: "On9oem6eztY1RJrXERwLe7Vvu5dPBvmMs+63A0OsP9g=", official_public_key: "On9oem6eztY1RJrXERwLe7Vvu5dPBvmMs+63A0OsP9g=" };

function setting(over: Partial<DirectorySetting>): DirectorySetting {
  const kind = over.kind ?? "registry";
  const names = { registry: ["REGISTRY_URL", "REGISTRY_PUBLIC_KEY"], official: ["OFFICIAL_MODULES_URL", "OFFICIAL_MODULES_PUBLIC_KEY"], community: ["COMMUNITY_MODULES_URL", "COMMUNITY_MODULES_PUBLIC_KEY"] }[kind];
  return {
    kind,
    title: { registry: "Sonara registry", official: "Official directory", community: "Community directory" }[kind],
    source: "environment",
    url: null,
    public_key: null,
    ...(kind === "registry" ? { official_public_key: null } : {}),
    environment: { url: null, public_key: null },
    env: { url: `SONARA_${names[0]}`, public_key: `SONARA_${names[1]}`, ...(kind === "registry" ? { official_public_key: "SONARA_OFFICIAL_PUBLIC_KEY" } : {}) },
    problems: {},
    ...over,
  };
}

function listing(...directories: DirectorySetting[]): DirectorySettings {
  return { directories, project_registry: PROJECT };
}

function wrap(children: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{children}</QueryClientProvider>);
}

beforeEach(() => {
  for (const fn of Object.values(api)) fn.mockReset();
});

describe("directory settings", () => {
  it("fills in the Sonara registry and saves it here, replacing the environment", async () => {
    const user = userEvent.setup();
    api.get.mockResolvedValue(listing(setting({ kind: "registry", environment: { url: "https://env.example.org/registry.json" }, url: "https://env.example.org/registry.json" }), setting({ kind: "official" }), setting({ kind: "community" })));
    api.save.mockResolvedValue(listing(setting({ kind: "registry", source: "settings", url: PROJECT.url, public_key: PROJECT.public_key, official_public_key: PROJECT.official_public_key, environment: { url: "https://env.example.org/registry.json" } }), setting({ kind: "official" }), setting({ kind: "community" })));
    wrap(<DirectorySettingsSection />);
    const row = await screen.findByTestId("directory-setting-registry");
    expect(row).toHaveTextContent("Server’s environment");
    expect(row).toHaveTextContent("From SONARA_REGISTRY_URL and its keys.");
    expect(within(row).getByTestId("directory-summary")).toHaveTextContent("https://env.example.org/registry.json (not signed)");
    expect(screen.getByTestId("directory-setting-community")).toHaveTextContent("SONARA_COMMUNITY_MODULES_URL (not set)");

    await user.click(within(row).getByRole("button", { name: "Set here" }));
    await user.click(within(row).getByRole("button", { name: "Fill in the Sonara registry" }));
    expect(within(row).getByLabelText("Address")).toHaveValue(PROJECT.url);
    await user.click(within(row).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(api.save).toHaveBeenCalledWith("registry", { url: PROJECT.url, public_key: PROJECT.public_key, official_public_key: PROJECT.official_public_key }));
    expect(await within(screen.getByTestId("directory-setting-registry")).findByText("Set here")).toBeInTheDocument();
    expect(screen.getByTestId("directory-setting-registry")).toHaveTextContent("Replaces SONARA_REGISTRY_URL (https://env.example.org/registry.json) and its keys.");
    expect(screen.getByTestId("directory-setting-registry")).toHaveTextContent("official entries recognized");
  });

  it("checks the address before saving, shows the server's answer per field, and goes back to the environment", async () => {
    const user = userEvent.setup();
    const { ApiError } = await import("@/lib/api/errors");
    const set = setting({ kind: "community", source: "settings", url: "https://community.example.org/registry.json" });
    api.get.mockResolvedValue(listing(setting({ kind: "registry" }), setting({ kind: "official" }), set));
    api.save.mockRejectedValue(new ApiError({ status: 422, code: "validation_failed", message: "Invalid", details: { fields: { public_key: ["not an Ed25519 public key (ValueError): base64 of the 32 raw bytes, or a PEM block"] } } }));
    api.reset.mockResolvedValue(listing(setting({ kind: "registry" }), setting({ kind: "official" }), setting({ kind: "community" })));
    wrap(<DirectorySettingsSection />);
    const row = await screen.findByTestId("directory-setting-community");
    await user.click(within(row).getByRole("button", { name: "Change" }));
    const address = within(row).getByLabelText("Address");
    await user.clear(address);
    await user.type(address, "ftp://community.example.org/registry.json");
    await user.click(within(row).getByRole("button", { name: "Save" }));
    expect(within(row).getByRole("alert")).toHaveTextContent("must start with https://");
    expect(api.save).not.toHaveBeenCalled();

    await user.clear(address);
    await user.type(address, "https://community.example.org/registry.json");
    await user.type(within(row).getByLabelText("Signing key"), "nope");
    await user.click(within(row).getByRole("button", { name: "Save" }));
    expect(await within(row).findByRole("alert")).toHaveTextContent("not an Ed25519 public key");
    await user.click(within(row).getByRole("button", { name: "Cancel" }));

    await user.click(within(row).getByRole("button", { name: "Use the server’s setting" }));
    await waitFor(() => expect(api.reset).toHaveBeenCalledWith("community"));
    expect(await within(screen.getByTestId("directory-setting-community")).findByText("Server’s environment")).toBeInTheDocument();
  });
});

describe("directory setting helpers", () => {
  it("sends every field of the directory, trimmed", () => {
    expect(bodyOf("official", { url: " https://x.example.org/registry.json ", official_public_key: "ignored" })).toEqual({ url: "https://x.example.org/registry.json", public_key: "" });
    expect(Object.keys(bodyOf("registry", {}))).toEqual(["url", "public_key", "official_public_key"]);
  });

  it("checks addresses and summarizes what a directory uses", () => {
    expect(addressProblem("")).toBeNull();
    expect(addressProblem("https://x.example.org/registry.json")).toBeNull();
    expect(addressProblem("x.example.org")).toContain("like https://");
    expect(addressProblem("https://me:pw@x.example.org/r.json")).toContain("user name and password");
    expect(summaryOf(setting({ url: null }))).toBe("Off");
    expect(summaryOf(setting({ url: "https://x.example.org/r.json", public_key: "k" }))).toBe("https://x.example.org/r.json (signed)");
  });
});
