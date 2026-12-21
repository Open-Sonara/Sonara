import { describe, expect, it } from "vitest";
import { insightsPageBuilt } from "@/lib/insights/nav";
import { appliedLink, describeBlendCover, describeCard, describeInboxRules, describeInsightsFile, describeLayout, describeVisualizerPreset, describeWidget, parseKindFilter, templateKindLabel } from "./templates";

describe("templates", () => {
  it("names the kinds and reads the kind filter", () => {
    expect(templateKindLabel("smart_playlist")).toBe("Smart playlist");
    expect(templateKindLabel("organization")).toBe("Folder template");
    expect(templateKindLabel("backup_policy")).toBe("Backup policy");
    expect(parseKindFilter("backup_policy")).toBe("backup_policy");
    expect(templateKindLabel("blend_artwork")).toBe("Blend cover");
    expect(parseKindFilter("blend_artwork")).toBe("blend_artwork");
    expect(templateKindLabel("insights_report")).toBe("Insights report");
    expect(parseKindFilter("insights_card")).toBe("insights_card");
    expect(templateKindLabel("visualizer_preset")).toBe("Visualizer preset");
    expect(parseKindFilter("visualizer_preset")).toBe("visualizer_preset");
    expect(templateKindLabel("something_new")).toBe("Something new");
    expect(parseKindFilter("layout")).toBe("layout");
    expect(parseKindFilter("nope")).toBe("all");
    expect(parseKindFilter(null)).toBe("all");
  });

  it("describes the Nocturne layout template in words", () => {
    const content = { left: { style: "simple", mode: "standard", width: 240 }, right: { open: true, view: "now_playing", width: 280 }, player: "bar", density: "comfortable" };
    expect(describeLayout(content)).toEqual([
      { label: "Sidebar", value: "Simple style, standard, 240 px wide" },
      { label: "Right panel", value: "Open, showing Now Playing, 280 px wide" },
      { label: "Player", value: "Player bar" },
      { label: "Density", value: "Comfortable" },
    ]);
    expect(describeLayout({ right: { open: false }, home: "discovery" })).toEqual([
      { label: "Right panel", value: "Closed" },
      { label: "Home leads with", value: "discovery" },
    ]);
  });

  it("describes widgets and Inbox rules", () => {
    expect(describeWidget({ options: { theme: "dark", show_artwork: true, idle_message: "" }, allowed_domains: ["example.com"] })).toEqual([
      { label: "Theme", value: "dark" },
      { label: "Show artwork", value: "Yes" },
      { label: "Idle message", value: "—" },
      { label: "Allowed sites", value: "example.com" },
    ]);
    expect(describeWidget({ options: {} })).toEqual([{ label: "Allowed sites", value: "Any site" }]);
    expect(describeInboxRules({ rules: [{ name: "Podcasts", field: "genre", operator: "contains", value: "podcast" }] })).toEqual(["Podcasts: genre contains “podcast”"]);
    expect(describeInboxRules({})).toEqual([]);
  });

  it("describes a visualizer preset without its document", () => {
    const content = { meta: { name: "Reef", description: "Slow waves", author: "Kim", license: "CC0-1.0", tags: ["calm", "sea"] }, accessibility: { flashing: "none", motion: "low" }, scene: { layers: [{}, {}] } };
    expect(describeVisualizerPreset(content)).toEqual([
      { label: "Description", value: "Slow waves" },
      { label: "By", value: "Kim" },
      { label: "License", value: "CC0-1.0" },
      { label: "Tags", value: "calm, sea" },
      { label: "Layers", value: "2" },
      { label: "Movement", value: "Calm. Doesn’t flash" },
    ]);
    expect(describeVisualizerPreset({})).toEqual([
      { label: "Layers", value: "0" },
      { label: "Movement", value: "Not said" },
    ]);
  });

  it("describes a Blend cover design", () => {
    const design = { layout: { kind: "circles", tiles: 9 }, sources: ["initials", "covers"], gradient: { source: "fixed", colors: ["#112233", "#445566"] }, text: { position: "top", align: "center" } };
    expect(describeBlendCover({ description: "For parties", design })).toEqual([
      { label: "Description", value: "For parties" },
      { label: "Layout", value: "Up to 9 pictures, circles" },
      { label: "Pictures", value: "the participants’ initials, or else album covers" },
      { label: "Colors", value: "#112233, #445566" },
      { label: "Name", value: "At the top, center" },
    ]);
    expect(describeBlendCover({ design: { layout: { kind: "plain" }, sources: [], text: { show: false } } })).toEqual([
      { label: "Layout", value: "Only colors and the name" },
      { label: "Colors", value: "from the album covers" },
      { label: "Name", value: "Not shown" },
    ]);
    expect(describeBlendCover({}).find((r) => r.label === "Layout")?.value).toBe("Up to 4 pictures, a grid");
  });

  it("describes a dashboard, a report and a card design", () => {
    const dashboard = {
      kind: "dashboard",
      description: "How one artist did",
      config: { sections: [{ title: "Plays", widgets: [{ title: "Plays by month" }, { preset: "top_tracks" }] }, { title: "", widgets: [] }] },
      entities: { "@1": { kind: "artist", name: "Alpha" }, "@2": { kind: "device", name: null } },
    };
    expect(describeInsightsFile(dashboard)).toEqual([
      { label: "Description", value: "How one artist did" },
      { label: "Widgets", value: "Plays by month, 1 more" },
      { label: "Sections", value: "Plays" },
      { label: "About", value: "Alpha" },
    ]);
    expect(describeInsightsFile({ kind: "report", config: { widgets: [{ type: "stat" }] }, schedule: { mode: "monthly" } })).toEqual([
      { label: "Widgets", value: "1" },
      { label: "Suggested schedule", value: "Every month" },
    ]);
    expect(describeInsightsFile({ kind: "report", schedule: { mode: "cron", cron: "0 6 * * *" } })).toEqual([
      { label: "Widgets", value: "0" },
      { label: "Suggested schedule", value: "Its own times" },
    ]);
    expect(describeCard({ name: "Night", description: "" })).toEqual([{ label: "Name", value: "Night" }]);
  });

  it("links to what applying created", () => {
    expect(appliedLink({ kind: "layout", layout_id: "l1", name: "Nocturne layout" })).toMatchObject({ href: "/settings/workspace", message: "Saved “Nocturne layout” as a layout. Switch to it in Settings → Sidebar and layout." });
    expect(appliedLink({ kind: "smart_playlist", playlist_id: "p1", name: "Fresh" }).href).toBe("/playlists/p1");
    expect(appliedLink({ kind: "widget", widget_id: "w1" }).href).toBe("/settings/developer#widgets");
    expect(appliedLink({ kind: "organization", organization_template: "{year}/{album}/{title}" }).message).toBe("The folder template is now {year}/{album}/{title}.");
    expect(appliedLink({ kind: "inbox_rules", added: 0 }).message).toMatch(/No rules were added/);
    expect(appliedLink({ kind: "inbox_rules", added: 2 }).message).toBe("Added 2 Inbox rules.");
    expect(appliedLink({ kind: "backup_policy", name: "Nightly" })).toEqual({
      href: "/vault/policies",
      label: "Open Vault policies",
      message: "Added the backup policy “Nightly”, switched off. Choose its destinations and review it before you turn it on.",
    });
    expect(appliedLink({ kind: "blend_artwork", name: "Stripes" })).toMatchObject({ href: "/blends", message: "Added the cover design “Stripes”. Choose it in the settings of one of your Blends." });
    const review = { unmatched: [{ name: "Beta" }, { name: "Beta" }, { name: null }] };
    const dashboard = appliedLink({ kind: "insights_dashboard", dashboard_id: "d1", name: "Artist", review });
    expect(dashboard.message).toBe("Added the dashboard “Artist”. Not in your library: Beta.");
    expect(dashboard.href).toBe(insightsPageBuilt("dashboards") ? "/insights/dashboards/d1" : "/insights");
    const report = appliedLink({ kind: "insights_report", report_id: "r1", name: "Month", review: { unmatched: [] } });
    expect(report.message).toBe("Added the report “Month”, switched off. Run it, or turn its schedule on.");
    expect(report.href).toBe(insightsPageBuilt("reports") ? "/insights/reports/r1" : "/insights");
    const card = appliedLink({ kind: "insights_card", name: "Night" });
    expect(card.message).toBe("Added the card design “Night”. Choose it when you make a statistics card.");
    expect(card.href).toBe(insightsPageBuilt("shared") ? "/insights/shared" : "/insights");
    const preset = { kind: "visualizer_preset", name: "Reef", preset_ref: "preset:0f0e0d0c-0b0a-4908-8706-050403020100" };
    expect(appliedLink(preset)).toEqual({ href: `/visualizer?preset=${encodeURIComponent(preset.preset_ref)}`, label: "Open the preset", message: "The preset “Reef” is in your visualizer presets." });
    expect(appliedLink({ ...preset, lost: ["scene.speed"] }).message).toContain("One change of yours doesn’t fit this version and was left out.");
  });
});
