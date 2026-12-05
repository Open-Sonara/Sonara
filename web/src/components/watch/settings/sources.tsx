/**
 * Sonara Watch (Phase 37), WS: defaults for monitoring labels, compositions, credit roles, discovery searches, feeds and module-provided targets, with the person's usage against the server's caps. Owned by WS; set `available` to true once it works.
 */
import type { WatchSettingsPart } from "./types";

function SourcesPart(): null {
  return null;
}

export const Sources: WatchSettingsPart = { available: false, heading: "Labels, credits, searches and feeds", Component: SourcesPart };
