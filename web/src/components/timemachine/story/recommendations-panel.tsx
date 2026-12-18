"use client";

/**
 * Sonara Time Machine (Phase 41), W3: nostalgia recommendations for a period, in five modes. "Authentic memories" are
 * only what was played then; the other modes are suggestions, said so above the list and on every row, each with its
 * reason. Recordings outside the library are references: the only action is adding one to your wishlist (the
 * wishlist's own route), never a download.
 */
import { useMutation, useQuery } from "@tanstack/react-query";
import { Heart } from "lucide-react";
import { useId, useState } from "react";
import { toast } from "sonner";
import { CoverageNote } from "@/components/timemachine/shared/coverage-note";
import { ItemActions } from "@/components/timemachine/shared/item-actions";
import { ItemList } from "@/components/timemachine/shared/item-list";
import { Button } from "@/components/ui/button";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { ListSkeleton, ErrorState } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { discoveryApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { useShown } from "@/lib/insights/use-shown";
import { retryUnlessDisabled } from "@/lib/timemachine/api";
import { evidenceSummary, type TimeMachineItem } from "@/lib/timemachine/items";
import { RECOMMENDATION_MODES, recommendationKeys, recommendationsApi, releaseNote, wishlistBody, type RecommendationMode } from "@/lib/timemachine/recommendations";

function WishlistButton({ item }: { item: TimeMachineItem }) {
  const [added, setAdded] = useState(false);
  const body = wishlistBody(item);
  const add = useMutation({
    mutationFn: () => discoveryApi.addWishlist(body as NonNullable<typeof body>),
    onSuccess: () => {
      setAdded(true);
      toast.success("Added to your wishlist");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t add it to your wishlist.")),
  });
  if (!body) return null;
  const name = item.reference?.title ?? "this recording";
  return (
    <Button variant="ghost" size="sm" onClick={() => add.mutate()} disabled={added || add.isPending} aria-label={added ? `On your wishlist: ${name}` : `Add to wishlist: ${name}`}>
      <Heart aria-hidden /> {added ? "On your wishlist" : "Add to wishlist"}
    </Button>
  );
}

export function RecommendationsPanel({ period, name }: { period: string; name: string }) {
  const titleId = useId();
  const [mode, setMode] = useState<RecommendationMode>("authentic");
  const list = useQuery({ queryKey: recommendationKeys.list(period, mode, 50), queryFn: () => recommendationsApi.get(period, mode, 50), retry: retryUnlessDisabled });
  const info = RECOMMENDATION_MODES.find((m) => m.mode === mode);
  const suggestions = mode !== "authentic";
  const label = `${info?.label ?? "Recommendations"} for ${name}`;
  const shown = useShown("time_machine", suggestions && list.data ? mode : null, list.data);
  return (
    <section ref={shown} aria-labelledby={titleId} className="grid min-w-0 gap-3 rounded-2xl border bg-card p-4" data-testid="timemachine-recommendations">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 id={titleId} className="text-base font-semibold tracking-tight">
          Listen back
        </h3>
        {suggestions && <ToneBadge tone="neutral">Suggestions, not memories</ToneBadge>}
      </div>
      <FormField label="Show" hint={info?.description} className="max-w-sm">
        {(control) => <SelectField {...control} value={mode} onValueChange={setMode} options={RECOMMENDATION_MODES.map((m) => ({ value: m.mode, label: m.label }))} />}
      </FormField>
      {suggestions && <p className="text-sm text-muted-foreground">Sonara picked these for this period; you didn’t necessarily play them. Each says why it’s here.</p>}
      {list.isPending ? (
        <ListSkeleton rows={4} />
      ) : list.isError ? (
        <ErrorState error={list.error} title="Couldn’t load these" onRetry={() => void list.refetch()} />
      ) : (
        <>
          <CoverageNote coverage={list.data.coverage} warnings={list.data.warnings} />
          {list.data.notes.length > 0 && (
            <ul className="grid gap-1 text-sm text-muted-foreground" aria-label="Notes">
              {list.data.notes.map((n) => (
                <li key={n.code}>{n.message}</li>
              ))}
            </ul>
          )}
          {list.data.items.length > 0 && <ItemActions items={list.data.items} label={label} contextId={`recommendations:${period}:${mode}`} playlistName={label} />}
          <ItemList
            items={list.data.items}
            label={label}
            contextId={`recommendations:${period}:${mode}`}
            evidence={(item) => [evidenceSummary(item, { period: name }), releaseNote(item)].filter(Boolean).join(" · ") || null}
            referenceActions={(item) => <WishlistButton item={item} />}
            hidden={list.data.hidden}
            empty={<p className="text-sm text-muted-foreground">{suggestions ? "Nothing to suggest for this period in this mode." : "No counted plays in this period."}</p>}
          />
        </>
      )}
    </section>
  );
}
