"use client";

/**
 * Sonara Quality (Phase 36), QX: the compared assets' spectrograms (QA's `GET /audio-files/{id}/spectrogram`),
 * requested only when asked for (rendering one is real work). A cached image shows at once; otherwise Sonara renders
 * it as a quality job and the image appears when it's done. Each image has a text description.
 */
import { useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { assetLetter, assetSummary, type CompareAsset, experienceKeys, fetchSpectrogram } from "@/lib/quality/experience";

function Spectrogram({ asset, index }: { asset: CompareAsset; index: number }) {
  const id = asset.audio_file_id;
  const image = useQuery({
    queryKey: experienceKeys.spectrogram(id),
    queryFn: ({ signal }) => fetchSpectrogram(id, signal),
    refetchInterval: (query) => (query.state.data?.kind === "rendering" ? 3000 : false),
    gcTime: 0,
    retry: false,
  });
  const url = image.data?.kind === "image" ? image.data.url : null;
  useEffect(() => {
    return () => {
      if (url) URL.revokeObjectURL(url);
    };
  }, [url]);
  const cutoff = asset.spectrogram.cutoff_hz.value;
  const description = [
    `Spectrogram of ${assetLetter(index)} (${assetSummary(asset)}): time from left to right, frequency from bottom to top, brighter is louder.`,
    cutoff ? `Energy reaches about ${(cutoff / 1000).toFixed(1)} kHz (estimated).` : null,
    asset.spectrogram.summary,
  ]
    .filter(Boolean)
    .join(" ");
  return (
    <figure className="grid min-w-0 gap-1.5" data-testid="compare-spectrogram">
      <figcaption className="text-sm font-medium">
        {assetLetter(index)} <span className="font-normal text-muted-foreground">· {assetSummary(asset)}</span>
      </figcaption>
      {image.isPending || image.data?.kind === "rendering" ? (
        <div className="grid gap-1">
          <Skeleton className="aspect-[4/1] w-full rounded-lg" />
          <p className="text-xs text-muted-foreground" aria-live="polite">
            {image.data?.kind === "rendering" ? "Rendering the spectrogram…" : "Loading…"}
          </p>
        </div>
      ) : image.isError ? (
        <p className="text-sm text-destructive">{image.error instanceof Error ? image.error.message : "The spectrogram couldn’t be loaded."}</p>
      ) : (
        url && (
          // eslint-disable-next-line @next/next/no-img-element -- an object URL of a PNG the API rendered
          <img src={url} alt={description} className="w-full rounded-lg border bg-black" />
        )
      )}
    </figure>
  );
}

export function Spectrograms({ assets }: { assets: CompareAsset[] }) {
  const [open, setOpen] = useState(false);
  const shown = assets.map((a, i) => ({ a, i })).filter(({ a }) => a.spectrogram.available && a.status !== "missing");
  if (shown.length === 0) return null;
  return (
    <section aria-labelledby="compare-spectrograms-title" className="grid min-w-0 gap-3 rounded-2xl border bg-card p-4" data-testid="compare-spectrograms">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 id="compare-spectrograms-title" className="text-base font-semibold">
          Spectrograms
        </h2>
        <Button variant="outline" aria-expanded={open} onClick={() => setOpen((o) => !o)}>
          {open ? "Hide spectrograms" : "Show spectrograms"}
        </Button>
      </div>
      {open && (
        <>
          <p className="text-xs text-muted-foreground">A spectrogram shows where the energy is. A sharp cut-off well below the others can point to a lossy source, but it doesn’t say which version sounds better.</p>
          <div className="grid gap-4">
            {shown.map(({ a, i }) => (
              <Spectrogram key={a.audio_file_id} asset={a} index={i} />
            ))}
          </div>
        </>
      )}
    </section>
  );
}
