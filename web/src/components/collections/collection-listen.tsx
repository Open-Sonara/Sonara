"use client";

import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useId, useState } from "react";
import { CollectionActions } from "@/components/library/collection-actions";
import { SelectField } from "@/components/ui/fields";
import { Label } from "@/components/ui/label";
import { errorMessage } from "@/lib/api/errors";
import { experienceApi, experienceKeys, LISTEN_LABELS, LISTEN_MODES, type ListenMode } from "@/lib/collections/experience";
import type { Collection } from "@/lib/collections/types";

const MODE_OPTIONS = LISTEN_MODES.map((mode) => ({ value: mode, label: LISTEN_LABELS[mode].label }));

/**
 * Play, shuffle or add a collection's available recordings, in one of the listening modes (§51.29). The server builds
 * the list from owned recordings that can play now; the normal player, queue and streaming do the rest.
 */
export function CollectionListen({ collection }: { collection: Collection }) {
  const modeId = useId();
  const [mode, setMode] = useState<ListenMode>("in_order");
  const listen = useQuery({
    queryKey: experienceKeys.listen(collection.id, mode),
    queryFn: () => experienceApi.listen(collection.id, mode),
    placeholderData: keepPreviousData,
  });
  const tracks = listen.data?.mode === mode ? listen.data.tracks : [];
  const context = { type: "collection", id: collection.id };
  return (
    <section aria-label="Listen" className="grid min-w-0 gap-2" data-testid="collection-listen">
      <div className="flex min-w-0 flex-wrap items-end gap-3">
        <CollectionActions
          tracks={tracks}
          context={context}
          label={collection.name}
          addPayload={{ track_ids: tracks.map((t) => t.id) }}
          disabled={listen.isPending || tracks.length === 0}
        />
        <div className="grid min-w-48 gap-1">
          <Label htmlFor={modeId} className="text-xs text-muted-foreground">
            Listening mode
          </Label>
          <SelectField id={modeId} value={mode} onValueChange={setMode} options={MODE_OPTIONS} className="h-11" data-testid="collection-listen-mode" />
        </div>
      </div>
      <p className="text-sm text-muted-foreground" aria-live="polite" data-testid="collection-listen-summary">
        {listen.isPending ? (
          "Loading what can play…"
        ) : listen.isError ? (
          errorMessage(listen.error, "Couldn’t load the recordings to play.")
        ) : (
          <>
            {LISTEN_LABELS[mode].description}{" "}
            {listen.data.total > 0
              ? `${listen.data.total.toLocaleString("en-US")} recording${listen.data.total === 1 ? "" : "s"} to play${listen.data.truncated ? ` (the first ${tracks.length.toLocaleString("en-US")} are queued)` : ""}.`
              : (listen.data.message ?? "Nothing in this collection can play yet.")}
            {listen.data.skipped_unavailable > 0 && ` ${listen.data.skipped_unavailable.toLocaleString("en-US")} can’t play right now and ${listen.data.skipped_unavailable === 1 ? "is" : "are"} left out.`}
          </>
        )}
      </p>
    </section>
  );
}
