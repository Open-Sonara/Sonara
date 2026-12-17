import { describe, expect, it } from "vitest";
import { appliedLink, describeBlendCover, describeInboxRules, describeLayout, describeWidget, parseKindFilter, templateKindLabel } from "./templates";

describe("templates", () => {
  it("names the kinds and reads the kind filter", () => {
    expect(templateKindLabel("smart_playlist")).toBe("Smart playlist");
    expect(templateKindLabel("organization")).toBe("Folder template");
    expect(templateKindLabel("backup_policy")).toBe("Backup policy");
    expect(parseKindFilter("backup_policy")).toBe("backup_policy");
    expect(templateKindLabel("blend_artwork")).toBe("Blend cover");
    expect(parseKindFilter("blend_artwork")).toBe("blend_artwork");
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
  });
});
