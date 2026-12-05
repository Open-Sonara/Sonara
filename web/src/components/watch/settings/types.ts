/**
 * Sonara Watch (Phase 37): what every section of `/watch/settings` gets. Each section lives in its own file and is
 * owned by its builder; `settings-page.tsx` (WX) composes them and leaves out a section whose `available` is false.
 */
import type { ComponentType } from "react";

export interface WatchSettingsPartProps {
  /** Whether the person may change the server's Watch settings (the `watch` group: `acquisition.manage` or `system.manage`); personal sections ignore it. */
  canManageServer: boolean;
}

export interface WatchSettingsPart {
  /** False until the section's builder ships it: the page then leaves it out entirely (no placeholder). */
  available: boolean;
  /** The section's heading. */
  heading: string;
  /** Shown only to people who may change the server's Watch settings. */
  serverOnly?: boolean;
  Component: ComponentType<WatchSettingsPartProps>;
}
