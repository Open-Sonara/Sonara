import type { Permission, TemplateApplyResult } from "@/lib/api/types";
import { INSIGHTS_HOME, insightsPageBuilt } from "@/lib/insights/nav";
import { presetHref, VIZ_HOME } from "@/lib/viz-app/nav";

export const TEMPLATE_KINDS = ["layout", "smart_playlist", "widget", "organization", "inbox_rules", "collection_profile", "collection", "quality_profile", "migration_plan", "backup_policy", "blend_artwork", "insights_dashboard", "insights_report", "insights_card", "visualizer_preset"] as const;

export const TEMPLATE_KIND_LABELS: Record<string, string> = {
  layout: "Layout",
  smart_playlist: "Smart playlist",
  widget: "Now Playing widget",
  organization: "Folder template",
  inbox_rules: "Inbox rules",
  collection_profile: "Collection profile",
  collection: "Collection",
  quality_profile: "Quality profile",
  migration_plan: "Migration plan",
  backup_policy: "Backup policy",
  blend_artwork: "Blend cover",
  insights_dashboard: "Insights dashboard",
  insights_report: "Insights report",
  insights_card: "Statistics card",
  visualizer_preset: "Visualizer preset",
};

/** Plural headings for the kind filter. */
export const TEMPLATE_KIND_FILTERS: { value: string; label: string }[] = [
  { value: "all", label: "All templates" },
  { value: "layout", label: "Layouts" },
  { value: "smart_playlist", label: "Smart playlists" },
  { value: "widget", label: "Widgets" },
  { value: "organization", label: "Folder templates" },
  { value: "inbox_rules", label: "Inbox rules" },
  { value: "collection_profile", label: "Collection profiles" },
  { value: "collection", label: "Collections" },
  { value: "quality_profile", label: "Quality profiles" },
  { value: "migration_plan", label: "Migration plans" },
  { value: "backup_policy", label: "Backup policies" },
  { value: "blend_artwork", label: "Blend covers" },
  { value: "insights_dashboard", label: "Insights dashboards" },
  { value: "insights_report", label: "Insights reports" },
  { value: "insights_card", label: "Statistics cards" },
  { value: "visualizer_preset", label: "Visualizer presets" },
];

export function templateKindLabel(kind: string): string {
  return TEMPLATE_KIND_LABELS[kind] ?? kind.replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase());
}

/** What each kind needs (the server answers 403 without it). */
export const TEMPLATE_PERMISSIONS: Record<string, Permission | null> = {
  layout: null,
  smart_playlist: "playlists.create",
  widget: "library.stream",
  organization: "system.manage",
  inbox_rules: "system.manage",
  collection_profile: "collections.use",
  collection: "collections.use",
  quality_profile: "quality.use",
  migration_plan: "migration.use",
  backup_policy: "vault.manage",
  blend_artwork: "blend.use",
  insights_dashboard: "insights.use",
  insights_report: "insights.use",
  insights_card: "insights.use",
  visualizer_preset: "visualizer.use",
};

/** What applying a template of this kind creates. */
export const TEMPLATE_CREATES: Record<string, string> = {
  layout: "Applying saves it as one of your layouts (not switched on until you choose it).",
  smart_playlist: "Applying creates a private smart playlist for you.",
  widget: "Applying creates a Now Playing widget in your developer settings.",
  organization: "Applying replaces the library’s folder template for files Sonara acquires (existing files aren’t moved).",
  inbox_rules: "Applying adds these Inbox rules to the existing ones (rules with the same name are skipped).",
  collection_profile: "Applying adds the profile to your collection profiles, with automatic acquisition off, for you to review.",
  collection: "Applying creates a paused collection for you, with monitoring and acquisition off, for you to review. No music is downloaded.",
  quality_profile: "Applying adds the profile to your personal quality profiles, assigned to nothing, for you to review.",
  migration_plan: "Applying creates a draft migration plan in the Migration center. Nothing is imported: you choose the source, preview and approve it first.",
  backup_policy: "Applying adds the backup policy to Sonara Vault, switched off and without destinations or libraries. Nothing is backed up until you choose where it backs up and turn it on.",
  blend_artwork: "Applying keeps the design with your Blend cover designs. No cover changes until you choose it in one of your Blends.",
  insights_dashboard: "Applying adds the dashboard to yours. It shows your own numbers; what it names that isn’t in your library is listed on it.",
  insights_report: "Applying adds the report to yours, switched off. Nothing is made until you turn it on or run it.",
  insights_card: "Applying keeps the design with your statistics card designs. Nothing is drawn or shared until you make a card with it.",
  visualizer_preset: "Applying adds the preset to your visualizer presets. Nobody else sees it until you share it. If you have an older version of it, that one is updated and keeps what you changed.",
};

export function parseKindFilter(value: string | null): string {
  return TEMPLATE_KIND_FILTERS.some((f) => f.value === value) ? (value as string) : "all";
}

// --- readable previews ---------------------------------------------------------------------------------------------

const MODE_LABELS: Record<string, string> = { collapsed: "icons only", compact: "compact", standard: "standard", expanded: "expanded" };
const STYLE_LABELS: Record<string, string> = { library: "Your Library", simple: "Simple" };
const VIEW_LABELS: Record<string, string> = {
  now_playing: "Now Playing",
  queue: "Queue",
  lyrics: "Lyrics",
  video: "Music video",
  details: "Track details",
  artist: "Artist",
  related: "Related tracks",
  history: "Listening history",
  module: "A module’s panel",
};
const HOME_LABELS: Record<string, string> = { default: "the usual mix", discovery: "discovery", library: "your library", management: "music management" };

const record = (value: unknown): Record<string, unknown> => (value && typeof value === "object" && !Array.isArray(value) ? (value as Record<string, unknown>) : {});

/** A layout config in words; only what the template sets (the rest keeps Sonara's defaults). */
export function describeLayout(content: Record<string, unknown>): { label: string; value: string }[] {
  const rows: { label: string; value: string }[] = [];
  const left = record(content.left);
  const right = record(content.right);
  if (Object.keys(left).length) {
    const parts = [
      left.style ? `${STYLE_LABELS[String(left.style)] ?? String(left.style)} style` : null,
      left.mode ? (MODE_LABELS[String(left.mode)] ?? String(left.mode)) : null,
      left.view && left.view !== "list" ? `${String(left.view)} view` : null,
      typeof left.width === "number" ? `${left.width} px wide` : null,
    ].filter(Boolean);
    rows.push({ label: "Sidebar", value: parts.join(", ") || "Sonara’s default" });
  }
  if (Object.keys(right).length) {
    const open = right.open === true;
    const parts = [open ? "Open" : "Closed", open && right.view ? `showing ${VIEW_LABELS[String(right.view)] ?? String(right.view)}` : null, open && typeof right.width === "number" ? `${right.width} px wide` : null].filter(Boolean);
    rows.push({ label: "Right panel", value: parts.join(", ") });
  }
  if (content.player) rows.push({ label: "Player", value: content.player === "fullscreen" ? "Full-screen player" : "Player bar" });
  if (content.density) rows.push({ label: "Density", value: content.density === "compact" ? "Compact" : "Comfortable" });
  if (content.home) rows.push({ label: "Home leads with", value: HOME_LABELS[String(content.home)] ?? String(content.home) });
  return rows;
}

/** A widget's options and allowed sites, as label/value rows. */
export function describeWidget(content: Record<string, unknown>): { label: string; value: string }[] {
  const options = record(content.options);
  const rows = Object.entries(options).map(([key, value]) => ({
    label: key.replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase()),
    value: typeof value === "boolean" ? (value ? "Yes" : "No") : value === null || value === undefined || value === "" ? "—" : String(value),
  }));
  const domains = Array.isArray(content.allowed_domains) ? content.allowed_domains.map(String) : [];
  rows.push({ label: "Allowed sites", value: domains.length ? domains.join(", ") : "Any site" });
  return rows;
}

/** Inbox rules as "Name: field operator value". */
export function describeInboxRules(content: Record<string, unknown>): string[] {
  const rules = Array.isArray(content.rules) ? content.rules : [];
  return rules.map((r) => {
    const rule = record(r);
    const op = rule.operator === "contains" ? "contains" : rule.operator === "in" ? "is one of" : "is";
    return `${String(rule.name ?? "Rule")}: ${String(rule.field ?? "?").replace(/_/g, " ")} ${op} “${String(rule.value ?? "")}”`;
  });
}

const COVER_LAYOUTS: Record<string, string> = { grid: "a grid", row: "side by side", circles: "circles", plain: "no pictures" };
const COVER_SOURCES: Record<string, string> = { covers: "album covers", artists: "artists", initials: "the participants’ initials" };
const COVER_COLORS: Record<string, string> = { covers: "from the album covers", genre: "from the main genre", participants: "the participants’ colors" };

/** A Blend cover design (Phase 42, `services/blend/cover.py`) in words; what it leaves out is Sonara’s default. */
export function describeBlendCover(content: Record<string, unknown>): { label: string; value: string }[] {
  const design = record(content.design);
  const layout = record(design.layout);
  const gradient = record(design.gradient);
  const text = record(design.text);
  const kind = String(layout.kind ?? "grid");
  const sources = (Array.isArray(design.sources) ? design.sources.map(String) : ["covers"]).map((s) => COVER_SOURCES[s] ?? s);
  const tiles = typeof layout.tiles === "number" ? layout.tiles : 4;
  const fixed = Array.isArray(gradient.colors) ? gradient.colors.map(String) : [];
  return [
    ...(content.description ? [{ label: "Description", value: String(content.description) }] : []),
    { label: "Layout", value: kind === "plain" ? "Only colors and the name" : `${tiles === 1 ? "One picture" : `Up to ${tiles} pictures`}, ${COVER_LAYOUTS[kind] ?? kind}` },
    ...(kind === "plain" ? [] : [{ label: "Pictures", value: sources.join(", or else ") }]),
    { label: "Colors", value: gradient.source === "fixed" ? fixed.join(", ") : (COVER_COLORS[String(gradient.source ?? "covers")] ?? String(gradient.source)) },
    { label: "Name", value: text.show === false ? "Not shown" : `At the ${String(text.position ?? "bottom")}, ${String(text.align ?? "left")}` },
  ];
}

/** A dashboard's or report's file (Phase 43, `services/insights/portable.py`) in words. */
export function describeInsightsFile(content: Record<string, unknown>): { label: string; value: string }[] {
  const config = record(content.config);
  const list = (value: unknown) => (Array.isArray(value) ? value.map(record) : []);
  const sections = list(config.sections);
  const widgets = [...sections.flatMap((s) => list(s.widgets)), ...list(config.widgets)];
  const named = (rows: Record<string, unknown>[], key: string) => [...new Set(rows.map((r) => String(r[key] ?? "").trim()).filter(Boolean))];
  const titles = named(widgets, "title");
  const music = named(Object.values(record(content.entities)).map(record), "name");
  const mode = String(record(content.schedule).mode ?? "");
  const rest = widgets.length - titles.length;
  return [
    ...(content.description ? [{ label: "Description", value: String(content.description) }] : []),
    { label: "Widgets", value: titles.length ? [...titles, ...(rest > 0 ? [`${rest} more`] : [])].join(", ") : String(widgets.length) },
    ...(named(sections, "title").length ? [{ label: "Sections", value: named(sections, "title").join(", ") }] : []),
    ...(music.length ? [{ label: "About", value: music.join(", ") }] : []),
    ...(content.kind === "report" ? [{ label: "Suggested schedule", value: SCHEDULE_LABELS[mode] ?? (mode ? "Its own times" : "None") }] : []),
  ];
}

const SCHEDULE_LABELS: Record<string, string> = { daily: "Every day", weekly: "Every week", monthly: "Every month", quarterly: "Every quarter", yearly: "Every year" };

/** A statistics card design (Phase 43, `services/insights/render/cards.py`) in words. */
export function describeCard(content: Record<string, unknown>): { label: string; value: string }[] {
  return [
    { label: "Name", value: String(content.name ?? "") || "—" },
    ...(content.description ? [{ label: "Description", value: String(content.description) }] : []),
  ];
}

const FLASHING: Record<string, string> = { none: "Doesn’t flash", mild: "May flash a little", strong: "Flashes strongly" };
const MOTION: Record<string, string> = { still: "Still", low: "Calm", medium: "Lively", high: "Fast" };

/** A visualizer preset (Phase 44, `services/visualizer/documents.py`) in words: the file is the preset's document. */
export function describeVisualizerPreset(content: Record<string, unknown>): { label: string; value: string }[] {
  const meta = record(content.meta);
  const said = record(content.accessibility);
  const layers = record(content.scene).layers;
  const tags = Array.isArray(meta.tags) ? meta.tags.map(String) : [];
  return [
    ...(meta.description ? [{ label: "Description", value: String(meta.description) }] : []),
    ...(meta.author ? [{ label: "By", value: String(meta.author) }] : []),
    ...(meta.license ? [{ label: "License", value: String(meta.license) }] : []),
    ...(tags.length ? [{ label: "Tags", value: tags.join(", ") }] : []),
    { label: "Layers", value: String(Array.isArray(layers) ? layers.length : 0) },
    { label: "Movement", value: [MOTION[String(said.motion)], FLASHING[String(said.flashing)]].filter(Boolean).join(". ") || "Not said" },
  ];
}

/** Where to find what applying created, and how to say it. */
export function appliedLink(result: TemplateApplyResult): { href: string; label: string; message: string } {
  const name = result.name ? `“${result.name}”` : "it";
  switch (result.kind) {
    case "layout":
      return { href: "/settings/workspace", label: "Open your layouts", message: `Saved ${name} as a layout. Switch to it in Settings → Sidebar and layout.` };
    case "smart_playlist":
      return { href: result.playlist_id ? `/playlists/${result.playlist_id}` : "/smart-playlists", label: "Open the smart playlist", message: `Created the smart playlist ${name}.` };
    case "widget":
      return { href: "/settings/developer#widgets", label: "Open your widgets", message: `Created the widget ${name}.` };
    case "organization":
      return { href: "/settings/library", label: "Open library settings", message: `The folder template is now ${result.organization_template ?? "updated"}.` };
    case "inbox_rules":
      return {
        href: "/settings/inbox",
        label: "Open Inbox settings",
        message: result.added ? `Added ${result.added} Inbox rule${result.added === 1 ? "" : "s"}.` : "No rules were added: the Inbox already has rules with these names.",
      };
    case "collection_profile":
      return { href: "/collections/profiles", label: "Open your profiles", message: `Added the profile ${name}. Review it before you use it.` };
    case "collection": {
      const id = (result as TemplateApplyResult & { collection_id?: string }).collection_id;
      return { href: id ? `/collections/${id}` : "/collections", label: "Open the collection", message: `Created the collection ${name}. Review it before you turn anything on.` };
    }
    case "quality_profile":
      return { href: "/quality/profiles", label: "Open your quality profiles", message: `Added the quality profile ${name}. Review it before you assign it.` };
    case "migration_plan": {
      const id = (result as TemplateApplyResult & { plan_id?: string }).plan_id;
      return { href: id ? `/migration/plans/${id}` : "/migration/plans", label: "Open the plan", message: `Created the draft migration plan ${name}. Choose its source and preview it; nothing was imported.` };
    }
    case "backup_policy":
      return { href: "/vault/policies", label: "Open Vault policies", message: `Added the backup policy ${name}, switched off. Choose its destinations and review it before you turn it on.` };
    case "blend_artwork":
      return { href: "/blends", label: "Open your Blends", message: `Added the cover design ${name}. Choose it in the settings of one of your Blends.` };
    case "insights_dashboard":
      return insightsLink("dashboards", result.dashboard_id, "Open the dashboard", `Added the dashboard ${name}.${unmatched(result)}`);
    case "insights_report":
      return insightsLink("reports", result.report_id, "Open the report", `Added the report ${name}, switched off. Run it, or turn its schedule on.${unmatched(result)}`);
    case "insights_card":
      return insightsLink("shared", undefined, "Make a card", `Added the card design ${name}. Choose it when you make a statistics card.`);
    case "visualizer_preset": {
      const lost = result.lost?.length ?? 0;
      const left = lost ? ` ${lost === 1 ? "One change of yours doesn’t" : `${lost} changes of yours don’t`} fit this version and ${lost === 1 ? "was" : "were"} left out.` : "";
      return { href: result.preset_ref ? presetHref(result.preset_ref) : VIZ_HOME, label: "Open the preset", message: `The preset ${name} is in your visualizer presets.${left}` };
    }
    default:
      return { href: "/templates", label: "Back to templates", message: "Applied." };
  }
}

/** A link into Insights, or to its start while that page isn't there. */
function insightsLink(page: "dashboards" | "reports" | "shared", id: string | undefined, label: string, message: string): { href: string; label: string; message: string } {
  if (!insightsPageBuilt(page)) return { href: INSIGHTS_HOME, label: "Open Insights", message };
  return { href: id ? `/insights/${page}/${id}` : `/insights/${page}`, label, message };
}

function unmatched(result: TemplateApplyResult): string {
  const review = record(result.review);
  const names = [...new Set((Array.isArray(review.unmatched) ? review.unmatched : []).map((u) => String(record(u).name ?? "")).filter(Boolean))];
  return names.length ? ` Not in your library: ${names.slice(0, 5).join(", ")}${names.length > 5 ? ` and ${names.length - 5} more` : ""}.` : "";
}
