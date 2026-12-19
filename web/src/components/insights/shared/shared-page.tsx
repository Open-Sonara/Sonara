"use client";

/**
 * Sonara Insights (Phase 43, 58.40 and 58.41), W5: the center's page for cards and for everything that is shared:
 *
 *   /insights/shared                          making cards, one's designs, cards that are kept
 *     ?make=<kind>&subject=<id>&period=…      the same, with that card to begin with (an achievement's, a Blend's)
 *     ?card=<id>                              one kept card (Sonara Flow's notifications lead here)
 *     ?view=sharing                           one's shares, links and cards on other websites
 *     ?view=with-me, ?share=<id>              what others share; one of them
 *     ?view=profile                           the public profile
 *     ?dashboard=<id>, ?report=<id>, ?run=<id>   the dialog that shares it, opened over one's shares
 */
import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useEffect, useRef } from "react";
import { EmptyState, ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { isApiError } from "@/lib/api/errors";
import { useInsightsStatus } from "@/lib/insights/use-insights";
import { toShareApi } from "@/lib/insights/w5/api";
import { askFromAddress } from "@/lib/insights/w5/cards";
import { sharingKeys } from "@/lib/insights/w5/keys";
import { cn } from "@/lib/utils";
import { CardMaker } from "../cards/card-maker";
import { MyDesigns } from "../cards/designs";
import { KeptCards, KeptCardView } from "../cards/kept-cards";
import { Note } from "../parts";
import { ProfilePage } from "../profile/profile-page";
import { ShareDialog, type ShareTarget } from "../share-dialog";
import { MyShares } from "./my-shares";
import { SharedWithMeList, SharedWithMeView } from "./with-me";

const HOME = "/insights/shared";
const VIEWS = [
  { key: "cards", href: HOME, label: "Cards", about: "A picture with one of your statistics, to keep, download or share. Nobody sees it before you share it." },
  { key: "sharing", href: `${HOME}?view=sharing`, label: "What you share", about: "What others can see, and until when. Stopping works at once." },
  { key: "with-me", href: `${HOME}?view=with-me`, label: "Shared with me", about: "Reports, dashboards and cards other people here share with you." },
  { key: "profile", href: `${HOME}?view=profile`, label: "Public profile", about: "A page with the statistics you choose, for people without an account here." },
] as const;
type View = (typeof VIEWS)[number]["key"];

const TO_SHARE = ["dashboard", "report", "run"] as const;
type ToShare = (typeof TO_SHARE)[number];

/** Which part an address is about. */
export function viewOf(address: { get(name: string): string | null }): View {
  if (address.get("share")) return "with-me";
  if (TO_SHARE.some((k) => address.get(k))) return "sharing";
  const asked = address.get("view");
  return VIEWS.find((v) => v.key === asked)?.key ?? "cards";
}

function Views({ active }: { active: View }) {
  const list = useRef<HTMLUListElement>(null);
  useEffect(() => {
    // On a phone the list is wider than the page: the part that is open has to be in sight (without moving the page).
    const [row, link] = [list.current, list.current?.querySelector<HTMLElement>("[aria-current]")];
    if (!row || !link) return;
    const [outer, inner] = [row.getBoundingClientRect(), link.getBoundingClientRect()];
    if (inner.left < outer.left) row.scrollLeft += inner.left - outer.left - 16;
    else if (inner.right > outer.right) row.scrollLeft += inner.right - outer.right + 16;
  }, [active]);
  return (
    <nav aria-label="Sharing" className="min-w-0 border-b print:hidden">
      <ul ref={list} className="scrollbar-thin -mx-4 flex gap-1 overflow-x-auto px-4 pb-2 md:mx-0 md:px-0">
        {VIEWS.map((v) => (
          <li key={v.key}>
            <Link
              href={v.href}
              aria-current={v.key === active ? "page" : undefined}
              className={cn(
                "flex h-9 shrink-0 items-center rounded-lg px-2.5 text-sm font-medium whitespace-nowrap outline-none transition-colors focus-visible:ring-2 focus-visible:ring-ring",
                v.key === active ? "bg-accent text-foreground" : "text-muted-foreground hover:bg-accent/60 hover:text-foreground",
              )}
            >
              {v.label}
            </Link>
          </li>
        ))}
      </ul>
    </nav>
  );
}

async function targetOf(kind: ToShare, id: string): Promise<ShareTarget> {
  if (kind === "dashboard") {
    const found = await toShareApi.dashboard(id);
    return { kind, name: found.name, dashboardId: found.id };
  }
  if (kind === "report") {
    const found = await toShareApi.report(id);
    return { kind, name: found.name, runId: found.last_good_run?.id ?? null, reportId: found.id };
  }
  const found = await toShareApi.run(id);
  return { kind: "report", name: found.title, runId: found.id, reportId: found.report_id };
}

/** Shares something another page linked here for. */
function ShareFromAddress({ kind, id, onDone }: { kind: ToShare; id: string; onDone: () => void }) {
  const allowed = useInsightsStatus().data?.can_create; // undefined: not known yet
  const target = useQuery({ queryKey: sharingKeys.toShare(kind, id), queryFn: () => targetOf(kind, id), enabled: allowed === true, retry: false });
  if (allowed === false) return <Note testId="share-no-permission">You need the insights.use permission to share something. An administrator can give it to your role.</Note>;
  if (target.isPending)
    return (
      <LoadingRegion label="Opening what you want to share">
        <ListSkeleton rows={1} />
      </LoadingRegion>
    );
  if (target.isError) {
    const gone = isApiError(target.error) && target.error.status === 404;
    return gone ? <Note testId="share-gone">What you wanted to share isn’t there any more.</Note> : <ErrorState error={target.error} title="Couldn’t open what you want to share" onRetry={() => void target.refetch()} />;
  }
  return <ShareDialog target={target.data} open onOpenChange={(open) => !open && onDone()} />;
}

function Cards({ card, start }: { card: string | null; start: ReturnType<typeof askFromAddress> }) {
  const router = useRouter();
  if (card) return <KeptCardView key={card} id={card} onGone={() => router.replace(HOME)} />;
  return (
    <div className="grid min-w-0 gap-10">
      <CardMaker key={JSON.stringify(start)} start={start ?? undefined} />
      <MyDesigns />
      <KeptCards />
    </div>
  );
}

export function SharedPage() {
  const address = useSearchParams();
  const router = useRouter();
  const status = useInsightsStatus().data;
  const view = viewOf(address);
  const { label, about } = VIEWS.find((v) => v.key === view)!;
  const card = address.get("card");
  const share = address.get("share");
  const asked = TO_SHARE.map((kind) => ({ kind, id: address.get(kind) })).find((a) => a.id);
  const start = askFromAddress(address);
  const nothingYet = status !== undefined && status.history.first_day === null;
  return (
    <div className="grid min-w-0 gap-6" data-testid="insights-shared">
      <Views active={view} />
      {/* One card or one share has a heading of its own; this one then only names the part for screen readers. */}
      <div className={(view === "cards" && card) || share ? "sr-only" : "grid gap-0.5 print:hidden"}>
        <h2 className="text-lg font-semibold tracking-tight">{label}</h2>
        <p className="text-sm text-pretty text-muted-foreground">{about}</p>
      </div>
      {view === "cards" && (nothingYet && !card ? <EmptyState title="Nothing played yet" description="A card shows your listening. Play some music and come back." /> : <Cards card={card} start={start} />)}
      {view === "sharing" && (
        <>
          {asked?.id && <ShareFromAddress key={asked.id} kind={asked.kind} id={asked.id} onDone={() => router.replace(`${HOME}?view=sharing`)} />}
          <MyShares />
        </>
      )}
      {view === "with-me" && (share ? <SharedWithMeView key={share} id={share} /> : <SharedWithMeList />)}
      {view === "profile" && <ProfilePage />}
    </div>
  );
}
