"use client";

/**
 * Sonara Blend (Phase 42): W3's entries in other builders' pages (see `./types.ts`). W3 owns this file: the
 * compatibility sentence (50), the newest recap (60), the last milestone (65) and an open challenge (70) on the Overview;
 * the extensions in a Blend's Settings (70); the Blend's notifications in "My privacy" (80).
 */
import { CompatibilitySentence, LastMilestone, NewestRecap, OpenChallenge } from "@/components/blend/insights/overview";
import { BlendModules } from "@/components/blend/modules/blend-modules";
import { BlendNotifications } from "@/components/blend/notifications/blend-notifications";
import type { BlendSlot } from "./types";

const several = (blend: { participants: number }) => blend.participants > 1;

export const OVERVIEW: readonly BlendSlot[] = [
  { key: "w3-compatibility-sentence", order: 50, show: several, Component: CompatibilitySentence },
  { key: "w3-newest-recap", order: 60, show: (b) => b.has_playlist, Component: NewestRecap },
  { key: "w3-last-milestone", order: 65, Component: LastMilestone },
  { key: "w3-open-challenge", order: 70, show: (b) => several(b) && b.has_playlist, Component: OpenChallenge },
];

export const SETTINGS: readonly BlendSlot[] = [{ key: "w3-extensions", order: 70, Component: BlendModules }];

/** Everyone in a Blend has notification choices, viewers too. */
export const MINE: readonly BlendSlot[] = [{ key: "w3-notifications", order: 80, Component: BlendNotifications }];
