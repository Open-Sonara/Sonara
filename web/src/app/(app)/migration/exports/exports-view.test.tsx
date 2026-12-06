import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";
import type { ExportView } from "@/lib/migration/portable";
import { ExportsView } from "./exports-view";

const api = vi.hoisted(() => ({
  exports: vi.fn(),
  createExport: vi.fn(),
  createBundle: vi.fn(),
  deleteExport: vi.fn(),
  instance: vi.fn(),
}));
const listUsers = vi.hoisted(() => vi.fn());
let permissions: string[] = ["migration.use"];

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions }) }));
vi.mock("@/lib/migration/portable", async (original) => {
  const actual = await original<typeof import("@/lib/migration/portable")>();
  return { ...actual, portableApi: api };
});
vi.mock("@/lib/api/endpoints", async (original) => {
  const actual = await original<typeof import("@/lib/api/endpoints")>();
  return { ...actual, usersApi: { ...actual.usersApi, list: (q: unknown) => listUsers(q) } };
});

beforeAll(() => {
  Element.prototype.hasPointerCapture ??= () => false;
  Element.prototype.releasePointerCapture ??= () => undefined;
  Element.prototype.scrollIntoView ??= () => undefined;
});

const ID = "0193a2b4-0000-7000-8000-000000000001";

function exported(over: Partial<ExportView> = {}): ExportView {
  return {
    id: ID, owner_id: "me", job_id: ID, scope: "personal", format: "bundle", categories: ["playlists", "history"], options: {}, state: "ready",
    filename: "sonara-2026-12-06.sonara-migration.zip", size_bytes: 4096, sha256: "a".repeat(64), counts: { playlists: 4, history: 120 }, error: null,
    created_at: "2026-12-06T10:00:00Z", finished_at: "2026-12-06T10:01:00Z", expires_at: "2026-12-13T10:01:00Z", downloadable: true, ...over,
  };
}

function wrap(children: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(<QueryClientProvider client={client}>{children}</QueryClientProvider>);
}

beforeEach(() => {
  permissions = ["migration.use"];
  for (const fn of Object.values(api)) fn.mockReset();
  api.exports.mockResolvedValue({ items: [] });
  api.createBundle.mockResolvedValue({ id: ID });
  api.createExport.mockResolvedValue(exported({ state: "queued", downloadable: false }));
  api.deleteExport.mockResolvedValue(undefined);
  api.instance.mockResolvedValue({ instance_id: "inst-7f3a", sonara_version: "1.10.0", bundle_format: "sonara-migration-bundle", bundle_format_version: 1, bundle_suffix: ".sonara-migration.zip" });
  listUsers.mockReset().mockResolvedValue({ items: [], next_cursor: null });
});

describe("the Exports page", () => {
  it("exports your own data as a bundle by default", async () => {
    wrap(<ExportsView />);
    expect(screen.queryByRole("radio", { name: "This server" })).toBeNull();
    expect(screen.getByRole("radio", { name: "Sonara migration bundle" })).toBeChecked();
    const start = screen.getByRole("button", { name: "Start export" });
    expect(start).toBeDisabled();
    await userEvent.click(screen.getByRole("checkbox", { name: "Playlists" }));
    await userEvent.click(screen.getByRole("checkbox", { name: "Automations" }));
    await userEvent.click(start);
    await waitFor(() => expect(api.createBundle).toHaveBeenCalledWith({ scope: "personal", categories: ["playlists", "automation"] }));
    expect(api.createExport).not.toHaveBeenCalled();
    expect(await screen.findByText("No exports yet")).toBeInTheDocument();
  });

  it("offers only what a format can hold, and asks where files are for playlists", async () => {
    wrap(<ExportsView />);
    await userEvent.click(screen.getByRole("checkbox", { name: "Favorites" }));
    await userEvent.click(screen.getByRole("radio", { name: "M3U8 playlists" }));
    expect(screen.queryByRole("checkbox", { name: "Favorites" })).toBeNull();
    expect(screen.getByRole("checkbox", { name: "Playlists" })).not.toBeChecked();
    expect(screen.getByText("Where files are")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("checkbox", { name: "Playlists" }));
    await userEvent.click(screen.getByRole("button", { name: "Start export" }));
    await waitFor(() => expect(api.createExport).toHaveBeenCalledWith({ scope: "personal", format: "m3u8", categories: ["playlists"], options: undefined }));
  });

  it("lists exports with their downloads, and deletes after confirming", async () => {
    api.exports.mockResolvedValue({
      items: [exported(), exported({ id: "0193a2b4-0000-7000-8000-000000000002", format: "csv", state: "failed", downloadable: false, error: "The disk is full." })],
    });
    wrap(<ExportsView />);
    const rows = await screen.findAllByTestId("migration-export");
    expect(rows).toHaveLength(2);
    expect(within(rows[0]).getByText("Ready")).toBeInTheDocument();
    expect(within(rows[0]).getByRole("link", { name: /Download/ })).toHaveAttribute("href", `/api/v1/migration/exports/${ID}/download`);
    expect(within(rows[1]).getByText("The disk is full.")).toBeInTheDocument();
    expect(within(rows[1]).queryByRole("link")).toBeNull();
    await userEvent.click(within(rows[0]).getByRole("button", { name: /Delete/ }));
    const dialog = await screen.findByRole("alertdialog");
    await userEvent.click(within(dialog).getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(api.deleteExport).toHaveBeenCalledWith(ID));
  });

  it("doesn't show the server id to people who don't manage migrations", async () => {
    wrap(<ExportsView />);
    await screen.findByText("No exports yet");
    expect(api.instance).not.toHaveBeenCalled();
    expect(screen.queryByTestId("migration-instance-id")).toBeNull();
  });
});

describe("for administrators", () => {
  beforeEach(() => {
    permissions = ["migration.use", "migration.manage", "users.manage"];
  });

  it("shows this server's id and exports server data", async () => {
    listUsers.mockResolvedValue({ items: [{ id: "u1", username: "ada", display_name: "Ada", is_active: true }], next_cursor: null });
    wrap(<ExportsView />);
    expect(await screen.findByTestId("migration-instance-id")).toHaveTextContent("inst-7f3a");
    await userEvent.click(screen.getByRole("radio", { name: "This server" }));
    await userEvent.click(screen.getByRole("checkbox", { name: "Recordings, artists and albums" }));
    await userEvent.click(screen.getByRole("radio", { name: "Accounts I choose" }));
    expect(screen.getByRole("button", { name: "Start export" })).toBeDisabled();
    await userEvent.click(await screen.findByRole("checkbox", { name: "Ada" }));
    await userEvent.click(screen.getByRole("button", { name: "Start export" }));
    await waitFor(() => expect(api.createBundle).toHaveBeenCalledWith({ scope: "server", categories: ["library"], options: { users: ["u1"] } }));
  });

  it("can list everyone's exports", async () => {
    api.exports.mockResolvedValue({ items: [exported({ owner_id: "someone" })] });
    wrap(<ExportsView />);
    await userEvent.click(screen.getByRole("switch", { name: "Show everyone’s exports" }));
    await waitFor(() => expect(api.exports).toHaveBeenLastCalledWith(true));
    expect(await screen.findByText("Someone else’s")).toBeInTheDocument();
  });

  it("leaves the server id out while the server doesn't offer it", async () => {
    api.instance.mockRejectedValue(new ApiError({ status: 404, code: "not_found", message: "Not found." }));
    wrap(<ExportsView />);
    await waitFor(() => expect(api.instance).toHaveBeenCalled());
    await screen.findByText("No exports yet");
    expect(screen.queryByText("This server", { selector: "h2" })).toBeNull();
    expect(screen.queryByRole("alert")).toBeNull();
  });
});
