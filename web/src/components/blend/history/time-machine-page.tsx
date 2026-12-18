"use client";

/**
 * Sonara Blend (Phase 42), W3: `/blends/[id]/history/time-machine`. What the playlist looked like on a day (the real one,
 * or the closest there is, and it says which), playlists that were kept, and reconstructing a period from the
 * participants' listening history. A reconstruction was never the Blend's playlist: it always says "Reconstructed from
 * listening history, not a past playlist"; a real past playlist says that it was the playlist then.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CalendarSearch, ChevronDown, ChevronUp, History, Trash2 } from "lucide-react";
import { useId, useRef, useState, type FormEvent } from "react";
import { toast } from "sonner";
import { BlendItemActions } from "@/components/blend/shared/item-actions";
import { BlendTrackList } from "@/components/blend/shared/blend-track-list";
import { JobStatus } from "@/components/blend/shared/job-status";
import { BlendWarnings } from "@/components/blend/shared/warnings";
import { PeriodPicker } from "@/components/timemachine/shared/period-picker";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { NumberInput } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { EmptyState } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { retryBlends } from "@/lib/blend/api";
import {
  ACTUAL_NOTE,
  coverageWords,
  dayText,
  historyApi,
  historyKeys,
  isoDay,
  jobRunning,
  type PlaylistOnDay,
  RECONSTRUCT_PRESETS,
  RECONSTRUCTED_NOTE,
  type ReconstructFocus,
  type ReconstructedPeriod,
} from "@/lib/blend/history";
import type { BlendPlaylistHead } from "@/lib/blend/items";
import { blendKeys } from "@/lib/blend/keys";
import { saveItemsAsPlaylist } from "@/lib/blend/notifications";
import type { BlendDetail, BlendJob } from "@/lib/blend/types";
import { formatDate, formatDateTime } from "@/lib/utils/format";
import { Loading, QueryProblem, readOnlyReason, Section } from "../insights/states";
import { useTrackedJob } from "../insights/use-tracked-job";

export function TimeMachinePage({ blend }: { blend: BlendDetail }) {
  const [opened, setOpened] = useState<string | null>(null);
  return (
    <div className="grid min-w-0 gap-10" data-testid="blend-time-machine">
      <OnADay blend={blend} />
      <Reconstruct blend={blend} onMade={(id) => setOpened(`reconstructed:${id}`)} />
      <PastPlaylists blend={blend} kind="reconstructed" opened={opened} onOpen={setOpened} />
      <PastPlaylists blend={blend} kind="saved" opened={opened} onOpen={setOpened} />
    </div>
  );
}

// --- on a day ----------------------------------------------------------------------------------------------------------

function OnADay({ blend }: { blend: BlendDetail }) {
  // days in the Blend's time zone, as the server reads them: the UTC date of its making could lie after today here
  const first = isoDay(new Date(blend.created_at), blend.timezone);
  const today = isoDay(new Date(), blend.timezone);
  const [draft, setDraft] = useState(today);
  const [day, setDay] = useState<string | null>(null);
  const id = useId();
  const query = useQuery({ queryKey: historyKeys.at(blend.id, day ?? ""), queryFn: () => historyApi.at(blend.id, day!), enabled: day !== null, retry: retryBlends });
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (/^\d{4}-\d{2}-\d{2}$/.test(draft)) setDay(draft);
  };
  return (
    <Section id="time-machine-day" title="What it looked like on a day" description="The playlist as it was then, from the day this Blend was made." testId="time-machine-day">
      <form onSubmit={submit} className="flex flex-wrap items-end gap-3">
        <div className="grid gap-1.5">
          <Label htmlFor={`${id}-day`}>Day</Label>
          <Input id={`${id}-day`} type="date" min={first} max={today} value={draft} onChange={(e) => setDraft(e.target.value)} className="w-44" required />
        </div>
        <Button type="submit" variant="outline">
          <CalendarSearch aria-hidden /> Show
        </Button>
      </form>
      {day === null ? null : query.isPending ? (
        <Loading label="Loading the playlist of that day" rows={3} />
      ) : query.isError ? (
        <QueryProblem error={query.error} what="the playlist of that day" onRetry={() => void query.refetch()} />
      ) : (
        <DayResult blend={blend} data={query.data} />
      )}
    </Section>
  );
}

function DayResult({ blend, data }: { blend: BlendDetail; data: PlaylistOnDay }) {
  const title = `${blend.name} on ${dayText(data.day)}`;
  return (
    <div className="grid min-w-0 gap-3" data-testid="time-machine-day-result">
      <Alert>
        <History aria-hidden />
        <AlertTitle>{data.basis === "nearest" ? "The closest playlist" : `${dayText(data.day, "long")}`}</AlertTitle>
        <AlertDescription>
          <p data-testid="time-machine-day-note">{data.note}</p>
          {data.basis === "nearest" && data.days_away > 0 && <p>It was the playlist {data.days_away === 1 ? "1 day" : `${data.days_away.toLocaleString("en-US")} days`} away from that day.</p>}
          {data.snapshot?.current_from && (
            <p>
              {ACTUAL_NOTE.replace(/\.$/, "")}: from {formatDateTime(data.snapshot.current_from)}
              {data.snapshot.current_to ? ` to ${formatDateTime(data.snapshot.current_to)}` : " on"}.
            </p>
          )}
        </AlertDescription>
      </Alert>
      {data.items.length > 0 && <BlendItemActions items={data.items} blendId={blend.id} label={title} onSave={(name) => saveItemsAsPlaylist(name, data.items)} />}
      <BlendTrackList items={data.items} label={title} blendId={blend.id} markNew={false} hidden={data.hidden} empty={<p className="text-sm text-muted-foreground">No tracks to show for that day.</p>} />
    </div>
  );
}

// --- reconstructing ------------------------------------------------------------------------------------------------------

const FOCUS_FALLBACK: { id: ReconstructFocus; label: string; description: string }[] = [
  { id: "shared", label: "Shared favorites", description: "What at least two of you played a lot." },
  { id: "enjoyed", label: "Music you enjoyed", description: "What you shared first, then everyone’s own favorites in turns." },
  { id: "together", label: "Songs you have in common", description: "Everything at least two of you played." },
  { id: "forgotten", label: "Forgotten favorites", description: "What you shared then and nobody has played for six months." },
];

const CUSTOM = "custom";

function Reconstruct({ blend, onMade }: { blend: BlendDetail; onMade: (snapshotId: string) => void }) {
  const client = useQueryClient();
  const id = useId();
  const evolution = useQuery({ queryKey: historyKeys.evolution(blend.id), queryFn: () => historyApi.evolution(blend.id), retry: retryBlends });
  const focuses = evolution.data?.reconstruct.focuses ?? FOCUS_FALLBACK;
  const [preset, setPreset] = useState<string>("created");
  const [custom, setCustom] = useState<string | null>(null);
  const [focus, setFocus] = useState<ReconstructFocus>("shared");
  const [limit, setLimit] = useState(50);
  const [started, setStarted] = useState<BlendJob | null>(null);
  const [error, setError] = useState<string | null>(null);
  const period = preset === CUSTOM ? custom : preset;
  const limitOk = Number.isInteger(limit) && limit >= 5 && limit <= 200;
  const blocked = readOnlyReason(blend) ?? (blend.role === "viewer" ? "Viewers listen along. Ask the owner to make you a participant." : null);

  const job = useTrackedJob(blend.id, started, (done) => {
    if (done.status !== "completed") return;
    void client.invalidateQueries({ queryKey: blendKeys.snapshots(blend.id) });
    const made = typeof done.result.snapshot_id === "string" ? done.result.snapshot_id : null;
    if (made) onMade(made);
  });

  const start = useMutation({
    mutationFn: () => historyApi.reconstruct(blend.id, { period: period!, focus, limit }),
    onSuccess: ({ job }) => {
      setError(null);
      setStarted(job);
    },
    onError: (e) => {
      const field = isApiError(e) ? (e.fields.period?.[0] ?? e.fields.focus?.[0] ?? null) : null;
      setError(field ? `That period can’t be used: ${field}.` : errorMessage(e, "Couldn’t start the reconstruction."));
    },
  });

  return (
    <Section
      id="time-machine-reconstruct"
      title="Reconstruct a time"
      description="A playlist made from what the participants listened to then, from their own listening history. Only people who allow their history and older listening are in it."
      testId="time-machine-reconstruct"
    >
      <p className="max-w-3xl text-sm font-medium">{RECONSTRUCTED_NOTE}: it was never this Blend’s playlist, and it says so wherever it’s shown.</p>
      {blocked ? (
        <p className="text-sm text-muted-foreground" data-testid="time-machine-reconstruct-blocked">
          {blocked}
        </p>
      ) : (
        <form
          className="grid max-w-3xl gap-5 rounded-xl border p-4"
          onSubmit={(event) => {
            event.preventDefault();
            if (period && limitOk) start.mutate();
          }}
        >
          <fieldset className="grid gap-2">
            <legend className="mb-1 text-sm font-medium">When</legend>
            <RadioGroup value={preset} onValueChange={setPreset} className="grid gap-2">
              {[...RECONSTRUCT_PRESETS, { value: CUSTOM, label: "Another time", description: "A month, a season, a year, a decade or any dates." }].map((p) => (
                <div key={p.value} className="flex items-start gap-3">
                  <RadioGroupItem value={p.value} id={`${id}-when-${p.value}`} aria-describedby={`${id}-when-${p.value}-d`} className="mt-0.5" />
                  <div className="grid gap-0.5">
                    <Label htmlFor={`${id}-when-${p.value}`} className="text-sm">
                      {p.label}
                    </Label>
                    <p id={`${id}-when-${p.value}-d`} className="text-xs text-muted-foreground">
                      {p.description}
                    </p>
                  </div>
                </div>
              ))}
            </RadioGroup>
          </fieldset>
          {preset === CUSTOM && (
            <PeriodPicker value={custom} onChange={setCustom} label="Which time" kinds={["month", "season", "year", "decade", "range", "week", "day", "ago"]} showResolved={false} />
          )}
          <fieldset className="grid gap-2">
            <legend className="mb-1 text-sm font-medium">What to look for</legend>
            <RadioGroup value={focus} onValueChange={(v) => setFocus(v as ReconstructFocus)} className="grid gap-2">
              {focuses.map((f) => (
                <div key={f.id} className="flex items-start gap-3">
                  <RadioGroupItem value={f.id} id={`${id}-focus-${f.id}`} aria-describedby={`${id}-focus-${f.id}-d`} className="mt-0.5" />
                  <div className="grid gap-0.5">
                    <Label htmlFor={`${id}-focus-${f.id}`} className="text-sm">
                      {f.label}
                    </Label>
                    <p id={`${id}-focus-${f.id}-d`} className="text-xs text-muted-foreground">
                      {f.description}
                    </p>
                  </div>
                </div>
              ))}
            </RadioGroup>
          </fieldset>
          <FormField label="At most" hint="5 to 200 tracks." error={limitOk ? null : "Enter a whole number from 5 to 200."} className="max-w-48">
            {(control) => <NumberInput {...control} value={limit} onValueChange={setLimit} suffix="tracks" />}
          </FormField>
          {error && (
            <p className="text-sm text-destructive" role="alert">
              {error}
            </p>
          )}
          <Button type="submit" className="justify-self-start" disabled={!period || !limitOk || start.isPending || jobRunning(job)} data-testid="time-machine-reconstruct-start">
            {start.isPending ? "Starting…" : "Reconstruct"}
          </Button>
          <JobStatus job={job} label="Reconstructing" showFinished onRetry={() => start.mutate()} retrying={start.isPending} />
        </form>
      )}
    </Section>
  );
}

// --- past playlists ------------------------------------------------------------------------------------------------------

function PastPlaylists({ blend, kind, opened, onOpen }: { blend: BlendDetail; kind: "reconstructed" | "saved"; opened: string | null; onOpen: (id: string | null) => void }) {
  const query = useQuery({ queryKey: historyKeys.snapshots(blend.id, kind), queryFn: () => historyApi.snapshots(blend.id, kind), retry: retryBlends });
  const headingRef = useRef<HTMLHeadingElement>(null);
  const title = kind === "reconstructed" ? "Reconstructions" : "Kept playlists";
  const description =
    kind === "reconstructed"
      ? "Made from listening history. The latest 10 are kept, unless someone keeps one for good."
      : "Playlists someone kept for good, as they were then.";
  return (
    <section aria-labelledby={`time-machine-${kind}`} className="grid min-w-0 gap-3" data-testid={`time-machine-${kind}`}>
      <div className="grid gap-1">
        <h2 id={`time-machine-${kind}`} ref={headingRef} tabIndex={-1} className="text-lg font-semibold tracking-tight outline-none">
          {title}
        </h2>
        <p className="text-sm text-muted-foreground">{description}</p>
      </div>
      {query.isPending ? (
        <Loading label={`Loading ${title.toLowerCase()}`} rows={2} />
      ) : query.isError ? (
        <QueryProblem error={query.error} what={title.toLowerCase()} onRetry={() => void query.refetch()} />
      ) : query.data.items.length === 0 ? (
        <EmptyState icon={History} title={kind === "reconstructed" ? "No reconstructions yet" : "No kept playlists"} />
      ) : (
        <ul className="grid min-w-0 gap-2">
          {query.data.items.map((head) => (
            <PastRow
              key={head.id}
              blend={blend}
              head={head}
              open={opened === `${kind}:${head.id}`}
              onToggle={() => onOpen(opened === `${kind}:${head.id}` ? null : `${kind}:${head.id}`)}
              onRemoved={() => {
                onOpen(null);
                headingRef.current?.focus();
              }}
            />
          ))}
        </ul>
      )}
    </section>
  );
}

function periodOf(head: BlendPlaylistHead): ReconstructedPeriod | null {
  const p = head.period as Partial<ReconstructedPeriod> | null;
  return p && typeof p.label === "string" ? (p as ReconstructedPeriod) : null;
}

function PastRow({ blend, head, open, onToggle, onRemoved }: { blend: BlendDetail; head: BlendPlaylistHead; open: boolean; onToggle: () => void; onRemoved: () => void }) {
  const reconstructed = head.kind === "reconstructed";
  const period = periodOf(head);
  const name = head.title ?? (period ? period.label : `Playlist ${head.number}`);
  const panelId = useId();
  return (
    <li className="grid min-w-0 gap-3 rounded-xl border p-3" data-testid="time-machine-row">
      <div className="flex min-w-0 flex-wrap items-center justify-between gap-2">
        <div className="grid min-w-0 gap-0.5">
          <p className="flex min-w-0 flex-wrap items-center gap-2 text-sm font-medium">
            <span className="min-w-0 break-words">{name}</span>
            {reconstructed ? <ToneBadge tone="warning">Reconstructed</ToneBadge> : <ToneBadge tone="neutral">The playlist then</ToneBadge>}
            {head.keep && reconstructed && <ToneBadge tone="neutral">Kept</ToneBadge>}
          </p>
          <p className="text-xs text-muted-foreground">
            {reconstructed && period ? `${dayText(period.first_day)} to ${dayText(period.last_day)} · ` : head.current_from ? `${formatDate(head.current_from)}${head.current_to ? ` to ${formatDate(head.current_to)}` : ""} · ` : ""}
            {head.tracks === 1 ? "1 track" : `${head.tracks.toLocaleString("en-US")} tracks`} · made {formatDate(head.created_at)}
          </p>
          {reconstructed && <p className="text-xs font-medium">{period?.note ?? RECONSTRUCTED_NOTE}</p>}
        </div>
        <Button variant="ghost" size="sm" onClick={onToggle} aria-expanded={open} aria-controls={panelId} aria-label={`${open ? "Close" : "Open"} ${name}`}>
          {open ? <ChevronUp aria-hidden /> : <ChevronDown aria-hidden />} {open ? "Close" : "Open"}
        </Button>
      </div>
      <div id={panelId} hidden={!open}>
        {open && <SnapshotPanel blend={blend} head={head} name={name} onRemoved={onRemoved} />}
      </div>
    </li>
  );
}

function SnapshotPanel({ blend, head, name, onRemoved }: { blend: BlendDetail; head: BlendPlaylistHead; name: string; onRemoved: () => void }) {
  const client = useQueryClient();
  const query = useQuery({ queryKey: historyKeys.snapshot(blend.id, head.id), queryFn: () => historyApi.snapshot(blend.id, head.id), retry: retryBlends });
  const [confirm, setConfirm] = useState(false);
  const reconstructed = head.kind === "reconstructed";
  const period = periodOf(head);
  const writable = !readOnlyReason(blend) && blend.access.curate;
  const keep = useMutation({
    mutationFn: () => historyApi.keep(blend.id, head.id),
    onSuccess: () => {
      toast.success("Kept for good.");
      void client.invalidateQueries({ queryKey: blendKeys.snapshots(blend.id) });
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t keep it.")),
  });
  const remove = async () => {
    try {
      await historyApi.removeSnapshot(blend.id, head.id);
      toast.success(`Deleted “${name}”.`);
      await client.invalidateQueries({ queryKey: blendKeys.snapshots(blend.id) });
      onRemoved();
    } catch (e) {
      toast.error(errorMessage(e, "Couldn’t delete it."));
      throw e;
    }
  };
  if (query.isPending) return <Loading label={`Loading ${name}`} rows={3} />;
  if (query.isError) return <QueryProblem error={query.error} what={name} onRetry={() => void query.refetch()} />;
  const data = query.data;
  return (
    <div className="grid min-w-0 gap-3" data-testid="time-machine-snapshot">
      {reconstructed ? (
        <Alert data-testid="time-machine-reconstructed-note">
          <History aria-hidden />
          <AlertTitle>{period?.note ?? RECONSTRUCTED_NOTE}</AlertTitle>
          <AlertDescription>
            <p>{period ? `${period.label}: ${dayText(period.first_day)} to ${dayText(period.last_day)}.` : null} Only the listening of people who allow it is in it.</p>
            {coverageWords(head.coverage) && <p data-testid="time-machine-coverage">{coverageWords(head.coverage)}</p>}
          </AlertDescription>
        </Alert>
      ) : (
        <Alert data-testid="time-machine-actual-note">
          <History aria-hidden />
          <AlertTitle>{ACTUAL_NOTE}</AlertTitle>
          <AlertDescription>
            {head.current_from ? `From ${formatDateTime(head.current_from)}${head.current_to ? ` to ${formatDateTime(head.current_to)}` : ""}.` : `Kept on ${formatDateTime(head.created_at)}.`}
          </AlertDescription>
        </Alert>
      )}
      <BlendWarnings warnings={data.warnings} />
      <BlendItemActions
        items={data.items}
        blendId={blend.id}
        label={name}
        onSave={async (playlistName) => {
          const saved = await historyApi.savePlaylist(blend.id, head.id, playlistName);
          return { playlist_id: saved.playlist_id, name: saved.name, added: saved.added, left_out: saved.skipped.length };
        }}
        extraButtons={
          writable ? (
            <>
              {reconstructed && !head.keep && (
                <Button variant="outline" size="sm" onClick={() => keep.mutate()} disabled={keep.isPending}>
                  Keep for good
                </Button>
              )}
              <Button variant="ghost" size="sm" onClick={() => setConfirm(true)}>
                <Trash2 aria-hidden /> Delete
              </Button>
            </>
          ) : undefined
        }
      />
      <BlendTrackList items={data.items} label={name} blendId={blend.id} markNew={false} hidden={data.hidden} skipped={data.skipped} />
      <ConfirmDialog
        open={confirm}
        onOpenChange={setConfirm}
        title={`Delete “${name}”?`}
        description="It’s deleted for everyone in this Blend. Playlists people saved from it stay theirs."
        confirmLabel="Delete"
        destructive
        onConfirm={remove}
      />
    </div>
  );
}
