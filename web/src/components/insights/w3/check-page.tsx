"use client";

/**
 * Sonara Insights (Phase 43): `/insights/library/tracks?check=…` and `/insights/quality/tracks?check=…`: the tracks a check
 * found, what can be done about them, and the order they're in.
 */
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useMemo } from "react";
import { PageIntro } from "@/components/settings/settings-section";
import { SelectField } from "@/components/ui/fields";
import { keepPeriod } from "@/lib/insights/period";
import { LIBRARY_TABS } from "@/lib/insights/w3/details";
import { checkSource, useTrackPages } from "@/lib/insights/w3/hooks";
import type { LibraryItems } from "@/lib/insights/w3/types";
import { BackLink, LINK, Quiet } from "./parts";
import { perTrack, Repairs } from "./repairs";
import { TrackPages } from "./track-pages";
import { useAddress } from "./use-details";

/** The tab of the library that leads to a check. */
function libraryTabOf(group: string | undefined, check: string | null): { href: string; label: string } {
  const tab = check === "recently_added" ? "contents" : group === "usage" || group === "suggestions" ? "played" : "completeness";
  return { href: LIBRARY_TABS[tab].href, label: `Library: ${LIBRARY_TABS[tab].label}` };
}

export function CheckTracks({ home }: { home: "library" | "quality" }) {
  const params = useSearchParams();
  const { change } = useAddress();
  const check = params.get("check");
  const sort = params.get("sort");
  const source = useMemo(() => (check ? checkSource({ check, ...(sort ? { sort } : {}) }) : null), [check, sort]);
  // The same question as the list's, for the heading.
  const first = useTrackPages(source).data?.pages[0].more;
  const back = home === "quality" ? { href: "/insights/quality", label: "Quality" } : libraryTabOf(first?.check.group, check);
  return (
    <div className="grid min-w-0 grid-cols-1 gap-5" data-testid="insights-check">
      <BackLink href={`${back.href}${keepPeriod(params)}`}>{back.label}</BackLink>
      {!source ? (
        <Quiet>This address names no check. Choose one on the {back.label} page.</Quiet>
      ) : (
        <>
          <PageIntro title={first?.check.label ?? "Tracks"} description={first?.check.sentence} />
          <TrackPages<LibraryItems>
            source={source}
            label={first?.check.label ?? "Tracks"}
            contextId={`check:${check}`}
            empty="There are none right now."
            order={
              first && first.sorts.length > 1 ? (
                <SelectField aria-label="Order" className="h-9 w-auto max-w-full min-w-44" value={first.sort} onValueChange={(next) => change({ sort: next })} options={first.sorts.map((s) => ({ value: s.id, label: s.label }))} />
              ) : undefined
            }
            below={
              first?.repairs.some((r) => r.available && perTrack(r))
                ? (track) => (
                    <Link href={`/tracks/${track.id}`} className={`${LINK} inline-flex min-h-6 items-center text-xs`} aria-label={`Open the track ${track.title}`}>
                      Open the track
                    </Link>
                  )
                : undefined
            }
          >
            {({ total, more }) => total !== 0 && <Repairs repairs={more.repairs} source={source} total={total} />}
          </TrackPages>
        </>
      )}
    </div>
  );
}
