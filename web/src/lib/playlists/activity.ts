import type { PlaylistActivity, PlaylistVisibility } from "@/lib/api/types";
import { personName } from "./sharing";

interface TrackSample {
  title?: string;
  artist?: string;
}

const str = (value: unknown): string | null => (typeof value === "string" && value.trim() ? value : null);
const num = (value: unknown): number => (typeof value === "number" && Number.isFinite(value) ? value : 0);
const quote = (value: string) => `“${value}”`;

const VISIBILITY_PHRASES: Record<PlaylistVisibility, string> = {
  private: "made it private",
  shared: "shared it with selected people",
  authenticated: "made it visible to everyone",
};

function tracksPhrase(verb: string, details: Record<string, unknown>): string {
  const tracks = (Array.isArray(details.tracks) ? details.tracks : []) as TrackSample[];
  const titles = tracks.map((t) => str(t?.title)).filter((t): t is string => Boolean(t));
  const count = Math.max(num(details.count), titles.length);
  const noun = count === 1 ? "a track" : `${count} tracks`;
  if (titles.length === 0) return `${verb} ${noun}`;
  const more = count - titles.length;
  return `${verb} ${noun} — ${titles.join(", ")}${more > 0 ? ` and ${more} more` : ""}`;
}

function memberName(details: Record<string, unknown>): string {
  const user = details.user as { name?: unknown } | undefined;
  return str(user?.name) ?? "someone";
}

function permissions(details: Record<string, unknown>): string {
  const extras = [details.can_remove ? "remove anyone’s tracks" : null, details.can_reorder ? "reorder" : null].filter(Boolean);
  return extras.length ? ` (can also ${extras.join(" and ")})` : "";
}

/**
 * One activity entry as a plain sentence: "Sam added 3 tracks — Alpha, Bravo, Charlie",
 * "Zoey renamed it from “X” to “Y”". `meId` turns the signed-in user into "You".
 */
export function activitySentence(item: Pick<PlaylistActivity, "action" | "actor" | "details">, meId?: string | null): string {
  const d = item.details ?? {};
  const who = item.actor ? (meId && item.actor.id === meId ? "You" : personName(item.actor)) : "A former user";
  switch (item.action) {
    case "created":
      return `${who} created the playlist`;
    case "duplicated":
      return str(d.from) ? `${who} made it as a copy of ${quote(str(d.from)!)}` : `${who} made it as a copy of another playlist`;
    case "merged": {
      const from = (Array.isArray(d.from) ? d.from : []).map(str).filter((n): n is string => Boolean(n));
      const count = num(d.count);
      const names = from.length === 0 ? "other playlists" : from.length <= 3 ? from.map(quote).join(", ") : `${from.slice(0, 3).map(quote).join(", ")} and ${from.length - 3} more`;
      return `${who} merged in ${names}${count ? ` (${count === 1 ? "1 track" : `${count} tracks`})` : ""}`;
    }
    case "cover_changed":
      return `${who} changed the cover`;
    case "cover_removed":
      return `${who} went back to the generated cover`;
    case "renamed":
      return str(d.from) && str(d.to) ? `${who} renamed it from ${quote(str(d.from)!)} to ${quote(str(d.to)!)}` : `${who} renamed it`;
    case "description_changed":
      return `${who} changed the description`;
    case "visibility_changed": {
      const to = d.to as PlaylistVisibility;
      return `${who} ${VISIBILITY_PHRASES[to] ?? "changed who can open it"}`;
    }
    case "tracks_added":
      return `${who} ${tracksPhrase("added", d)}`;
    case "tracks_removed":
      return `${who} ${tracksPhrase("removed", d)}`;
    case "reordered": {
      const count = num(d.count);
      return `${who} moved ${count === 1 ? "a track" : count > 1 ? `${count} tracks` : "tracks"}`;
    }
    case "member_added":
      return d.role === "collaborator"
        ? `${who} invited ${memberName(d)} to collaborate${permissions(d)}`
        : `${who} shared it with ${memberName(d)}`;
    case "member_updated":
      return d.role === "collaborator"
        ? `${who} made ${memberName(d)} a collaborator${permissions(d)}`
        : `${who} changed ${memberName(d)} to view only`;
    case "member_removed":
      return `${who} removed ${memberName(d)}`;
    case "member_left":
      return `${who} left the playlist`;
    case "restored": {
      // Sonara Vault (Phase 40): a revision restored (`mode`: entries, replace or duplicate; `count`: tracks put back).
      const revision = num(d.revision);
      const which = revision ? `revision ${revision}` : "an earlier revision";
      const count = num(d.count);
      const tracks = count === 1 ? "a track" : `${count} tracks`;
      if (d.mode === "duplicate") return `${who} made it from ${which} of the original playlist`;
      if (d.mode === "entries") return count > 0 ? `${who} put back ${tracks} from ${which}` : `${who} restored ${which} (no tracks were missing)`;
      return count > 0 ? `${who} restored ${which} (${tracks} put back)` : `${who} restored ${which}`;
    }
    case "timemachine_updated": {
      // Sonara Time Machine (Phase 41): a dynamic historical playlist refreshed from its soundtrack (no actor).
      const count = num(d.count);
      return count > 0 ? `Time Machine updated it (${count === 1 ? "1 track" : `${count} tracks`})` : "Time Machine updated it";
    }
    case "blend_updated": {
      // Sonara Blend (Phase 42): the copy someone keeps of a Blend's playlist followed it (no actor).
      const count = num(d.count);
      return count > 0 ? `Sonara Blend updated it (${count === 1 ? "1 track" : `${count} tracks`})` : "Sonara Blend updated it";
    }
    case "insights_updated": {
      // Sonara Insights (Phase 43): a workflow or its owner filled it again with what an answer or a report lists (no actor).
      const count = num(d.count);
      return count > 0 ? `Sonara Insights filled it again (${count === 1 ? "1 track" : `${count} tracks`})` : "Sonara Insights filled it again";
    }
    default:
      return `${who} changed the playlist`;
  }
}
