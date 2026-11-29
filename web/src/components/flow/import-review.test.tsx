import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { Permission } from "@/lib/api/types";
import { EMPTY_GRAPH, type FlowImportReview } from "@/lib/flow/types";
import { ImportReview } from "./import-review";

const review: FlowImportReview = {
  permissions: ["playlists.create", "acquisition.request"],
  destructive: [{ node_id: "n3", label: "Delete file", message: "“Permanently delete” was turned off" }],
  external: [{ node_id: "n4", label: "Discord webhook", message: "Sends a message to Discord" }],
  modules_missing: [{ id: "lastfm", version: ">=1.0" }],
  needs_setup: [
    { node_id: "n2", field: "playlist_id" },
    { node_id: "n4", field: "webhook_id" },
  ],
};

const graph = {
  ...EMPTY_GRAPH,
  nodes: [
    { id: "n2", type: "action.playlist.add_track", label: "Add to Gym", position: { x: 0, y: 0 }, config: {}, group: null, disabled: false },
    { id: "n4", type: "action.notify.discord", label: null, position: { x: 0, y: 0 }, config: {}, group: null, disabled: false },
  ],
};

const user = (...permissions: Permission[]) => ({ permissions });

describe("ImportReview", () => {
  it("shows what an imported workflow needs, marking the permissions you lack", () => {
    render(<ImportReview review={review} graph={graph} user={user("playlists.create")} />);
    const permissions = screen.getByTestId("review-permissions");
    expect(within(permissions).getByText("playlists.create").closest("li")).toHaveAttribute("data-has", "yes");
    expect(within(permissions).getByText("acquisition.request").closest("li")).toHaveAttribute("data-has", "no");
    expect(screen.getByTestId("review-destructive")).toHaveTextContent("Delete file");
    expect(screen.getByTestId("review-destructive")).toHaveTextContent("were turned off on import");
    expect(screen.getByTestId("review-external")).toHaveTextContent("Discord webhook · Sends a message to Discord");
    expect(screen.getByTestId("review-modules")).toHaveTextContent("lastfm >=1.0");
    expect(screen.getByTestId("review-modules")).toHaveTextContent("Ask an administrator");
    const setup = screen.getByTestId("review-setup");
    // Fields to fill in are named after their step (label, else type).
    expect(setup).toHaveTextContent("Add to Gym → playlist_id");
    expect(setup).toHaveTextContent("action.notify.discord → webhook_id");
  });

  it("links administrators to the modules page", () => {
    render(<ImportReview review={review} graph={graph} user={user("system.manage")} />);
    expect(screen.getByRole("link", { name: "Open modules" })).toHaveAttribute("href", "/settings/modules");
  });

  it("says so when nothing needs attention", () => {
    render(<ImportReview review={{ permissions: [], destructive: [], external: [], modules_missing: [], needs_setup: [] }} user={user()} />);
    expect(screen.getByTestId("flow-import-review")).toHaveTextContent("Nothing in it needs special attention");
    expect(screen.queryByTestId("review-permissions")).toBeNull();
  });
});
