"use client";

/**
 * Sonara Blend (Phase 42), W3: `/blends/taste`, your own taste profile in words and numbers: what it rests on, now beside
 * the long term, artists, genres, decades, sound, versions and habits, how fresh it is and "Build again". Only you see
 * it. Below: the taste document to download for a guest link on another server, and the taste extensions you turned on.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Download, Puzzle, RefreshCw, Sparkles } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { BarList, type BarRow } from "@/components/blend/shared/bars";
import { BlendWarnings } from "@/components/blend/shared/warnings";
import { TrackRow } from "@/components/library/track-list";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { NumberInput } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Label } from "@/components/ui/label";
import { EmptyState } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage } from "@/lib/api/errors";
import { blendsApi, retryBlends } from "@/lib/blend/api";
import { dayText } from "@/lib/blend/history";
import { isPlayableItem } from "@/lib/blend/items";
import { blendKeys } from "@/lib/blend/keys";
import {
  basisFacts,
  DIMENSION_LABELS,
  EXPORT_DEFAULT_DAYS,
  EXPORT_MAX_DAYS,
  HABITS,
  habitText,
  includesSomething,
  percent,
  tasteApi,
  tasteFileName,
  tasteKeys,
  type TasteAnswer,
  type TasteDimension,
  type TasteIncludes,
  type TasteProfile,
  type TasteShare,
  VERSION_MODES,
  withModule,
} from "@/lib/blend/taste";
import type { BlendItem, BlendPreferences } from "@/lib/blend/types";
import { labelOf, useBlendOptions } from "@/lib/blend/use-blends";
import { playTracks } from "@/lib/library/play";
import { formatDateTime } from "@/lib/utils/format";
import { saveTextFile } from "@/lib/vault/download";
import { Loading, QueryProblem, Section } from "../insights/states";

export function TastePage() {
  const query = useQuery({
    queryKey: tasteKeys.mine,
    queryFn: tasteApi.get,
    retry: retryBlends,
    // while it's built: look again now and then (an event also refreshes it)
    refetchInterval: (q) => (q.state.data?.status === "building" ? 5000 : false),
  });
  return (
    <div className="grid min-w-0 gap-8" data-testid="blend-taste">
      <div className="grid gap-1">
        <h2 className="text-xl font-semibold tracking-tight">My taste</h2>
        <p className="max-w-3xl text-sm text-pretty text-muted-foreground">
          What Sonara reads from your listening, likes and choices. Only you see this page. A Blend gets only the parts your switches in that Blend allow.
        </p>
      </div>
      {query.isPending ? (
        <Loading label="Loading your taste profile" />
      ) : query.isError ? (
        <QueryProblem error={query.error} what="your taste profile" onRetry={() => void query.refetch()} />
      ) : (
        <TasteBody answer={query.data} />
      )}
      <TasteModules />
    </div>
  );
}

function RebuildButton({ answer, label = "Build again" }: { answer: TasteAnswer; label?: string }) {
  const client = useQueryClient();
  const rebuild = useMutation({
    mutationFn: tasteApi.rebuild,
    onSuccess: () => {
      toast.success("Your taste profile is being built. This page updates when it’s ready.");
      void client.invalidateQueries({ queryKey: tasteKeys.mine });
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t build your taste profile.")),
  });
  const busy = rebuild.isPending || answer.status === "building";
  return (
    <Button variant="outline" onClick={() => rebuild.mutate()} disabled={busy} data-testid="taste-rebuild">
      <RefreshCw aria-hidden className={busy ? "motion-safe:animate-spin" : undefined} /> {answer.status === "building" ? "Building…" : label}
    </Button>
  );
}

function TasteBody({ answer }: { answer: TasteAnswer }) {
  const { profile } = answer;
  return (
    <div className="grid min-w-0 gap-8">
      <Freshness answer={answer} />
      {!profile ? (
        answer.status === "building" ? null : (
          <EmptyState
            icon={Sparkles}
            title={answer.status === "failed" ? "Your taste profile couldn’t be built" : "Your taste profile isn’t built yet"}
            description={answer.status === "failed" ? "Something went wrong the last time. Building it again usually works." : (answer.hint?.message ?? "Build it to see what Sonara reads from your music.")}
            action={<RebuildButton answer={answer} label="Build it" />}
          />
        )
      ) : (
        <Profile profile={profile} />
      )}
      {profile && <TasteDownload />}
    </div>
  );
}

/** When it was built, whether newer listening counts yet, whether it says enough, and "Build again". */
function Freshness({ answer }: { answer: TasteAnswer }) {
  return (
    <div className="grid min-w-0 gap-3" data-testid="taste-freshness">
      <div className="flex min-w-0 flex-wrap items-center justify-between gap-3">
        <div className="grid gap-1 text-sm">
          {answer.status === "building" ? (
            <p role="status" className="font-medium">
              Building your taste profile. This page updates when it’s ready.
            </p>
          ) : answer.built_at ? (
            <p>
              Built <time dateTime={answer.built_at}>{formatDateTime(answer.built_at)}</time>.
              {answer.stale ? " Newer listening isn’t counted yet." : " It counts everything up to then."}
            </p>
          ) : null}
          {answer.status === "failed" && answer.profile && <p className="text-muted-foreground">The last attempt to build it again failed. This is the one before.</p>}
        </div>
        {(answer.profile || answer.status === "building") && <RebuildButton answer={answer} />}
      </div>
      {answer.profile && !answer.enough && answer.hint && (
        <Alert data-testid="taste-not-enough">
          <Sparkles aria-hidden />
          <AlertTitle>Not enough yet</AlertTitle>
          <AlertDescription>
            <p>{answer.hint.message}</p>
            <p>Until then your part of a Blend’s scores is marked as not enough to go by, and Blends lean on everyone else’s taste.</p>
          </AlertDescription>
        </Alert>
      )}
    </div>
  );
}

function Profile({ profile }: { profile: TasteProfile }) {
  return (
    <div className="grid min-w-0 gap-8">
      {profile.summary.length > 0 && (
        <Section id="taste-summary" title="In a few words">
          <ul className="grid max-w-3xl list-disc gap-1 pl-5 text-sm text-pretty" data-testid="taste-summary">
            {profile.summary.map((line, i) => (
              <li key={i}>{line}</li>
            ))}
          </ul>
        </Section>
      )}
      <Basis basis={profile.basis} />
      <Dimensions profile={profile} />
      <Sound profile={profile} />
      <Versions versions={profile.versions} />
      <Habits profile={profile} />
      <TasteTracks profile={profile} />
    </div>
  );
}

function Basis({ basis }: { basis: TasteProfile["basis"] }) {
  const facts = basisFacts(basis);
  return (
    <Section id="taste-basis" title="What it rests on" testId="taste-basis">
      <div className="grid max-w-3xl gap-1 text-sm">
        <p>{basis.description}</p>
        {facts.length > 0 && <p className="text-muted-foreground">{facts.join(", ").replace(/^./, (c) => c.toUpperCase())}.</p>}
        {basis.first_on && basis.last_on && (
          <p className="text-muted-foreground">
            From {dayText(basis.first_on)} to {dayText(basis.last_on)}.
          </p>
        )}
      </div>
      <BlendWarnings warnings={basis.warnings} label="About what it rests on" />
    </Section>
  );
}

function rows(shares: readonly TasteShare[]): BarRow[] {
  return shares.map((s) => ({ id: s.id, label: s.artist ? `${s.name} · ${s.artist}` : s.name, value: s.share * 100 }));
}

const SHOWN_DIMENSIONS: TasteDimension[] = ["artists", "genres", "subgenres", "decades", "albums", "languages", "moods", "version_types"];
const KNOWN: Partial<Record<TasteDimension, keyof TasteProfile["known"]>> = { genres: "genres", decades: "decades", languages: "languages", moods: "moods" };

/** Now and over the years, side by side (stacked on a phone), with what you chose yourself. */
function Dimensions({ profile }: { profile: TasteProfile }) {
  return (
    <Section
      id="taste-dimensions"
      title="Now and over the years"
      description={`“Now” is the last ${profile.now.days} days. Each number is that part of your plays.`}
      testId="taste-dimensions"
    >
      <div className="grid min-w-0 gap-6">
        {SHOWN_DIMENSIONS.map((d) => {
          const now = profile.now[d];
          const before = profile.long_term[d];
          const chosen = d in profile.chosen ? profile.chosen[d as keyof TasteProfile["chosen"]] : [];
          if (now.length === 0 && before.length === 0 && chosen.length === 0) return null;
          const known = KNOWN[d];
          const label = DIMENSION_LABELS[d];
          return (
            <section key={d} aria-labelledby={`taste-${d}`} className="grid min-w-0 gap-2 rounded-xl border p-4" data-testid={`taste-${d}`}>
              <h3 id={`taste-${d}`} className="text-base font-semibold">
                {label}
              </h3>
              {known !== undefined && profile.known[known] < 1 && (
                <p className="text-xs text-muted-foreground">Known for {percent(profile.known[known])} of your plays.</p>
              )}
              <div className="grid min-w-0 gap-4 md:grid-cols-2">
                <Column title="Now" shares={now} label={`${label} now`} />
                <Column title="Over the years" shares={before} label={`${label} over the years`} />
              </div>
              {chosen.length > 0 && (
                <p className="text-sm">
                  <span className="text-muted-foreground">From your likes and choices: </span>
                  {chosen
                    .slice(0, 8)
                    .map((s) => s.name)
                    .join(", ")}
                </p>
              )}
            </section>
          );
        })}
      </div>
    </Section>
  );
}

function Column({ title, shares, label }: { title: string; shares: readonly TasteShare[]; label: string }) {
  return (
    <div className="grid min-w-0 content-start gap-2">
      <h4 className="text-sm font-medium text-muted-foreground">{title}</h4>
      {shares.length === 0 ? <p className="text-sm text-muted-foreground">Nothing to go by.</p> : <BarList rows={rows(shares.slice(0, 8))} label={label} unit="percent" />}
    </div>
  );
}

const SOUND_WORDS: { key: "energy" | "danceability" | "bpm" | "loudness"; label: string; text: (v: number) => string }[] = [
  { key: "energy", label: "Energy", text: (v) => `${Math.round(v * 100)} of 100` },
  { key: "danceability", label: "Danceability", text: (v) => `${Math.round(v * 100)} of 100` },
  { key: "bpm", label: "Tempo", text: (v) => `${Math.round(v)} beats a minute` },
  { key: "loudness", label: "Loudness", text: (v) => `${v.toFixed(1)} dB` },
];

function Sound({ profile }: { profile: TasteProfile }) {
  const windows = [
    { id: "now", title: "Now", sound: profile.now.sound },
    { id: "long", title: "Over the years", sound: profile.long_term.sound },
  ];
  const any = windows.some((w) => SOUND_WORDS.some((s) => typeof w.sound[s.key] === "number"));
  return (
    <Section id="taste-sound" title="Sound" description="Averages of the analyzed audio of what you play." testId="taste-sound">
      {!any ? (
        <p className="text-sm text-muted-foreground">None of your music has been analyzed yet, so nothing is known about its sound.</p>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full min-w-[18rem] text-sm">
            <caption className="sr-only">The sound of your music, now and over the years</caption>
            <thead>
              <tr className="border-b text-left text-muted-foreground">
                <th scope="col" className="py-2 pr-4 font-medium">
                  Measure
                </th>
                {windows.map((w) => (
                  <th key={w.id} scope="col" className="py-2 pr-4 font-medium">
                    {w.title}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {SOUND_WORDS.map((s) => (
                <tr key={s.key} className="border-b last:border-0">
                  <th scope="row" className="py-2 pr-4 text-left font-medium">
                    {s.label}
                  </th>
                  {windows.map((w) => {
                    const v = w.sound[s.key];
                    return (
                      <td key={w.id} className="py-2 pr-4 tabular-nums">
                        {typeof v === "number" ? s.text(v) : <span className="text-muted-foreground">Not known</span>}
                      </td>
                    );
                  })}
                </tr>
              ))}
              <tr>
                <th scope="row" className="py-2 pr-4 text-left font-medium">
                  Analyzed
                </th>
                {windows.map((w) => (
                  <td key={w.id} className="py-2 pr-4 text-muted-foreground">
                    {percent(w.sound.analyzed)} of the plays
                  </td>
                ))}
              </tr>
            </tbody>
          </table>
        </div>
      )}
    </Section>
  );
}

const EXPLICIT_WORDS: Record<string, string> = { any: "Either version", explicit: "The explicit version first", clean: "The clean version first" };

function Versions({ versions }: { versions: TasteProfile["versions"] }) {
  return (
    <Section id="taste-versions" title="Versions" description="Which recordings of a song you prefer, as you chose in your settings." testId="taste-versions">
      <dl className="grid max-w-3xl gap-2 text-sm sm:grid-cols-[12rem_1fr]">
        <dt className="text-muted-foreground">Preference</dt>
        <dd>{VERSION_MODES[versions.mode] ?? versions.mode}</dd>
        {versions.preferred.length > 0 && (
          <>
            <dt className="text-muted-foreground">Preferred</dt>
            <dd>{versions.preferred.map((v) => v.name).join(", ")}</dd>
          </>
        )}
        {versions.excluded.length > 0 && (
          <>
            <dt className="text-muted-foreground">Left out</dt>
            <dd>{versions.excluded.map((v) => v.name).join(", ")}</dd>
          </>
        )}
        {versions.explicit && (
          <>
            <dt className="text-muted-foreground">Explicit content</dt>
            <dd>{EXPLICIT_WORDS[versions.explicit] ?? versions.explicit}</dd>
          </>
        )}
      </dl>
    </Section>
  );
}

function Habits({ profile }: { profile: TasteProfile }) {
  const habits = HABITS.map((h) => ({ id: h, words: habitText(h, profile.habits[h]) })).filter((h) => h.words !== null);
  const likes = profile.likes;
  const dislikes = profile.dislikes;
  return (
    <Section id="taste-habits" title="How you listen" testId="taste-habits">
      {habits.length === 0 ? (
        <p className="text-sm text-muted-foreground">There isn’t enough listening yet to say.</p>
      ) : (
        <dl className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
          {habits.map(({ id, words }) => (
            <div key={id} className="grid gap-0.5 rounded-xl border px-3 py-2">
              <dt className="text-xs text-muted-foreground">{words!.label}</dt>
              <dd className="text-xl font-semibold tabular-nums">{words!.value}</dd>
              <dd className="text-xs text-muted-foreground">{words!.description}</dd>
            </div>
          ))}
        </dl>
      )}
      <p className="text-sm text-muted-foreground">
        Likes and good ratings: {likes.tracks.toLocaleString("en-US")} tracks, {likes.albums.toLocaleString("en-US")} albums, {likes.artists.toLocaleString("en-US")} artists,{" "}
        {likes.genres.toLocaleString("en-US")} genres. Dislikes: {(dislikes.tracks + dislikes.albums + dislikes.artists + dislikes.genres).toLocaleString("en-US")}.
      </p>
    </Section>
  );
}

const TRACK_LISTS: { id: keyof TasteProfile["tracks"]; title: string; description: string }[] = [
  { id: "strongest", title: "What you love most", description: "The recordings your taste rests on most." },
  { id: "discovered", title: "Found lately", description: "Recordings new to you that you kept playing." },
  { id: "forgotten", title: "Not played in a while", description: "Favorites you haven’t played for a long time." },
];

function TasteTracks({ profile }: { profile: TasteProfile }) {
  const lists = TRACK_LISTS.filter((l) => profile.tracks[l.id].length > 0);
  if (lists.length === 0) return null;
  return (
    <div className="grid min-w-0 gap-8">
      {lists.map((l) => (
        <Section key={l.id} id={`taste-tracks-${l.id}`} title={l.title} description={l.description} testId={`taste-tracks-${l.id}`}>
          <OwnTrackList items={profile.tracks[l.id]} label={l.title} />
        </Section>
      ))}
    </div>
  );
}

/** Your own tracks (not in any Blend): playable ones play as usual, the rest say why they can't. */
function OwnTrackList({ items, label }: { items: readonly BlendItem[]; label: string }) {
  const playable = items.filter(isPlayableItem);
  const tracks = playable.map((i) => i.track);
  return (
    <div role="list" aria-label={label} className="grid min-w-0 gap-0.5">
      {items.map((item, index) =>
        isPlayableItem(item) ? (
          <TrackRow key={`${item.key}:${index}`} track={item.track} number={index + 1} onPlay={() => playTracks(tracks, tracks.indexOf(item.track))} showAlbum />
        ) : (
          <div key={`${item.key}:${index}`} role="listitem" className="grid min-w-0 grid-cols-[2rem_1fr] items-center gap-3 rounded-md px-2 py-2 text-sm">
            <span className="text-right tabular-nums text-muted-foreground">{index + 1}</span>
            <span className="min-w-0">
              <span className="block truncate">{item.reference?.title ?? "Unknown track"}</span>
              <span className="block truncate text-xs text-muted-foreground">
                {[item.reference?.artist, item.reference?.reason_label].filter(Boolean).join(" · ")}
              </span>
            </span>
          </div>
        ),
      )}
    </div>
  );
}

// --- the taste document -------------------------------------------------------------------------------------------

const INCLUDES: { id: keyof TasteIncludes; fallback: string; description: string }[] = [
  { id: "artists", fallback: "Artists", description: "Your artists and how much each counts, with MusicBrainz ids where known." },
  { id: "tracks", fallback: "Tracks", description: "Your strongest recordings by title and artist, with ISRCs and MusicBrainz ids where known." },
  { id: "genres", fallback: "Genres", description: "Genres, with languages, decades and the sound of your music." },
  { id: "history", fallback: "Listening history", description: "What you played counts. Off: only your likes, ratings and choices." },
  { id: "historical", fallback: "Older listening", description: "Also listening from more than 12 months ago." },
  { id: "explicit_preference", fallback: "Explicit content", description: "Whether you prefer clean or explicit versions." },
];

const NONE: TasteIncludes = { artists: false, tracks: false, genres: false, history: false, historical: false, explicit_preference: false };

function TasteDownload() {
  const switches = useBlendOptions().data?.switches;
  const [include, setInclude] = useState<TasteIncludes>({ ...NONE, artists: true, genres: true });
  const [days, setDays] = useState<number>(EXPORT_DEFAULT_DAYS);
  const daysOk = Number.isInteger(days) && days >= 1 && days <= EXPORT_MAX_DAYS;
  const download = useMutation({
    mutationFn: () => tasteApi.export(include, days),
    onSuccess: (document) => {
      saveTextFile(tasteFileName(), JSON.stringify(document, null, 2), "application/json");
      toast.success("Your taste document was downloaded.");
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t make your taste document.")),
  });
  return (
    <Section
      id="taste-download"
      title="Download your taste"
      description="A file to take to a Blend on another Sonara server, where you upload it yourself as a guest. Servers never exchange anything."
      testId="taste-download"
    >
      <form
        className="grid max-w-3xl gap-4 rounded-xl border p-4"
        onSubmit={(event) => {
          event.preventDefault();
          if (includesSomething(include) && daysOk) download.mutate();
        }}
      >
        <fieldset className="grid gap-3">
          <legend className="mb-1 text-sm font-medium">What goes in (the rest stays out)</legend>
          {INCLUDES.map((option) => {
            const id = `taste-include-${option.id}`;
            return (
              <div key={option.id} className="flex items-start gap-3">
                <Checkbox
                  id={id}
                  checked={include[option.id]}
                  onCheckedChange={(checked) => setInclude({ ...include, [option.id]: checked === true })}
                  aria-describedby={`${id}-description`}
                  className="mt-0.5"
                />
                <div className="grid gap-0.5">
                  <Label htmlFor={id} className="text-sm font-medium">
                    {labelOf(switches, option.id) ?? option.fallback}
                  </Label>
                  <p id={`${id}-description`} className="text-xs text-muted-foreground">
                    {option.description}
                  </p>
                </div>
              </div>
            );
          })}
          {!includesSomething(include) && (
            <p className="text-sm text-destructive" role="alert">
              Choose artists, tracks or genres: without one of them there’s nothing to take.
            </p>
          )}
        </fieldset>
        <FormField
          label="Valid for"
          hint={`1 to ${EXPORT_MAX_DAYS} days. After that no Sonara reads it.`}
          error={daysOk ? null : `Enter a whole number of days from 1 to ${EXPORT_MAX_DAYS}.`}
          className="max-w-48"
        >
          {(control) => <NumberInput {...control} value={days} onValueChange={setDays} suffix="days" />}
        </FormField>
        <div className="grid gap-1 text-sm">
          <p>
            <span className="font-medium">In it:</span> names and weights, MusicBrainz ids and ISRCs, the switches you chose here, when it was made and until when it’s valid.
          </p>
          <p>
            <span className="font-medium">Never in it:</span> your name, plays, dates of plays, files, or ids of this server’s music.
          </p>
        </div>
        <Button type="submit" className="justify-self-start" disabled={!includesSomething(include) || !daysOk || download.isPending} data-testid="taste-download-button">
          <Download aria-hidden /> {download.isPending ? "Making it…" : "Download"}
        </Button>
      </form>
    </Section>
  );
}

// --- taste extensions -----------------------------------------------------------------------------------------------

/** The extensions that add to your own taste, each turned on by you (`modules` in your Blend preferences). */
function TasteModules() {
  const client = useQueryClient();
  const options = useBlendOptions();
  const listing = useQuery({ queryKey: tasteKeys.extensions, queryFn: tasteApi.extensions, retry: retryBlends });
  const preferences = useQuery({ queryKey: blendKeys.preferences, queryFn: blendsApi.preferences, retry: retryBlends });
  const save = useMutation({
    mutationFn: (modules: string[]) => blendsApi.savePreferences({ modules }),
    onSuccess: (saved: BlendPreferences) => {
      client.setQueryData(blendKeys.preferences, saved);
      void client.invalidateQueries({ queryKey: tasteKeys.extensions });
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t change that.")),
  });
  const personal = new Set((listing.data?.kinds ?? []).filter((k) => k.personal).map((k) => k.id));
  const items = (listing.data?.items ?? []).filter((i) => personal.has(i.kind));
  const switchName = labelOf(options.data?.switches, "modules") ?? "Modules";
  if (listing.isPending || preferences.isPending) return null;
  if (listing.isError || preferences.isError) {
    return (
      <Section id="taste-modules" title="Extensions of your taste">
        <QueryProblem error={listing.error ?? preferences.error} what="the extensions" onRetry={() => void (listing.isError ? listing.refetch() : preferences.refetch())} />
      </Section>
    );
  }
  const on = preferences.data.modules;
  return (
    <Section
      id="taste-modules"
      title="Extensions of your taste"
      description={`Modules of this server that can add to your taste profile, each only when you turn it on. An extension only ever gets the taste of people who allow it with the switch “${switchName}” in a Blend, and never their name.`}
      testId="taste-modules"
    >
      {items.length === 0 ? (
        <EmptyState icon={Puzzle} title="No taste extensions on this server" description="When an administrator enables a module that adds to taste profiles, it appears here." />
      ) : (
        <div className="grid max-w-3xl divide-y rounded-xl border px-4">
          {items.map((item) => (
            <SwitchRow
              key={`${item.module_id}:${item.key}`}
              title={
                <span className="flex flex-wrap items-center gap-2">
                  {item.label}
                  <ToneBadge tone="neutral">{item.module_name}</ToneBadge>
                </span>
              }
              description={item.description}
              disabled={save.isPending}
              control={(props) => (
                <Switch {...props} checked={on.includes(item.module_id)} disabled={save.isPending} onCheckedChange={(checked) => save.mutate(withModule(on, item.module_id, checked))} />
              )}
            />
          ))}
        </div>
      )}
    </Section>
  );
}
