"use client";

/**
 * Sonara Blend (Phase 42), W2: "Try other rules" in a Blend's settings. A preview of a playlist made with other rules
 * (`POST /blends/{id}/generate` with `preview`, need `configure`; with the Blend's own rules, `generate` is enough) beside
 * the current playlist: what would come, what would leave and how many would stay. Nothing is stored; the preview is
 * kept for 30 minutes.
 */
import { useMutation, useQuery } from "@tanstack/react-query";
import { FlaskConical } from "lucide-react";
import { useId, useState } from "react";
import { BlendTrackList } from "@/components/blend/shared/blend-track-list";
import { jobActive, JobStatus } from "@/components/blend/shared/job-status";
import { Bars } from "@/components/blend/shared/bars";
import { BlendWarnings } from "@/components/blend/shared/warnings";
import { Button } from "@/components/ui/button";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { blendKeys } from "@/lib/blend/keys";
import { playlistApi, type PreviewChanges, type PreviewPlaylist } from "@/lib/blend/playlist";
import type { BlendDetail, BlendJob, BlendRules } from "@/lib/blend/types";
import { useBlendOptions } from "@/lib/blend/use-blends";
import { isApiError } from "@/lib/api/errors";
import { JOB_POLL_MS } from "../music/use-job";
import { QueryProblem, tracksText } from "../music/page-parts";
import { problemText } from "../playlist/track-dialogs";
import { hiddenSharesText, shareRows } from "../playlist/why";

export interface RuleDraft {
  mode: string;
  weighting: string;
  length: number;
  familiarity: number;
  cleanOnly: boolean;
  onePerWork: boolean;
}

export function draftOf(blend: Pick<BlendDetail, "settings">): RuleDraft {
  const { settings } = blend;
  return {
    mode: settings.mode,
    weighting: settings.weighting,
    length: settings.rules.length.value,
    familiarity: settings.rules.familiarity,
    cleanOnly: settings.rules.content.explicit === "clean_only",
    onePerWork: settings.rules.versions.one_per_work,
  };
}

/** What differs from the Blend's own settings, as the preview takes it (objects are merged into the settings). */
export function changesOf(blend: Pick<BlendDetail, "settings">, draft: RuleDraft): PreviewChanges {
  const now = draftOf(blend);
  const out: PreviewChanges = {};
  if (draft.mode !== now.mode) out.mode = draft.mode;
  if (draft.weighting !== now.weighting) out.weighting = draft.weighting;
  const rules: Record<string, unknown> = {};
  if (draft.length !== now.length) rules.length = { ...blend.settings.rules.length, value: draft.length };
  if (draft.familiarity !== now.familiarity) rules.familiarity = draft.familiarity;
  if (draft.cleanOnly !== now.cleanOnly) rules.content = { explicit: draft.cleanOnly ? "clean_only" : "any" } satisfies Partial<BlendRules["content"]>;
  if (draft.onePerWork !== now.onePerWork) rules.versions = { one_per_work: draft.onePerWork } satisfies Partial<BlendRules["versions"]>;
  if (Object.keys(rules).length > 0) out.rules = rules;
  return out;
}

export function TryRules({ blend }: { blend: BlendDetail }) {
  const ids = useId();
  const options = useBlendOptions().data;
  const [draft, setDraft] = useState<RuleDraft>(() => draftOf(blend));
  const [job, setJob] = useState<BlendJob | null>(null);
  const [error, setError] = useState<string | null>(null);
  const configure = blend.access.configure;
  const changes = configure ? changesOf(blend, draft) : {};
  const start = useMutation({
    mutationFn: () => playlistApi.preview(blend.id, changes),
    onSuccess: ({ job: started }) => {
      setError(null);
      setJob(started);
    },
    onError: (err) => setError(problemText(err, "Couldn’t make a preview.")),
  });
  const preview = useQuery({
    queryKey: [...blendKeys.one(blend.id), "preview", job?.id ?? null],
    queryFn: () => playlistApi.readPreview(blend.id, job!.id),
    enabled: Boolean(job),
    refetchInterval: (q) => (q.state.data && !jobActive(q.state.data.job) ? false : JOB_POLL_MS),
    retry: false,
  });
  const set = (patch: Partial<RuleDraft>) => setDraft((d) => ({ ...d, ...patch }));
  const length = blend.settings.rules.length;
  const max = options?.limits.max_tracks ?? 500;
  const shownJob = preview.data?.job ?? job;
  const expired = preview.isError && isApiError(preview.error) && (preview.error.status === 404 || preview.error.status === 409);
  return (
    <section className="grid min-w-0 gap-4" aria-labelledby={`${ids}-h`} data-testid="blend-try-rules">
      <div className="grid gap-1">
        <h2 id={`${ids}-h`} className="text-lg font-semibold tracking-[-0.01em]">
          Try other rules
        </h2>
        <p className="max-w-2xl text-sm text-muted-foreground text-pretty">
          {configure
            ? "See what a playlist made with other rules would hold, next to the current one. Nothing is saved: to use the rules, change them above and save."
            : "See what a new playlist would hold now, next to the current one. Nothing is saved."}
        </p>
      </div>
      {configure && options && (
        <div className="grid max-w-2xl gap-4 sm:grid-cols-2">
          <FormField label="Mode">{(control) => <SelectField {...control} value={draft.mode} onValueChange={(v) => set({ mode: v })} options={options.modes.map((m) => ({ value: m.id, label: m.label }))} />}</FormField>
          <FormField label="Weighting">{(control) => <SelectField {...control} value={draft.weighting} onValueChange={(v) => set({ weighting: v })} options={options.weightings.map((m) => ({ value: m.id, label: m.label }))} />}</FormField>
          <FormField label={length.unit === "minutes" ? "Length in minutes" : "Number of tracks"}>
            {(control) => (
              <Input
                {...control}
                type="number"
                min={1}
                max={length.unit === "minutes" ? 6000 : max}
                value={Number.isFinite(draft.length) ? draft.length : ""}
                onChange={(e) => set({ length: e.target.value === "" ? Number.NaN : Number(e.target.value) })}
                className="w-32"
              />
            )}
          </FormField>
          <FormField label="Familiar music" hint="0: only music that’s new to people; 100: only music they know.">
            {(control) => <Input {...control} type="number" min={0} max={100} value={Number.isFinite(draft.familiarity) ? draft.familiarity : ""} onChange={(e) => set({ familiarity: e.target.value === "" ? Number.NaN : Number(e.target.value) })} className="w-32" />}
          </FormField>
          <div className="flex items-center gap-2">
            <Switch id={`${ids}-clean`} checked={draft.cleanOnly} onCheckedChange={(v) => set({ cleanOnly: v })} />
            <Label htmlFor={`${ids}-clean`} className="font-normal">
              No explicit music
            </Label>
          </div>
          <div className="flex items-center gap-2">
            <Switch id={`${ids}-work`} checked={draft.onePerWork} onCheckedChange={(v) => set({ onePerWork: v })} />
            <Label htmlFor={`${ids}-work`} className="font-normal">
              One version of each song
            </Label>
          </div>
        </div>
      )}
      <div className="flex flex-wrap items-center gap-2">
        <Button
          variant="outline"
          size="sm"
          disabled={start.isPending || jobActive(shownJob) || !Number.isFinite(draft.length) || !Number.isFinite(draft.familiarity)}
          onClick={() => start.mutate()}
          data-testid="blend-try-rules-start"
        >
          <FlaskConical aria-hidden /> {configure && Object.keys(changes).length > 0 ? "Show what would change" : "Preview a new playlist"}
        </Button>
        {configure && Object.keys(changes).length > 0 && (
          <Button variant="ghost" size="sm" onClick={() => setDraft(draftOf(blend))}>
            Back to the Blend’s rules
          </Button>
        )}
      </div>
      {error && (
        <p className="text-sm text-destructive" role="alert">
          {error}
        </p>
      )}
      <JobStatus job={shownJob} label="Making a preview" />
      {expired ? (
        <p className="text-sm text-muted-foreground">This preview is gone: a preview is kept for 30 minutes, and ends sooner when someone leaves or shares something else. Make a new one.</p>
      ) : preview.isError ? (
        <QueryProblem error={preview.error} title="Couldn’t load the preview" onRetry={() => void preview.refetch()} />
      ) : preview.data?.playlist ? (
        <PreviewResult blendId={blend.id} playlist={preview.data.playlist} />
      ) : null}
    </section>
  );
}

/** What would come, leave and stay, beside the current playlist. */
export function PreviewResult({ blendId, playlist }: { blendId: string; playlist: PreviewPlaylist }) {
  const coming = playlist.items.filter((i) => i.new);
  const staying = Math.max(0, playlist.tracks - playlist.new);
  return (
    <div className="grid min-w-0 gap-4 rounded-xl border p-4" data-testid="blend-preview-result">
      <p className="text-sm font-medium" role="status">
        {`${tracksText(playlist.tracks)}: ${playlist.new} would come, ${playlist.left} would leave and ${staying} would stay.`}
      </p>
      <BlendWarnings warnings={[...playlist.made_warnings, ...playlist.warnings]} omit={["restricted_hidden"]} label="About this preview" />
      <div className="grid min-w-0 gap-6 lg:grid-cols-2">
        <div className="grid min-w-0 content-start gap-2">
          <h3 className="text-sm font-medium">Would come</h3>
          <BlendTrackList
            items={coming}
            label="Would come"
            blendId={blendId}
            markNew={false}
            selectable={false}
            showAlbum={false}
            limit={50}
            empty={<p className="text-sm text-muted-foreground">Nothing new would come.</p>}
            testId="blend-preview-coming"
          />
        </div>
        <div className="grid min-w-0 content-start gap-2">
          <h3 className="text-sm font-medium">Would leave</h3>
          <BlendTrackList
            items={playlist.leaving}
            label="Would leave"
            blendId={blendId}
            markNew={false}
            selectable={false}
            showAlbum={false}
            limit={50}
            empty={<p className="text-sm text-muted-foreground">Nothing would leave.</p>}
            testId="blend-preview-leaving"
          />
        </div>
      </div>
      {playlist.shares.people.length > 0 && (
        <div className="grid gap-2">
          <h3 className="text-sm font-medium">Each person’s part</h3>
          <Bars rows={shareRows(playlist.shares)} label="Each person’s part of the preview" unit="percent" valueHeader="Part" />
          {playlist.shares.hidden > 0 && <p className="text-xs text-muted-foreground">{hiddenSharesText(playlist.shares.hidden)}</p>}
        </div>
      )}
      {(playlist.hidden > 0 || playlist.skipped > 0) && <p className="text-xs text-muted-foreground">Tracks your library restrictions hide aren’t shown.</p>}
    </div>
  );
}
