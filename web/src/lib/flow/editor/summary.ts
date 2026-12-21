/** Short config summaries shown on canvas nodes ("Playlist: Gym", "If Genre contains Rock (+1 more)"). */
import type { FlowCatalogField, FlowField, FlowNodeType } from "../types";
import { describeCondition, formatSeconds, normalizeCondition } from "./condition";
import { SECRET_SET, fieldValue, hasExpression, isEmptyValue, isFieldVisible } from "./fields";

/** Resolves an entity id to a name from data already loaded (playlists, genres, webhooks…); undefined when unknown. */
export type EntityLookup = (fieldType: string, id: string) => string | undefined;

const ENTITY_TYPES = new Set([
  "track",
  "album",
  "artist",
  "playlist",
  "playlist_folder",
  "user",
  "role",
  "library_root",
  "device",
  "genre",
  "mood",
  "version_type",
  "event",
  "workflow",
  "notification_webhook",
  "subscription",
  "storage_location",
  "collection",
  "collection_profile",
  "quality_profile",
  "release_group",
  "monitoring_target",
  "migration_source",
  "migration_job",
  "vault_policy",
  "vault_destination",
  "vault_recovery_point",
  "blend",
  "insights_report",
  "insights_dashboard",
  "visualizer_preset",
  "visualizer_collection",
  "visualizer_light",
  "users",
]);

function truncate(text: string, max = 42): string {
  const one = text.replace(/\s+/g, " ").trim();
  return one.length > max ? `${one.slice(0, max - 1)}…` : one;
}

export function formatFieldValue(field: FlowField, value: unknown, fields: FlowCatalogField[], lookup?: EntityLookup): string | null {
  if (field.secret) return value === SECRET_SET || (typeof value === "string" && value !== "") ? "set" : null;
  if (isEmptyValue(value) && typeof value !== "boolean") return null;
  if (hasExpression(value)) return truncate(String(value));
  switch (field.type) {
    case "boolean":
      return value ? "yes" : "no";
    case "select":
      return field.options?.find((o) => o.value === value)?.label ?? String(value);
    case "multiselect":
      return Array.isArray(value) ? truncate(value.map((v) => field.options?.find((o) => o.value === v)?.label ?? String(v)).join(", ")) : null;
    case "duration":
      return typeof value === "number" ? formatSeconds(value) : String(value);
    case "condition":
      return describeCondition(normalizeCondition(value), fields);
    case "key_value":
      return value && typeof value === "object" ? `${Object.keys(value as object).length} mapped` : null;
    case "list":
      return Array.isArray(value) ? `${value.length} item${value.length === 1 ? "" : "s"}` : null;
    case "datetime":
      return typeof value === "string" ? value.replace("T", " ").slice(0, 16) : null;
    default:
      if (ENTITY_TYPES.has(field.type)) {
        if (Array.isArray(value)) return `${value.length} chosen`;
        const name = typeof value === "string" ? lookup?.(field.type, value) : undefined;
        return name ? truncate(name) : "chosen";
      }
      if (typeof value === "object") return null;
      return truncate(String(value));
  }
}

/** Up to `max` "Label: value" lines for the node's visible fields that have a value. */
export function summarizeConfig(nt: FlowNodeType | undefined, config: Record<string, unknown>, fields: FlowCatalogField[], lookup?: EntityLookup, max = 2): string[] {
  if (!nt) return [];
  const lines: string[] = [];
  for (const field of nt.fields) {
    if (lines.length >= max) break;
    if (!isFieldVisible(field, config, nt.fields)) continue;
    const text = formatFieldValue(field, fieldValue(field, config), fields, lookup);
    if (text === null) continue;
    lines.push(field.type === "condition" ? text : `${field.label}: ${text}`);
  }
  return lines;
}
