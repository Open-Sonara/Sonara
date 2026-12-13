"use client";

/**
 * Sonara Time Machine (Phase 41), W3: the soundtrack of one period (an era or a life chapter). Nothing is made until
 * the person asks: "Make a soundtrack" generates one through the soundtracks API (kept under Soundtracks too), and the
 * page keeps its id in the address so it shows again on return. Large periods are made in the background; the panel
 * follows the job and shows the soundtrack when it's ready. The list plays, saves as a playlist (through the
 * soundtrack's own save, which keeps the order) and can be shared.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Disc3, RefreshCw } from "lucide-react";
import { useEffect, useId, useRef, useState } from "react";
import { toast } from "sonner";
import { ShareButton } from "@/components/timemachine/sharing/share-dialog";
import { CoverageNote } from "@/components/timemachine/shared/coverage-note";
import { ItemActions } from "@/components/timemachine/shared/item-actions";
import { ItemList } from "@/components/timemachine/shared/item-list";
import { Button } from "@/components/ui/button";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { timeMachineApi, timeMachineKeys } from "@/lib/timemachine/api";
import { jobProgressText } from "@/lib/timemachine/format";
import { isJobAnswer, jobMixId, SOUNDTRACK_STRATEGIES, soundtrackApi, soundtrackKeys, soundtrackName, type SoundtrackStrategy } from "@/lib/timemachine/period-soundtrack";

export interface PeriodSoundtrackProps {
  /** The period spec (`era:<id>`, `chapter:<id>`). */
  period: string;
  /** The period's name ("Synthwave era"). */
  name: string;
  /** The soundtrack shown (from the page's address), or null. */
  mixId: string | null;
  onMixId: (id: string | null) => void;
}

const ACTIVE = new Set(["queued", "running", "waiting"]);

function Maker({ period, name, onMixId, note }: Omit<PeriodSoundtrackProps, "mixId"> & { note?: string | null }) {
  const queryClient = useQueryClient();
  const [strategy, setStrategy] = useState<SoundtrackStrategy>("most_played");
  const [jobId, setJobId] = useState<string | null>(null);
  const job = useQuery({
    queryKey: timeMachineKeys.job(jobId ?? "none"),
    queryFn: () => timeMachineApi.job(jobId as string),
    enabled: jobId !== null,
    refetchInterval: (q) => (q.state.data && !ACTIVE.has(q.state.data.status) ? false : 4000),
  });
  const handled = useRef<string | null>(null);
  const finished = job.data && jobId !== null && job.data.id === jobId && !ACTIVE.has(job.data.status) ? job.data : null;
  useEffect(() => {
    if (!finished || handled.current === finished.id) return;
    handled.current = finished.id;
    const made = jobMixId(finished);
    if (made) onMixId(made);
    else toast.error(finished.error || "The soundtrack couldn’t be made.");
  }, [finished, onMixId]);
  const generate = useMutation({
    mutationFn: () => soundtrackApi.generate({ period, strategy, name: soundtrackName(name) }),
    onSuccess: (answer) => {
      void queryClient.invalidateQueries({ queryKey: timeMachineKeys.mixes });
      if (isJobAnswer(answer)) {
        setJobId(answer.job.id);
        return;
      }
      queryClient.setQueryData(soundtrackKeys.mix(answer.mix.id), answer);
      onMixId(answer.mix.id);
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t make the soundtrack.")),
  });
  const description = SOUNDTRACK_STRATEGIES.find((s) => s.strategy === strategy)?.description;
  const background = jobId !== null && !finished;
  const working = generate.isPending || background;
  return (
    <div className="grid gap-3">
      {note && <p className="text-sm text-muted-foreground">{note}</p>}
      <p className="text-sm text-muted-foreground">Make a soundtrack from what you played in this period. It’s kept under Soundtracks, where you can make it again later.</p>
      <div className="flex flex-wrap items-end gap-3">
        <FormField label="Pick" hint={description} className="w-full max-w-xs">
          {(control) => <SelectField {...control} value={strategy} onValueChange={setStrategy} options={SOUNDTRACK_STRATEGIES.map((s) => ({ value: s.strategy, label: s.label }))} disabled={working} />}
        </FormField>
        <Button onClick={() => generate.mutate()} disabled={working} data-testid="timemachine-make-soundtrack">
          <Disc3 aria-hidden /> {working ? "Making…" : "Make a soundtrack"}
        </Button>
      </div>
      {background && (
        <p role="status" className="text-sm text-muted-foreground">
          This period is long, so the soundtrack is being made in the background{job.data ? `: ${jobProgressText({ kind: job.data.kind, status: job.data.status, progress: job.data.progress as Record<string, number>, waiting_for: job.data.waiting_for })}` : ""}.
        </p>
      )}
    </div>
  );
}

export function PeriodSoundtrack({ period, name, mixId, onMixId }: PeriodSoundtrackProps) {
  const titleId = useId();
  const mix = useQuery({ queryKey: soundtrackKeys.mix(mixId ?? "none"), queryFn: () => soundtrackApi.get(mixId as string), enabled: mixId !== null, retry: (n, e) => !(isApiError(e) && e.status === 404) && n < 2 });
  const gone = mix.isError && isApiError(mix.error) && mix.error.status === 404;
  let body;
  if (mixId === null || gone) {
    body = <Maker period={period} name={name} onMixId={onMixId} note={gone ? "That soundtrack was deleted. Make another one." : null} />;
  } else if (mix.isPending) {
    body = <Skeleton className="h-40" />;
  } else if (mix.isError) {
    body = <ErrorState error={mix.error} title="Couldn’t load the soundtrack" onRetry={() => void mix.refetch()} />;
  } else {
    const { mix: m, snapshot } = mix.data;
    const contextId = `mix:${m.id}`;
    body = (
      <div className="grid min-w-0 gap-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <p className="text-sm font-medium">{m.name}</p>
          <div className="flex flex-wrap gap-2">
            <ShareButton subject={{ kind: "mix_snapshot", id: snapshot.id }} name={m.name} size="sm" />
            <Button variant="ghost" size="sm" onClick={() => onMixId(null)}>
              <RefreshCw aria-hidden /> Make another
            </Button>
          </div>
        </div>
        <ItemActions
          items={snapshot.items}
          label={m.name}
          contextId={contextId}
          playlistName={m.name}
          saveNote="Recordings that can’t be played keep their place when Sonara knows them; the rest are left out."
          onSave={async (playlistName) => {
            const saved = await soundtrackApi.save(m.id, { snapshot: snapshot.number, name: playlistName });
            return { playlist_id: saved.playlist_id, name: playlistName, added: saved.added, left_out: saved.skipped.length };
          }}
        />
        <CoverageNote coverage={snapshot.coverage} />
        <ItemList items={snapshot.items} label={m.name} contextId={contextId} period={name} hidden={snapshot.hidden} empty={<p className="text-sm text-muted-foreground">Nothing in this period fits this pick.</p>} />
      </div>
    );
  }
  return (
    <section aria-labelledby={titleId} className="grid min-w-0 gap-3 rounded-2xl border bg-card p-4" data-testid="timemachine-period-soundtrack">
      <h3 id={titleId} className="text-base font-semibold tracking-tight">
        Soundtrack
      </h3>
      {body}
    </section>
  );
}
