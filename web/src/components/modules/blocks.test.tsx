import { render, screen, waitFor, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";
import { ModuleBlocks, ModuleSource } from "./blocks";

const byIds = vi.fn();
const ui = vi.fn();

vi.mock("@/lib/api/endpoints", () => ({
  tracksApi: { byIds: (...a: unknown[]) => byIds(...a) },
  modulesApi: { ui: (...a: unknown[]) => ui(...a), action: vi.fn() },
}));
vi.mock("next/link", () => ({ default: ({ href, children, ...rest }: { href: string; children: ReactNode }) => <a href={href} data-internal="true" {...rest}>{children}</a> }));
vi.mock("@/components/library/track-list", () => ({
  TrackList: ({ tracks, label }: { tracks: { id: string; title: string }[]; label: string }) => (
    <ul aria-label={label}>
      {tracks.map((t) => (
        <li key={t.id}>{t.title}</li>
      ))}
    </ul>
  ),
}));
vi.mock("@/lib/library/play", () => ({ playTracks: vi.fn() }));
const requestModuleAction = vi.fn();
vi.mock("./action-store", () => ({ requestModuleAction: (...a: unknown[]) => requestModuleAction(...a) }));
vi.mock("./use-extensions", () => ({
  useModuleItems: (group: string) =>
    group === "page_actions" ? [{ module: { id: "community.x", name: "X", version: "1.0.0", health: "healthy" }, item: { id: "rescan", title: "Rescan", action: "rescan", confirm: "Rescan now?" } }] : [],
}));

function wrap(node: ReactNode) {
  return render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>{node}</QueryClientProvider>);
}

beforeEach(() => {
  byIds.mockReset();
  ui.mockReset();
});

describe("the module block renderer", () => {
  it("draws every block type as text, never HTML, and skips unknown ones", () => {
    wrap(
      <ModuleBlocks
        moduleId="community.x"
        moduleName="X"
        blocks={[
          { type: "heading", text: "Today" },
          { type: "text", text: "<b>not bold</b>" },
          { type: "stats", items: [{ label: "Files", value: "42", hint: "since noon" }] },
          { type: "list", items: [{ title: "Last scan", subtitle: "a minute ago", href: "/manage", badge: "ok" }] },
          { type: "table", columns: ["Folder", "Files"], rows: [["/nas", "42"]] },
          { type: "badge", text: "Healthy", tone: "good" },
          { type: "link", text: "Docs", href: "https://example.org/docs" },
          { type: "button", text: "Rescan", action: "rescan" },
          { type: "divider" },
          { type: "script", code: "alert(1)" },
        ]}
      />,
    );
    expect(screen.getByRole("heading", { name: "Today" })).toBeInTheDocument();
    expect(screen.getByText("<b>not bold</b>")).toBeInTheDocument();
    expect(document.querySelector("b")).toBeNull();
    expect(screen.getByText("42", { selector: "dd" })).toBeInTheDocument();
    expect(screen.getByText("since noon")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Last scan" })).toHaveAttribute("data-internal", "true");
    expect(screen.getByRole("columnheader", { name: "Folder" })).toBeInTheDocument();
    expect(screen.getByRole("cell", { name: "/nas" })).toBeInTheDocument();
    expect(screen.getByText("Healthy")).toBeInTheDocument();
    const docs = screen.getByRole("link", { name: /Docs/ });
    expect(docs).toHaveAttribute("target", "_blank");
    expect(docs).toHaveAttribute("rel", "noopener noreferrer");
    expect(screen.getByRole("button", { name: "Rescan" })).toBeEnabled();
    expect(document.querySelector("hr")).not.toBeNull();
    expect(screen.queryByText("alert(1)")).toBeNull();
  });

  it("shows links that are neither https nor a Sonara path as plain text", () => {
    wrap(<ModuleBlocks moduleId="m" moduleName="M" blocks={[{ type: "list", items: [{ title: "Sneaky", href: "javascript:alert(1)" }] }]} />);
    expect(screen.getByText("Sneaky")).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Sneaky" })).toBeNull();
  });

  it("fetches the tracks of a tracks block by id and lists them", async () => {
    byIds.mockResolvedValue({ items: [{ id: "t2", title: "Low Tide" }, { id: "t1", title: "Afterglow" }], next_cursor: null });
    wrap(<ModuleBlocks moduleId="m" moduleName="Scanner" blocks={[{ type: "tracks", track_ids: ["t2", "t1"] }]} />);
    const list = await screen.findByRole("list", { name: "Tracks from Scanner" });
    expect(within(list).getAllByRole("listitem").map((li) => li.textContent)).toEqual(["Low Tide", "Afterglow"]);
    expect(byIds).toHaveBeenCalledWith(["t2", "t1"]);
  });
});

describe("buttons", () => {
  it("run a declared page action with its confirmation, and show undeclared ones disabled with a hint", async () => {
    const user = (await import("@testing-library/user-event")).default.setup();
    wrap(<ModuleBlocks moduleId="community.x" moduleName="X" blocks={[{ type: "button", text: "Rescan", action: "rescan" }, { type: "button", text: "Mystery", action: "nope" }]} />);
    await user.click(screen.getByRole("button", { name: "Rescan" }));
    expect(requestModuleAction).toHaveBeenCalledWith(expect.objectContaining({ moduleId: "community.x", action: "rescan", confirm: "Rescan now?" }));
    expect(screen.getByRole("button", { name: "Mystery" })).toBeDisabled();
    expect(screen.getByText("X doesn’t declare this action.")).toBeInTheDocument();
  });
});

describe("module content", () => {
  it("says the module is unavailable instead of breaking", async () => {
    ui.mockRejectedValue(new ApiError({ status: 502, code: "module_unavailable", message: "It failed." }));
    wrap(<ModuleSource moduleId="m" moduleName="Scanner" source="/cards/status" />);
    await waitFor(() => expect(screen.getByTestId("module-unavailable")).toHaveTextContent("Scanner is unavailable."));
  });

  it("draws the page it gets", async () => {
    ui.mockResolvedValue({ title: "Status", blocks: [{ type: "heading", text: "All good" }], refresh_s: null });
    wrap(<ModuleSource moduleId="m" moduleName="Scanner" source="/cards/status" />);
    expect(await screen.findByRole("heading", { name: "All good" })).toBeInTheDocument();
    expect(ui).toHaveBeenCalledWith("m", "/cards/status", expect.anything());
  });
});
