"use client";

/**
 * Sonara Migration (Phase 38), MX: a source's capability report (§54.7), as the adapter's live check of the source
 * reported it: per data category and area one of the seven levels with the reason. Never a static table.
 */
import { CATEGORY_LABELS, type CapabilityArea, type CapabilityReport, type MigrationCategory, MIGRATION_CATEGORIES, type SupportLine, CAPABILITY_AREAS } from "@/lib/migration/types";
import { formatDateTime } from "@/lib/utils/format";
import { SupportBadge } from "./shared";

const AREA_LABELS: Record<CapabilityArea, string> = {
  libraries: "Libraries",
  users: "Accounts",
  media_files: "Music files",
  playlists: "Playlists",
  favorites: "Favorites",
  history: "Listening history",
  ratings: "Ratings",
  collections: "Collections",
  monitoring: "Monitoring",
  incremental: "Incremental synchronization",
  export_limits: "Export limits",
  required_permissions: "Required permissions",
};

function Lines({ rows, label }: { rows: [string, string, SupportLine][]; label: string }) {
  return (
    // laid out by the list's own width (a side panel can narrow the page), so the reason never collapses to nothing
    <ul className="@container grid gap-2" aria-label={label}>
      {rows.map(([key, name, line]) => (
        <li key={key} className="grid min-w-0 gap-1 rounded-xl border p-3 @xl:grid-cols-[minmax(0,14rem)_auto_minmax(12rem,1fr)] @xl:items-start @xl:gap-3" data-testid="capability-line" data-key={key}>
          <span className="font-medium">{name}</span>
          <span>
            <SupportBadge level={line.level} />
          </span>
          <span className="text-sm text-muted-foreground">
            {line.reason ?? (line.level === "full" ? "Everything Sonara reads here is supported." : "")}
            {line.incremental && <span className="block">Later runs import only what changed.</span>}
          </span>
        </li>
      ))}
    </ul>
  );
}

export function CapabilityReportView({ report }: { report: CapabilityReport }) {
  const categories = MIGRATION_CATEGORIES.filter((c) => report.categories[c]).map((c): [string, string, SupportLine] => [c, CATEGORY_LABELS[c as MigrationCategory], report.categories[c] as SupportLine]);
  const areas = CAPABILITY_AREAS.filter((a) => report.areas[a]).map((a): [string, string, SupportLine] => [a, AREA_LABELS[a], report.areas[a] as SupportLine]);
  return (
    <div className="grid gap-4" data-testid="capability-report">
      <p className="text-sm text-muted-foreground">
        Checked {formatDateTime(report.checked_at)}
        {report.version ? ` against version ${report.version}` : ""}. This is what Sonara found when it asked the source; nothing was imported.
      </p>
      {categories.length > 0 ? <Lines rows={categories} label="What can be imported" /> : <p className="text-sm">The source reported nothing Sonara can import.</p>}
      {areas.length > 0 && (
        <div className="grid gap-2">
          <h3 className="text-sm font-semibold">About the source</h3>
          <Lines rows={areas} label="About the source" />
        </div>
      )}
      {report.notes.length > 0 && (
        <ul className="grid list-disc gap-1 pl-5 text-sm text-muted-foreground">
          {report.notes.map((n) => (
            <li key={n}>{n}</li>
          ))}
        </ul>
      )}
    </div>
  );
}
