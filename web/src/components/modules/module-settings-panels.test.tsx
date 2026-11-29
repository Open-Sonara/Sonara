import { render, screen, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ModuleSettingsPanelsPage } from "./module-settings-panels";

const panels = vi.fn();

vi.mock("next/link", () => ({ default: ({ href, children }: { href: string; children: ReactNode }) => <a href={href}>{children}</a> }));
vi.mock("./use-extensions", () => ({
  useModuleExtensions: () => ({ isPending: false }),
  useModuleItems: (group: string) => (group === "settings_panels" ? panels() : []),
}));
vi.mock("./blocks", () => ({
  ModuleSource: ({ moduleId, source }: { moduleId: string; source: string }) => <div data-testid="source">{`${moduleId}${source}`}</div>,
}));
vi.mock("./module-page", () => ({ ModuleSettingsForm: ({ moduleId }: { moduleId: string }) => <form data-testid="settings-form">{moduleId}</form> }));

const scanner = { id: "community.example.scanner", name: "Scanner", version: "1.0.0", health: "healthy" as const };

describe("Settings → Module settings", () => {
  beforeEach(() => panels.mockReset());

  it("shows a module's own panel as its blocks, and its settings form for administrators", () => {
    panels.mockReturnValue([
      { module: scanner, item: { id: "me", title: "Your scanner", source: "/settings/me" } },
      { module: scanner, item: { id: "server", title: "Scanner settings", description: "Where it scans." } },
    ]);
    render(<ModuleSettingsPanelsPage />);
    const shown = screen.getAllByTestId("module-settings-panel");
    expect(shown).toHaveLength(2);
    expect(within(shown[0]!).getByTestId("source")).toHaveTextContent("community.example.scanner/settings/me");
    expect(within(shown[1]!).getByTestId("settings-form")).toHaveTextContent("community.example.scanner");
    expect(screen.getByText(/server-wide, for administrators/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Module page" })).toHaveAttribute("href", "/settings/modules/community.example.scanner");
  });

  it("says so when no module has settings for you", () => {
    panels.mockReturnValue([]);
    render(<ModuleSettingsPanelsPage />);
    expect(screen.getByText("No module settings")).toBeInTheDocument();
    expect(screen.queryByTestId("module-settings-panel")).toBeNull();
  });
});
