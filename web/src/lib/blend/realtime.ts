/**
 * Sonara Blend (Phase 42): live updates from the `blend` channel (signed-in people who are in the Blend; never API keys).
 * Events only say that something changed (ids, versions and states: server `services/blend/events.py`), so the app
 * fetches the affected queries again, at most once per `delayMs`. After a reconnect everything under `["blends"]` is
 * fetched again. Pages put their query keys under the roots in `./keys.ts`, so these refreshes reach them without changes
 * here.
 * Not desktop-synced; no `next/*` imports.
 */
import type { QueryClient } from "@tanstack/react-query";
import type { RealtimeEvent } from "@/lib/realtime/client";
import { blendKeys } from "./keys";

type Key = readonly unknown[];

/** "Your Library" and the recently played list show Blends too. */
const LIBRARY: Key = ["me", "library"];

/** What a finished job may have changed. */
const JOB_RESULTS: Record<string, (id: string) => Key> = {
  compatibility: blendKeys.compatibility,
  discover: blendKeys.discoveries,
  reconstruct: blendKeys.snapshots,
  recap: blendKeys.history,
  influence: blendKeys.history,
  /** A challenge whose questions extensions write (integration part 1): the challenges are under the history. */
  challenge: blendKeys.history,
  artwork: blendKeys.detail,
};

/** The query keys an event makes stale. */
export function staleKeys(event: Pick<RealtimeEvent, "type" | "payload">): readonly Key[] {
  const payload = event.payload ?? {};
  const id = typeof payload.blend_id === "string" ? payload.blend_id : null;
  if (event.type === "blend.job.updated" && payload.kind === "profile") return [blendKeys.taste]; // your own, in no Blend
  if (!id) return [];
  switch (event.type) {
    case "blend.created":
      return [blendKeys.list, LIBRARY];
    case "blend.deleted":
      return [blendKeys.list, blendKeys.one(id), LIBRARY];
    case "blend.updated":
      // settings, status, roles or what someone shares: any answer about the Blend may be another one
      return [blendKeys.list, blendKeys.one(id), LIBRARY];
    case "blend.member.joined":
    case "blend.member.left":
      return [blendKeys.list, blendKeys.one(id), LIBRARY];
    case "blend.playlist.updated":
      return [blendKeys.detail(id), blendKeys.tracks(id), blendKeys.snapshots(id), LIBRARY];
    case "blend.snapshot.created":
      return [blendKeys.snapshots(id)];
    case "blend.track.suggested":
    case "blend.track.approved":
    case "blend.feedback.updated":
      return [blendKeys.votes(id), blendKeys.tracks(id)];
    case "blend.compatibility.updated":
      return [blendKeys.compatibility(id), blendKeys.detail(id)];
    case "blend.discovery.created":
      return [blendKeys.discoveries(id)];
    case "blend.generation.started":
      return [blendKeys.detail(id), blendKeys.jobs(id)];
    case "blend.generation.completed":
      return [blendKeys.list, blendKeys.detail(id), blendKeys.jobs(id), blendKeys.tracks(id), blendKeys.snapshots(id), blendKeys.discoveries(id)];
    case "blend.generation.failed":
      return [blendKeys.detail(id), blendKeys.jobs(id)];
    case "blend.invitation.updated":
      return [blendKeys.invitations, blendKeys.invited(id)];
    case "blend.job.updated": {
      const keys: Key[] = [blendKeys.jobs(id)];
      if (payload.kind === "generate") keys.push(blendKeys.detail(id));
      const result = typeof payload.kind === "string" ? JOB_RESULTS[payload.kind] : undefined;
      if (payload.status === "completed" && result) keys.push(result(id));
      return keys;
    }
    default:
      return [];
  }
}

/** A handler for `blend.*` events that batches refreshes (one per `delayMs`). */
export function blendEventHandler(queryClient: QueryClient, delayMs = 1000): { handle: (event: RealtimeEvent) => void; resync: () => void; stop: () => void } {
  const pending = new Map<string, Key>();
  let timer: ReturnType<typeof setTimeout> | null = null;
  const flush = () => {
    timer = null;
    for (const key of pending.values()) void queryClient.invalidateQueries({ queryKey: [...key] });
    pending.clear();
  };
  return {
    handle(event) {
      if (!event.type.startsWith("blend.")) return;
      for (const key of staleKeys(event)) pending.set(JSON.stringify(key), key);
      if (pending.size && timer === null) timer = setTimeout(flush, delayMs);
    },
    resync() {
      void queryClient.invalidateQueries({ queryKey: blendKeys.all });
    },
    stop() {
      if (timer !== null) clearTimeout(timer);
      timer = null;
      pending.clear();
    },
  };
}
