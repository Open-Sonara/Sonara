"use client";

/**
 * Sonara Time Machine (Phase 41): W3's Overview panels, by server block name (e.g. `era_highlights`, `memories`). W3
 * owns this file; type each panel with `panel<BlockData>(Component)` from `./types` and frame it with `Panel` from
 * `./panel`.
 */
import type { OverviewPanel } from "./types";

export const PANELS: Record<string, OverviewPanel> = {};
