/**
 * Sonara Blend (Phase 42), W1: asking for a new playlist from the Overview (`POST /blends/{id}/refresh` → 202 `{job}`;
 * 409 `blend_refresh_too_soon` with `details.retry_at` shortly after the last one), and what the Overview says about a
 * Blend's state in words.
 * Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import { isApiError } from "@/lib/api/errors";
import type { UUID } from "@/lib/api/types";
import type { BlendDetail, BlendJob } from "./types";

export const refreshApi = {
  refresh: (id: UUID) => api.post<{ job: BlendJob }>(`/blends/${id}/refresh`),
};

/** Why someone without the need `take_part` (a viewer) can't start challenges or reconstructions. */
export const LISTENS_ALONG = "Viewers listen along. Ask the owner to make you a participant.";

/** Words for a refused refresh (null: show the server's message). */
export function refreshProblem(error: unknown, format: (iso: string) => string): string | null {
  if (!isApiError(error) || error.code !== "blend_refresh_too_soon") return null;
  const at = typeof error.details?.retry_at === "string" ? error.details.retry_at : null;
  return at ? `A new playlist was made a moment ago. You can ask for the next one from ${format(at)}.` : "A new playlist was made a moment ago. Try again a little later.";
}

/** What the Overview says while there's no playlist and nothing is being made (null: there is one, or one is coming). */
export function waitingText(blend: Pick<BlendDetail, "has_playlist" | "job" | "last_error" | "participants" | "status">): string | null {
  if (blend.has_playlist || blend.job || blend.last_error) return null;
  if (blend.status === "archived" || blend.status === "expired") return "This Blend has no playlist.";
  if (blend.participants < 2) return "The playlist is made when the first person joins.";
  return "No playlist yet. It’s made at the next refresh, or when someone asks for one.";
}

/** "Since the last playlist: someone joined, new rules." (null: it's up to date). */
export function outdatedText(outdated: readonly string[], triggers: readonly { id: string; label: string }[] | undefined): string | null {
  if (outdated.length === 0) return null;
  const words = outdated.map((id) => triggers?.find((t) => t.id === id)?.label ?? null).filter((w): w is string => Boolean(w));
  return words.length > 0 ? `Changed since the last playlist: ${[...new Set(words)].join(", ").toLowerCase()}.` : "Something changed since the last playlist.";
}

/** "12 new tracks, 10 left" for the last playlist (null: not known). */
export function turnoverText(head: { new: number | null; left: number | null } | null | undefined): string | null {
  if (!head || head.new === null || head.left === null) return null;
  const n = (v: number, one: string) => `${v.toLocaleString("en-US")} ${v === 1 ? one : `${one}s`}`;
  return `The last playlist brought ${n(head.new, "new track")}; ${head.left.toLocaleString("en-US")} left.`;
}
