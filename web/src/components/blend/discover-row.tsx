"use client";

/**
 * Sonara Blend (Phase 42), W1: the row on Discover: your open Blends and the invitations waiting for you. Nothing at all
 * while there are neither, while Blend is off or when it can't be loaded (Discover has more to show).
 */
import { useQuery } from "@tanstack/react-query";
import { Blend as BlendIcon, Mail } from "lucide-react";
import Link from "next/link";
import { blendsApi, retryBlends } from "@/lib/blend/api";
import { blendKeys } from "@/lib/blend/keys";
import { BLENDS_HOME, blendHref, blendPageBuilt } from "@/lib/blend/nav";
import { peopleApi, peopleKeys } from "@/lib/blend/people";
import { peopleText } from "@/lib/blend/use-blends";
import { BlendCover } from "./blend-parts";

export function BlendDiscoverRow() {
  const blends = useQuery({ queryKey: [...blendKeys.list, "discover"], queryFn: () => blendsApi.list({ status: "open", limit: 12 }), retry: retryBlends, staleTime: 60_000 });
  const invitations = useQuery({ queryKey: peopleKeys.mine, queryFn: peopleApi.mine, retry: retryBlends });
  const items = blends.data?.items ?? [];
  const waiting = invitations.data?.items.length ?? 0;
  if (items.length === 0 && waiting === 0) return null;
  return (
    <section aria-labelledby="discover-blends-title" className="grid min-w-0 gap-3" data-testid="discover-blends">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h2 id="discover-blends-title" className="flex items-center gap-2 text-xl font-semibold tracking-tight">
          <BlendIcon className="size-5 text-muted-foreground" aria-hidden /> Blends
        </h2>
        <Link href={BLENDS_HOME} className="rounded-sm text-sm font-medium text-muted-foreground underline-offset-4 outline-none hover:text-foreground hover:underline focus-visible:ring-2 focus-visible:ring-ring">
          All Blends
        </Link>
      </div>
      {waiting > 0 && (
        <Link
          href={blendPageBuilt("invitations") ? "/blends/invitations" : BLENDS_HOME}
          className="flex w-fit items-center gap-2 rounded-lg border px-3 py-2 text-sm outline-none hover:bg-muted/50 focus-visible:ring-2 focus-visible:ring-ring"
          data-testid="discover-blend-invitations"
        >
          <Mail className="size-4 text-muted-foreground" aria-hidden />
          {waiting === 1 ? "An invitation to a Blend is waiting" : `${waiting} invitations to Blends are waiting`}
        </Link>
      )}
      {items.length > 0 && (
        <ul className="scrollbar-thin -mx-1 flex gap-4 overflow-x-auto px-1 pb-2">
          {items.map((b) => (
            <li key={b.id} className="w-36 shrink-0 sm:w-40">
              <Link href={blendHref(b.id)} className="group grid gap-2 rounded-lg outline-none focus-visible:ring-2 focus-visible:ring-ring">
                <BlendCover blend={b} size={256} className="aspect-square w-full" />
                <span className="grid gap-0.5">
                  <span className="truncate text-sm font-medium group-hover:underline">{b.name}</span>
                  <span className="truncate text-xs text-muted-foreground">{peopleText(b)}</span>
                </span>
              </Link>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
