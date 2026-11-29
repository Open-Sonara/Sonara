import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { EMPTY_GRAPH } from "@/lib/flow/types";
import { FlowImportDialog, IMPORT_PROMISE } from "./import-dialog";

const importFile = vi.fn();

vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions: ["flow.use", "playlists.create"] }) }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/lib/flow/api", async (original) => {
  const actual = await original<typeof import("@/lib/flow/api")>();
  return { ...actual, flowApi: { ...actual.flowApi, importFile: (file: unknown) => importFile(file) } };
});

const file = {
  format: "sonara-flow",
  format_version: 1,
  name: "Gym playlist",
  description: "Adds fast tracks to Gym",
  version: "1.2.0",
  author: "Sam",
  min_sonara: null,
  scope: "personal",
  graph: EMPTY_GRAPH,
  options: {},
  requires: { permissions: ["playlists.create"], modules: [] },
};

function renderDialog() {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <FlowImportDialog open onOpenChange={() => undefined} />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  importFile.mockResolvedValue({
    workflow: { id: "w9", name: "Gym playlist", draft: EMPTY_GRAPH },
    review: { permissions: ["playlists.create"], destructive: [], external: [], modules_missing: [], needs_setup: [] },
  });
});

describe("FlowImportDialog", () => {
  it("refuses a file that isn't a Sonara workflow without sending it", async () => {
    renderDialog();
    expect(screen.getByTestId("flow-import-promise")).toHaveTextContent(IMPORT_PROMISE);
    const upload = new File([JSON.stringify({ format: "n8n" })], "other.json", { type: "application/json" });
    await userEvent.setup().upload(screen.getByTestId("flow-import-input"), upload);
    expect(await screen.findByRole("alert")).toHaveTextContent("isn’t a Sonara workflow file");
    expect(screen.getByRole("button", { name: "Import" })).toBeDisabled();
    expect(importFile).not.toHaveBeenCalled();
  });

  it("checks the file, imports it and shows the review with the way to the editor", async () => {
    renderDialog();
    const user = userEvent.setup();
    await user.upload(screen.getByTestId("flow-import-input"), new File([JSON.stringify(file)], "gym.sonara-flow.json", { type: "application/json" }));
    expect(await screen.findByTestId("flow-import-file")).toHaveTextContent("Gym playlist");
    await user.click(screen.getByRole("button", { name: "Import" }));
    await waitFor(() => expect(importFile).toHaveBeenCalledWith(expect.objectContaining({ format: "sonara-flow", name: "Gym playlist" })));
    expect(await screen.findByTestId("flow-import-review")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open to review" })).toHaveAttribute("href", "/flow/w9");
    expect(screen.getByTestId("flow-import-promise")).toHaveTextContent(IMPORT_PROMISE);
  });
});
