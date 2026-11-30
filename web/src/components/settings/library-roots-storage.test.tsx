import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { LibraryRoot } from "@/lib/api/types";
import { LibraryRootsManager } from "./library-roots-manager";

const auth = vi.hoisted(() => ({ permissions: ["library.manage", "library.scan", "storage.manage"] as string[] }));
const library = vi.hoisted(() => ({ roots: vi.fn() }));
const storage = vi.hoisted(() => ({ locations: vi.fn(), addLibraryRoot: vi.fn() }));

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/lib/auth/auth-provider", () => ({ useAuth: () => ({ user: { id: "me", permissions: auth.permissions } }) }));
vi.mock("@/components/library/scan-controls", () => ({ useStartScan: () => ({ mutate: vi.fn() }) }));
vi.mock("@/lib/api/endpoints", async (importOriginal) => ({ ...(await importOriginal<typeof import("@/lib/api/endpoints")>()), libraryApi: library }));
vi.mock("@/lib/storage/api", async (importOriginal) => ({ ...(await importOriginal<typeof import("@/lib/storage/api")>()), storageApi: storage }));

const health = { exists: true, readable: true, writable: false, free_bytes: null, total_bytes: null };

function root(over: Partial<LibraryRoot>): LibraryRoot {
  return {
    id: "r1",
    name: "Main",
    path: "/data/music",
    read_only: true,
    managed: false,
    enabled: true,
    excluded_patterns: [],
    created_at: "2026-11-01T00:00:00Z",
    updated_at: "2026-11-01T00:00:00Z",
    last_scan_started_at: null,
    last_scan_completed_at: null,
    health,
    ...over,
  };
}

function renderManager() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <LibraryRootsManager />
    </QueryClientProvider>,
  );
}

describe("library folders on storage locations", () => {
  beforeEach(() => {
    library.roots.mockReset();
    storage.locations.mockReset();
    auth.permissions = ["library.manage", "library.scan", "storage.manage"];
  });

  it("shows where each folder is stored; a remote folder shows its location instead of a path", async () => {
    library.roots.mockResolvedValue({
      items: [
        root({ storage: { location_id: "l1", kind: "local", flavor: "disk", location_name: "Main", health_status: "healthy", remote: false } }),
        root({
          id: "r2",
          name: "Cloud",
          path: "storage://l2",
          health: { ...health, exists: false, readable: false },
          storage: { location_id: "l2", kind: "s3", flavor: "r2", location_name: "Music on R2", health_status: "unavailable", remote: true },
        }),
      ],
    });
    renderManager();
    const list = await screen.findByRole("list", { name: "Library folders" });
    const [local, remote] = within(list).getAllByRole("listitem");
    expect(within(local).getByText("/data/music")).toBeInTheDocument();
    expect(within(local).getByTestId("root-storage")).toHaveTextContent("On this server");
    expect(within(remote).queryByText("storage://l2")).not.toBeInTheDocument();
    expect(within(remote).getByTestId("root-storage")).toHaveTextContent("Remote · Cloudflare R2");
    expect(within(remote).getByTestId("root-storage")).toHaveTextContent("Unavailable");
    expect(within(remote).getByRole("link", { name: "Music on R2" })).toHaveAttribute("href", "/settings/storage/locations/l2");
    // No "folder doesn't exist" for a folder that isn't on this server.
    expect(within(remote).queryByText(/doesn’t exist/)).not.toBeInTheDocument();
  });

  it("offers a storage location when adding a library, and links to add one when none is free", async () => {
    const user = userEvent.setup();
    library.roots.mockResolvedValue({ items: [root({})] });
    storage.locations.mockResolvedValue({ items: [{ id: "l1", name: "Main", enabled: true, library_root: { id: "r1", name: "Main" } }, { id: "l3", name: "Off", enabled: false, library_root: null }] });
    renderManager();
    await user.click(await screen.findByRole("button", { name: /Add another folder/ }));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByRole("heading", { name: "Add a library" })).toBeInTheDocument();
    await user.click(within(dialog).getByRole("radio", { name: /A storage location/ }));
    const empty = await within(dialog).findByTestId("no-free-locations");
    expect(empty).toHaveTextContent("Enable a location");
    expect(within(empty).getByRole("link", { name: /Add a storage location/ })).toHaveAttribute("href", "/settings/storage/locations/new");
  });

  it("keeps today's dialog for people who don't manage storage", async () => {
    const user = userEvent.setup();
    auth.permissions = ["library.manage"];
    library.roots.mockResolvedValue({ items: [root({})] });
    renderManager();
    await user.click(await screen.findByRole("button", { name: /Add another folder/ }));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByRole("heading", { name: "Add a library folder" })).toBeInTheDocument();
    expect(within(dialog).queryByRole("radio", { name: /A storage location/ })).not.toBeInTheDocument();
    expect(storage.locations).not.toHaveBeenCalled();
  });
});
