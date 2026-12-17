"use client";

/**
 * Sonara Blend (Phase 42): the frame of one Blend's pages (`/blends/[id]…`): its cover, name, type, status and who takes
 * part, and the tabs of the pages that work and have something to show for the person asking (`lib/blend/nav.ts`). Pages
 * inside take the Blend from `useBlend()`; it's fetched again when something changes (`blend.*` events).
 */
import { Blend as BlendIcon } from "lucide-react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { createContext, type ReactNode, useContext } from "react";
import { Button } from "@/components/ui/button";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { isApiError } from "@/lib/api/errors";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { blendsOff } from "@/lib/blend/api";
import { activeBlendHref, BLENDS_HOME, blendHref, canUseBlends, visibleBlendTabs } from "@/lib/blend/nav";
import type { BlendDetail } from "@/lib/blend/types";
import { labelOf, peopleText, useBlendOptions, useBlendQuery } from "@/lib/blend/use-blends";
import { BlendCover, BlendLinks, BlendsAccessNeeded, BlendsOff, BlendStatusBadge } from "./blend-parts";

const BlendContext = createContext<BlendDetail | null>(null);

/** The Blend whose page this is (only inside `/blends/[id]`). */
export function useBlend(): BlendDetail {
  const blend = useContext(BlendContext);
  if (!blend) throw new Error("useBlend() needs the frame of a Blend's page around it");
  return blend;
}

function BlendHeader({ blend }: { blend: BlendDetail }) {
  const type = labelOf(useBlendOptions().data?.types, blend.type);
  return (
    <header className="flex min-w-0 items-center gap-4" data-page-header>
      <BlendCover blend={blend} size={256} className="size-20 sm:size-28" />
      <div className="grid min-w-0 gap-1.5">
        <Link href={BLENDS_HOME} className="w-fit rounded-sm text-xs font-medium text-muted-foreground underline-offset-4 outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring">
          Blends
        </Link>
        <h1 className="text-2xl font-semibold tracking-[-0.02em] text-balance break-words md:text-3xl">{blend.name}</h1>
        <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-sm text-muted-foreground" data-testid="blend-facts">
          <span>{[type && `${type} Blend`, peopleText(blend)].filter(Boolean).join(" · ")}</span>
          <BlendStatusBadge status={blend.status} />
        </div>
      </div>
    </header>
  );
}

export function BlendShell({ id, children }: { id: string; children: ReactNode }) {
  const user = useCurrentUser();
  const allowed = canUseBlends(user);
  return allowed ? <Frame id={id}>{children}</Frame> : <BlendsAccessNeeded />;
}

function Frame({ id, children }: { id: string; children: ReactNode }) {
  const pathname = usePathname();
  const query = useBlendQuery(id);
  if (query.isPending) return <ListSkeleton rows={5} className="pt-6" />;
  if (blendsOff(query.error)) return <BlendsOff />;
  if (query.isError) {
    // 422: the address isn't a Blend's id
    if (isApiError(query.error) && (query.error.status === 404 || query.error.status === 422)) {
      return (
        <EmptyState
          icon={BlendIcon}
          title="This Blend isn’t here"
          description="It was deleted, or you’re not in it."
          action={
            <Button asChild variant="outline">
              <Link href={BLENDS_HOME}>Your Blends</Link>
            </Button>
          }
          className="mt-6"
        />
      );
    }
    return <ErrorState error={query.error} title="Couldn’t load this Blend" onRetry={() => void query.refetch()} className="mt-6" />;
  }
  const blend = query.data;
  const tabs = visibleBlendTabs(blend).map((t) => ({ href: blendHref(blend.id, t.path), label: t.label }));
  return (
    <BlendContext.Provider value={blend}>
      <div className="grid min-w-0 gap-5 pt-4 md:pt-6" data-testid="blend-shell">
        <BlendHeader blend={blend} />
        <BlendLinks label={blend.name} links={tabs} active={activeBlendHref(pathname, tabs.map((t) => t.href), blendHref(blend.id))} />
        <div className="grid min-w-0 content-start gap-6">{children}</div>
      </div>
    </BlendContext.Provider>
  );
}
