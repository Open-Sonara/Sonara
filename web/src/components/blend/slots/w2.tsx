"use client";

/**
 * Sonara Blend (Phase 42): W2's entries in other builders' pages (see `./types.ts`). W2 owns this file: the playlist's
 * and discoveries' panels on the Overview, artwork and "try the rules before saving" in a Blend's Settings.
 * Orders: Overview 52 (playlist) and 72 (discoveries); Settings 40 (cover) and 60 (try other rules).
 */
import { DiscoveriesPanel, PlaylistPanel } from "@/components/blend/music/overview-panels";
import { isClosed } from "@/components/blend/music/page-parts";
import { ArtworkSettings } from "@/components/blend/settings/artwork";
import { TryRules } from "@/components/blend/settings/try-rules";
import type { BlendSlot } from "./types";

export const OVERVIEW: readonly BlendSlot[] = [
  { key: "w2-playlist", order: 52, show: (b) => b.has_playlist, Component: PlaylistPanel },
  { key: "w2-discoveries", order: 72, show: (b) => b.has_playlist, Component: DiscoveriesPanel },
];
export const SETTINGS: readonly BlendSlot[] = [
  { key: "w2-artwork", order: 40, Component: ArtworkSettings },
  { key: "w2-try-rules", order: 60, show: (b) => !isClosed(b) && (b.access.configure || b.access.generate), Component: TryRules },
];
export const MINE: readonly BlendSlot[] = [];
