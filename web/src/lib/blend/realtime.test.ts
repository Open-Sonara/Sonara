import { QueryClient } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { RealtimeEvent } from "@/lib/realtime/client";
import { blendKeys } from "./keys";
import { blendEventHandler, staleKeys } from "./realtime";

const ID = "b1e4d000-0000-4000-8000-000000000001";
const event = (type: string, payload: Record<string, unknown> = { blend_id: ID }) => ({ type, payload }) as RealtimeEvent;

describe("blend events", () => {
  beforeEach(() => void vi.useFakeTimers());
  afterEach(() => void vi.useRealTimers());

  it("refresh what they are about, and nothing for an event without a Blend", () => {
    expect(staleKeys(event("blend.playlist.updated"))).toContainEqual(blendKeys.tracks(ID));
    expect(staleKeys(event("blend.feedback.updated"))).toEqual([blendKeys.votes(ID), blendKeys.tracks(ID)]);
    expect(staleKeys(event("blend.member.left"))).toContainEqual(blendKeys.one(ID));
    expect(staleKeys(event("blend.member.left"))).toContainEqual(["me", "library"]);
    expect(staleKeys(event("blend.invitation.updated"))).toContainEqual(blendKeys.invitations);
    expect(staleKeys(event("blend.updated", {}))).toEqual([]);
    expect(staleKeys(event("blend.something.new"))).toEqual([]);
  });

  it("a finished job refreshes what it made", () => {
    expect(staleKeys(event("blend.job.updated", { blend_id: ID, kind: "compatibility", status: "running" }))).toEqual([blendKeys.jobs(ID)]);
    expect(staleKeys(event("blend.job.updated", { blend_id: ID, kind: "compatibility", status: "completed" }))).toContainEqual(blendKeys.compatibility(ID));
    expect(staleKeys(event("blend.job.updated", { blend_id: ID, kind: "generate", status: "running" }))).toContainEqual(blendKeys.detail(ID));
    expect(staleKeys(event("blend.job.updated", { kind: "profile", status: "completed" }))).toEqual([blendKeys.taste]);
  });

  it("are batched, and stop with the bridge", () => {
    const client = new QueryClient();
    const refresh = vi.spyOn(client, "invalidateQueries").mockResolvedValue();
    const handler = blendEventHandler(client, 1000);
    for (let i = 0; i < 5; i++) handler.handle(event("blend.feedback.updated"));
    handler.handle(event("playlist.updated"));
    expect(refresh).not.toHaveBeenCalled();
    vi.advanceTimersByTime(1000);
    expect(refresh).toHaveBeenCalledTimes(2); // votes and tracks, once each
    handler.handle(event("blend.feedback.updated"));
    handler.stop();
    vi.advanceTimersByTime(5000);
    expect(refresh).toHaveBeenCalledTimes(2);
    handler.resync();
    expect(refresh).toHaveBeenLastCalledWith({ queryKey: blendKeys.all });
  });
});
