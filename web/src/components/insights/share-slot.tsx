"use client";

/**
 * Sonara Insights (Phase 43): where a dashboard, a report and a report as it was made are shared from. The dialog is W5's;
 * nothing is here while the page of what one shares isn't built, nor for people who may not share.
 */
import { insightsPageBuilt } from "@/lib/insights/nav";
import { ShareButton, type ShareTarget } from "./share-dialog";

export const canShare = (): boolean => insightsPageBuilt("shared");

export function ShareSlot({ target }: { target: ShareTarget }) {
  return canShare() ? <ShareButton target={target} /> : null;
}
