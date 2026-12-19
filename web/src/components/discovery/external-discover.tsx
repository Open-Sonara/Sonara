"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { EyeOff, Globe, RefreshCw } from "lucide-react";
import Link from "next/link";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState, ErrorState } from "@/components/ui/states";
import { discoveryApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import type { DiscoveryCandidate, DiscoverySection, ExternalDiscover as ExternalDiscoverData } from "@/lib/api/types";
import { GENRE_SECTIONS, missingSections, sectionHeading, sourceNames } from "@/lib/discovery/external";
import { useShown } from "@/lib/insights/use-shown";
import { formatRelativeTime } from "@/lib/utils/format";
import { CandidateCard, useCandidateActions, usePreview } from "./external-items";

export const EXTERNAL_KEY = ["discover", "external"] as const;

function SectionItems({ section, made, preview, actions }: { section: DiscoverySection; made: string | null; preview: ReturnType<typeof usePreview>; actions: ReturnType<typeof useCandidateActions> }) {
  const shown = useShown("discover", section.id, made);
  return (
    <div ref={shown} className="grid grid-cols-2 gap-x-4 gap-y-6 sm:grid-cols-3 lg:grid-cols-4 xl:grid-cols-5">
      {section.items.map((c) => (
        <CandidateCard key={c.id} c={c} preview={preview} actions={actions} />
      ))}
    </div>
  );
}

/** Discover's second half: music that isn't in your library yet, from enabled services, with reasons and sources. */
export function ExternalDiscover() {
  const queryClient = useQueryClient();
  const data = useQuery({
    queryKey: EXTERNAL_KEY,
    queryFn: discoveryApi.external,
    // Still being prepared: look again shortly.
    refetchInterval: (q) => (q.state.data && q.state.data.enabled && q.state.data.sources.length > 0 && !q.state.data.generated_at ? 5000 : false),
  });
  const preview = usePreview();
  const actions = useCandidateActions((gone: DiscoveryCandidate) =>
    queryClient.setQueryData<ExternalDiscoverData>(EXTERNAL_KEY, (old) =>
      old ? { ...old, sections: old.sections.map((s) => ({ ...s, items: s.items.filter((i) => i.recording.id !== gone.recording.id) })) } : old,
    ),
  );
  const sources = useQuery({ queryKey: ["discover", "sources"], queryFn: discoveryApi.sources, staleTime: 300_000 });
  const hideGenre = useMutation({
    mutationFn: (genre: string) => discoveryApi.feedback({ subject: "genre", key: genre, action: "hide", label: genre }),
    onSuccess: (_, genre) => {
      toast.success(`Music in ${genre} won’t be suggested again. Undo it in Settings → Discovery.`);
      void queryClient.invalidateQueries({ queryKey: EXTERNAL_KEY });
      void queryClient.invalidateQueries({ queryKey: ["discover", "feedback"] });
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t hide the genre.")),
  });
  const missing = missingSections(sources.data?.signals);
  const refresh = useMutation({
    mutationFn: discoveryApi.refresh,
    onSuccess: (r) => {
      toast[r.queued ? "success" : "info"](r.queued ? "Refreshing your suggestions in the background." : "They were refreshed a few minutes ago; try again later.");
      if (r.queued) void queryClient.invalidateQueries({ queryKey: EXTERNAL_KEY });
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t refresh the suggestions.")),
  });
  const d = data.data;
  const names = d ? sourceNames(d.sources) : "";
  return (
    <section aria-labelledby="external-title" className="grid min-w-0 gap-6" data-testid="external-discover">
      <div className="flex flex-wrap items-end justify-between gap-2">
        <div className="grid gap-0.5">
          <h2 id="external-title" className="flex items-center gap-2 text-xl font-semibold tracking-tight">
            <Globe className="size-5 text-muted-foreground" aria-hidden /> New to you{names ? ` · from ${names}` : ""}
          </h2>
          <p className="text-sm text-muted-foreground text-pretty">
            Music that isn’t in your library, from the services you enabled. Your taste is read from your own listening; nothing is sent to them.
            {d?.generated_at ? ` Updated ${formatRelativeTime(d.generated_at)}.` : ""}
          </p>
          {d?.enabled && missing.length > 0 && (
            <p className="text-xs text-muted-foreground text-pretty" data-testid="external-missing-sections">
              Not available here: {missing.join(", ")}. They need Last.fm, which an administrator turns on with its API key.
            </p>
          )}
        </div>
        {d?.enabled && d.sources.length > 0 && (
          <Button variant="outline" size="sm" onClick={() => refresh.mutate()} disabled={refresh.isPending}>
            <RefreshCw aria-hidden /> Refresh
          </Button>
        )}
      </div>
      {data.isPending ? (
        <Skeleton className="h-64" />
      ) : data.isError ? (
        <ErrorState error={data.error} title="Couldn’t load suggestions from services" onRetry={() => void data.refetch()} />
      ) : !d!.enabled ? (
        <EmptyState
          icon={Globe}
          title="Suggestions from services are off"
          description="Turn them on in Settings → Discovery."
          action={
            <Button asChild variant="outline">
              <Link href="/settings/discovery">Discovery settings</Link>
            </Button>
          }
        />
      ) : d!.sources.length === 0 ? (
        <EmptyState
          icon={Globe}
          title="No music service is enabled"
          description="Enable a music service in Settings → Integrations to get suggestions of new music."
          action={
            <Button asChild variant="outline">
              <Link href="/settings/integrations">Integrations</Link>
            </Button>
          }
        />
      ) : !d!.generated_at ? (
        <p role="status" className="rounded-xl border border-dashed p-4 text-sm text-muted-foreground" data-testid="external-preparing">
          Preparing your suggestions…
        </p>
      ) : d!.sections.every((s) => s.items.length === 0) ? (
        <p className="rounded-xl border border-dashed p-4 text-sm text-muted-foreground">Nothing new right now. Try Refresh later, or add interests in Settings → Discovery.</p>
      ) : (
        d!.sections
          .filter((s) => s.items.length > 0)
          .map((s) => (
            <section key={s.id} aria-labelledby={`ext-${s.id}`} className="grid min-w-0 gap-3" data-testid="external-section">
              <div className="flex flex-wrap items-end justify-between gap-2">
                <div className="grid gap-0.5">
                  <h3 id={`ext-${s.id}`} className="text-lg font-semibold tracking-tight">
                    {sectionHeading(s)}
                  </h3>
                  {s.subtitle && <p className="text-sm text-muted-foreground">{s.subtitle}</p>}
                </div>
                {GENRE_SECTIONS.has(s.section) && s.seed && (
                  <Button variant="ghost" size="sm" onClick={() => hideGenre.mutate(s.seed!)} disabled={hideGenre.isPending}>
                    <EyeOff aria-hidden /> Hide {s.seed}
                  </Button>
                )}
              </div>
              <SectionItems section={s} made={d!.generated_at} preview={preview} actions={actions} />
            </section>
          ))
      )}
    </section>
  );
}
