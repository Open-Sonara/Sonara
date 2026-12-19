"use client";

/**
 * Sonara Insights (Phase 43), W5: "How long it's kept" in Settings → Privacy (`GET /insights/retention`): the limits of this
 * server, what no longer works for what is older, and what they already took of one's own history. Left out while Insights
 * is off: the server says nothing about it then.
 */
import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { SettingsSection } from "@/components/settings/settings-section";
import { ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { insightsOff, retryInsights } from "@/lib/insights/api";
import { INSIGHTS_SETTINGS } from "@/lib/insights/nav";
import { deletingApi, deletingKeys, keptText, type Retention, type RetentionRule } from "@/lib/insights/w5/deleting";
import { useInsightsOn } from "@/lib/insights/w5/use-choices";
import { formatDay } from "@/lib/stats/stats";
import { cn } from "@/lib/utils";

const LINK = "rounded-sm font-medium text-foreground underline underline-offset-4 outline-none focus-visible:ring-2 focus-visible:ring-ring";

function Rule({ rule }: { rule: RetentionRule }) {
  return (
    <li className="grid min-w-0 gap-1 py-3 text-sm first:pt-0 last:pb-0" data-testid={`kept-${rule.key}`}>
      <div className="flex min-w-0 flex-wrap items-baseline justify-between gap-x-4">
        <h3 className="min-w-0 font-medium">{rule.label}</h3>
        <p className={cn("tabular-nums", rule.days === null && "text-muted-foreground")}>{keptText(rule.days)}</p>
      </div>
      {/* Kept for good, nothing is ever older. */}
      {rule.days !== null && rule.after.length > 0 && (
        <div className="grid gap-1 text-pretty text-muted-foreground">
          <p>For what is older these no longer work:</p>
          <ul className="grid list-disc gap-0.5 pl-4">
            {rule.after.map((a) => (
              <li key={a}>{a}</li>
            ))}
          </ul>
        </div>
      )}
      {rule.days !== null && rule.stays && <p className="text-pretty text-muted-foreground">{rule.stays}</p>}
    </li>
  );
}

/** What the limits have done to this person's history so far. */
function Mine({ mine }: { mine: Retention["mine"] }) {
  const { summarized_before: summed, details_before: thinned } = mine;
  if (!summed && !thinned) return null;
  return (
    <div className="grid gap-1 text-sm text-pretty" data-testid="kept-mine">
      {summed && <p>Your plays from before {formatDay(summed)} are only kept as sums per day. All your totals stay what they were.</p>}
      {thinned && <p>Of your plays from before {formatDay(thinned)} Sonara doesn’t keep the device, pauses and jumps.</p>}
    </div>
  );
}

export function KeptHowLong() {
  const on = useInsightsOn();
  const query = useQuery({ queryKey: deletingKeys.retention, queryFn: deletingApi.retention, enabled: on, staleTime: 60_000, retry: retryInsights });
  if (!on || insightsOff(query.error)) return null;
  return (
    <SettingsSection id="kept" title="How long it’s kept" description="The same for everybody on this server. Your listening history itself is yours: you can delete it above at any time.">
      {query.isPending ? (
        <LoadingRegion label="Loading how long it’s kept">
          <ListSkeleton rows={4} />
        </LoadingRegion>
      ) : query.isError ? (
        <ErrorState error={query.error} title="Couldn’t load how long it’s kept" onRetry={() => void query.refetch()} />
      ) : (
        <>
          <Mine mine={query.data.mine} />
          <ul className="grid min-w-0 divide-y">
            {query.data.rules.map((rule) => (
              <Rule key={rule.key} rule={rule} />
            ))}
          </ul>
          {query.data.may_change && (
            <p className="text-sm">
              <Link href={`${INSIGHTS_SETTINGS}#retention`} className={LINK}>
                Change these limits
              </Link>{" "}
              <span className="text-muted-foreground">for everybody on this server.</span>
            </p>
          )}
        </>
      )}
    </SettingsSection>
  );
}
