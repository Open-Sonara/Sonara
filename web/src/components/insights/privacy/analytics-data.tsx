"use client";

/**
 * Sonara Insights (Phase 43), W5: "What Insights keeps about you" in Settings → Privacy: "Delete all my analytics"
 * (`GET /insights/data/deletion`, `DELETE /insights/data`), which also works while Insights is off, and the ways to the two
 * smaller steps: a taste profile that starts over, and what is recorded at all.
 */
import { keepPreviousData, useQuery, useQueryClient } from "@tanstack/react-query";
import { Trash2 } from "lucide-react";
import Link from "next/link";
import { useId, useState } from "react";
import { toast } from "sonner";
import { SettingsSection } from "@/components/settings/settings-section";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Label } from "@/components/ui/label";
import { ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { retryInsights } from "@/lib/insights/api";
import { insightsKeys } from "@/lib/insights/keys";
import { INSIGHTS_SETTINGS, insightsPageBuilt } from "@/lib/insights/nav";
import { useInsightsPreferences } from "@/lib/insights/use-insights";
import { forgetAnswers } from "@/lib/insights/w1/offline";
import { deletingApi, deletingKeys } from "@/lib/insights/w5/deleting";
import { cn } from "@/lib/utils";
import { DeletionDialog } from "./deletion-dialog";
import { AlsoGoes, Listed, WhatStays, WRAPS } from "./told";

const LINK = "rounded-sm font-medium text-foreground underline underline-offset-4 outline-none focus-visible:ring-2 focus-visible:ring-ring";

function DeleteAnalytics({ onClose }: { onClose: () => void }) {
  const queryClient = useQueryClient();
  const [dashboards, setDashboards] = useState(false);
  const box = useId();
  const preview = useQuery({
    queryKey: deletingKeys.analytics(dashboards),
    queryFn: ({ signal }) => deletingApi.previewAnalytics(dashboards, signal),
    staleTime: 0,
    gcTime: 0,
    refetchOnWindowFocus: false,
    placeholderData: keepPreviousData,
    retry: retryInsights,
  });
  const preferences = useInsightsPreferences(true, 60_000).data;
  const found = preview.data;
  return (
    <DeletionDialog
      testId="delete-analytics-dialog"
      title="Delete all your analytics?"
      description="Everything Insights worked out, stored and published about you goes: finished reports, files, shares, links, your public page, cards and achievements. This can’t be undone."
      confirmLabel="Delete all my analytics"
      waiting={!found || preview.isPlaceholderData || preview.isFetching}
      send={(options) => deletingApi.removeAnalytics(dashboards, options)}
      onDone={() => {
        void forgetAnswers(); // what this browser kept for reading offline
        void queryClient.invalidateQueries({ queryKey: insightsKeys.all });
        toast.success("Your analytics are deleted", { description: "Your listening history stays." });
      }}
      onClose={onClose}
    >
      <div className="flex items-start gap-2">
        <Checkbox id={box} checked={dashboards} onCheckedChange={(on) => setDashboards(on === true)} className="mt-0.5" data-testid="delete-dashboards" />
        <Label htmlFor={box} className="block leading-normal font-normal">
          Also what I built: dashboards, reports, saved filters and card designs
        </Label>
      </div>
      {preview.isError ? (
        <ErrorState error={preview.error} title="Couldn’t look up what would go" onRetry={() => void preview.refetch()} />
      ) : found ? (
        <div className="grid gap-3" aria-busy={preview.isFetching}>
          {found.also.some((a) => a.count > 0) ? <AlsoGoes title="What goes" also={found.also} /> : <p>There is nothing like that of yours right now.</p>}
          <WhatStays stays={found.stays} backups={found.backups} downloaded={found.downloaded_files} />
          <Listed title="Afterwards">
            <li>Your Insights settings start over. What you turned off stays off (Insights, achievements, what may be recorded), and your taste profile keeps the day it begins on.</li>
            {preferences?.achievements !== false && (
              <li>
                Achievements come back with the next count, because they’re worked out from your history.
                {insightsPageBuilt("achievements") && (
                  <>
                    {" "}
                    To stop that, turn them off in{" "}
                    <Link href={INSIGHTS_SETTINGS} className={LINK}>
                      Insights’ settings
                    </Link>{" "}
                    first.
                  </>
                )}
              </li>
            )}
          </Listed>
        </div>
      ) : (
        <LoadingRegion label="Looking up what would go">
          <ListSkeleton rows={2} />
        </LoadingRegion>
      )}
    </DeletionDialog>
  );
}

export function AnalyticsData() {
  const [asking, setAsking] = useState(false);
  return (
    <SettingsSection
      id="analytics"
      title="What Insights keeps about you"
      description="Finished reports, files, shares, links, your public page, cards, achievements and what was recommended to you. All of it can go without touching your listening history."
    >
      <div>
        <Button variant="outline" className={cn(WRAPS, "text-destructive hover:text-destructive")} onClick={() => setAsking(true)} data-testid="delete-analytics">
          <Trash2 aria-hidden /> Delete all my analytics
        </Button>
      </div>
      <ul className="grid gap-1 text-sm text-pretty text-muted-foreground">
        {insightsPageBuilt("taste") && (
          <li>
            Only your taste is wrong?{" "}
            <Link href="/insights/taste" className={LINK}>
              Start your taste profile over
            </Link>{" "}
            from a day you choose. Nothing is deleted for that.
          </li>
        )}
        <li>
          The names of your devices, playback problems and what was recommended to you are kept only if you want:{" "}
          <Link href={`${INSIGHTS_SETTINGS}#privacy`} className={LINK}>
            Choose what is recorded
          </Link>
          .
        </li>
      </ul>
      {asking && <DeleteAnalytics onClose={() => setAsking(false)} />}
    </SettingsSection>
  );
}
