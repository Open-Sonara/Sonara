"use client";

/** Sonara Blend (Phase 42), guests (BQ): what a guest enters: artists, genres, a few answers, a list they bring. */
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Plus, X } from "lucide-react";
import { useRef, useState } from "react";
import { FormAlert } from "@/components/auth/form-alert";
import { Button } from "@/components/ui/button";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { Textarea } from "@/components/ui/textarea";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { guestApi, guestKeys, MAX_ARTISTS, MAX_GENRES, MAX_IMPORT_CHARACTERS, retryGuest, type GuestAnswers, type GuestArtist, type GuestMe, type GuestMusic } from "@/lib/blend/guest-client";
import type { GuestSession } from "@/lib/blend/guest-session";
import { languageLabel } from "@/lib/metadata/languages";
import { Chip, ChipGroup, Question, Section } from "./parts";
import { guestTracksQuery, useGuestFailure } from "./shared";

export interface MusicDraft {
  artists: GuestArtist[];
  genres: string[];
  answers: GuestAnswers;
}

export const draftOf = (music: GuestMusic): MusicDraft => ({ artists: music.artists, genres: music.genres, answers: music.answers });

const sameSet = (a: readonly (string | number)[], b: readonly (string | number)[]) => a.length === b.length && a.every((x) => b.includes(x));

export function sameDraft(a: MusicDraft, b: MusicDraft): boolean {
  return (
    sameSet(a.artists.map((x) => x.name), b.artists.map((x) => x.name)) &&
    sameSet(a.genres, b.genres) &&
    (["discovery", "energy", "versions", "explicit"] as const).every((k) => a.answers[k] === b.answers[k]) &&
    sameSet(a.answers.decades, b.answers.decades) &&
    sameSet(a.answers.languages, b.answers.languages)
  );
}

const toggled = <T,>(list: readonly T[], value: T): T[] => (list.includes(value) ? list.filter((x) => x !== value) : [...list, value]);
const sameName = (a: string, b: string) => a.localeCompare(b, undefined, { sensitivity: "accent" }) === 0;

function Artists({ session, me, artists, onChange }: { session: GuestSession; me: GuestMe; artists: GuestArtist[]; onChange: (artists: GuestArtist[]) => void }) {
  const [typed, setTyped] = useState("");
  const input = useRef<HTMLInputElement>(null);
  const playlist = useInfiniteQuery(guestTracksQuery(session, me));
  const full = artists.length >= MAX_ARTISTS;
  const has = (name: string) => artists.some((a) => sameName(a.name, name));
  const add = (artist: GuestArtist) => {
    if (!full && !has(artist.name)) onChange([...artists, artist]);
  };
  const heard = new Map<string, GuestArtist>();
  for (const track of playlist.data?.pages[0]?.items ?? []) for (const a of track.artists) if (!has(a.name)) heard.set(a.name, a);
  const addTyped = () => {
    const name = typed.trim();
    if (!name) return;
    add({ name });
    setTyped("");
    input.current?.focus();
  };
  return (
    <div className="grid gap-3">
      <div className="flex items-end gap-2">
        <FormField label="Add an artist" className="min-w-0 flex-1">
          {(props) => (
            <Input
              {...props}
              ref={input}
              value={typed}
              maxLength={120}
              disabled={full}
              autoComplete="off"
              onChange={(e) => setTyped(e.target.value)}
              onKeyDown={(e) => {
                if (e.key !== "Enter" || e.nativeEvent.isComposing) return;
                e.preventDefault(); // adds the artist instead of sending the form
                addTyped();
              }}
            />
          )}
        </FormField>
        <Button type="button" variant="outline" onClick={addTyped} disabled={full || !typed.trim()}>
          <Plus aria-hidden /> Add
        </Button>
      </div>
      {full && <p className="text-sm text-muted-foreground">You can choose up to {MAX_ARTISTS} artists.</p>}
      {artists.length > 0 && (
        <ul className="flex flex-wrap gap-2" aria-label="Your artists">
          {artists.map((artist) => (
            <li key={artist.name} className="inline-flex max-w-full items-center gap-1 rounded-full border bg-muted/50 py-0.5 pr-0.5 pl-3 text-sm">
              <span className="truncate">{artist.name}</span>
              <Button
                type="button"
                variant="ghost"
                size="icon-sm"
                className="rounded-full"
                aria-label={`Remove ${artist.name}`}
                onClick={() => {
                  onChange(artists.filter((a) => a !== artist));
                  input.current?.focus();
                }}
              >
                <X aria-hidden />
              </Button>
            </li>
          ))}
        </ul>
      )}
      {heard.size > 0 && !full && (
        <ChipGroup label="From the playlist">
          {[...heard.values()].slice(0, 12).map((artist) => (
            <Chip key={artist.name} pressed={false} onClick={() => add(artist)}>
              {artist.name}
            </Chip>
          ))}
        </ChipGroup>
      )}
    </div>
  );
}

function Bring({ session, me }: { session: GuestSession; me: GuestMe }) {
  const queryClient = useQueryClient();
  const failed = useGuestFailure(session);
  const [text, setText] = useState("");
  const [problem, setProblem] = useState<string | null>(null);
  const file = useRef<HTMLInputElement>(null);
  const store = (fresh: GuestMe) => queryClient.setQueryData(guestKeys.me(session.ref), fresh);
  const bring = useMutation({
    mutationFn: (value: string) => guestApi.importMusic(session.token, value),
    onSuccess: (done) => {
      store(done.me);
      setText("");
    },
    onError: (error) => {
      const said = isApiError(error) ? error.fields.text?.[0] : undefined;
      if (said) setProblem(said);
      else failed(error, "Couldn’t bring this list.");
    },
  });
  const forget = useMutation({
    mutationFn: (what: "list" | "profile") => guestApi.saveMusic(session.token, { clear: [what] }),
    onSuccess: store,
    onError: (error) => failed(error, "Couldn’t remove it."),
  });
  const { list_tracks: listed, profile } = me.music;
  const tracks = (n: number) => `${n.toLocaleString("en-US")} ${n === 1 ? "track" : "tracks"}`;
  const choose = async (chosen: File | undefined) => {
    if (!chosen) return;
    setProblem(null);
    if (chosen.size > MAX_IMPORT_CHARACTERS * 4) {
      setProblem("This file is too large.");
      return;
    }
    const content = await chosen.text();
    if (content.length > MAX_IMPORT_CHARACTERS) setProblem("This file is too large.");
    else setText(content);
  };
  return (
    <div className="grid gap-3">
      {(listed > 0 || profile) && (
        <ul className="grid gap-2" aria-label="What you brought">
          {(["list", "profile"] as const)
            .filter((what) => (what === "list" ? listed > 0 : profile))
            .map((what) => (
              <li key={what} className="flex flex-wrap items-center justify-between gap-2 rounded-lg border px-3 py-2 text-sm">
                {what === "list" ? `A list of ${tracks(listed)}` : "A Sonara taste profile"}
                <Button type="button" variant="ghost" size="sm" disabled={forget.isPending} onClick={() => forget.mutate(what)} aria-label={what === "list" ? "Remove the list" : "Remove the taste profile"}>
                  Remove
                </Button>
              </li>
            ))}
        </ul>
      )}
      <FormField
        label="Your list"
        error={problem}
        hint="One track per line, as “Artist - Title”, or the content of a CSV or M3U file. Up to 500 tracks; only titles and artists are kept. A new list replaces the one before."
      >
        {(props) => (
          <Textarea
            {...props}
            value={text}
            rows={5}
            maxLength={MAX_IMPORT_CHARACTERS}
            className="max-h-60 font-mono text-xs"
            spellCheck={false}
            onChange={(e) => {
              setText(e.target.value);
              setProblem(null);
            }}
          />
        )}
      </FormField>
      <div className="flex flex-wrap gap-2">
        <Button type="button" disabled={!text.trim() || bring.isPending} onClick={() => bring.mutate(text)}>
          {bring.isPending ? "Reading the list…" : "Use this list"}
        </Button>
        <input
          ref={file}
          type="file"
          className="sr-only"
          tabIndex={-1}
          aria-hidden
          data-testid="guest-file"
          accept=".txt,.csv,.tsv,.m3u,.m3u8,.json,text/plain,text/csv,application/json"
          onChange={(e) => {
            void choose(e.target.files?.[0]);
            e.target.value = "";
          }}
        />
        <Button type="button" variant="outline" onClick={() => file.current?.click()}>
          Choose a file
        </Button>
      </div>
      <p role="status" className="text-sm text-muted-foreground">
        {bring.data &&
          !bring.isPending &&
          (bring.data.kind === "profile"
            ? "Your taste profile is in."
            : `${tracks(bring.data.tracks)} read.${bring.data.skipped ? ` ${bring.data.skipped.toLocaleString("en-US")} ${bring.data.skipped === 1 ? "line was" : "lines were"} left out: no title, listed twice or past the limit.` : ""}`)}
      </p>
    </div>
  );
}

export function GuestMusicTab({
  session,
  me,
  draft,
  changed,
  onChange,
}: {
  session: GuestSession;
  me: GuestMe;
  draft: MusicDraft;
  changed: boolean;
  onChange: (draft: MusicDraft | null) => void;
}) {
  const queryClient = useQueryClient();
  const failed = useGuestFailure(session);
  const options = useQuery({
    queryKey: guestKeys.options(session.ref),
    queryFn: ({ signal }) => guestApi.options(session.token, signal),
    staleTime: Infinity,
    retry: retryGuest,
  });
  const save = useMutation({
    mutationFn: () => guestApi.saveMusic(session.token, draft),
    onSuccess: (fresh) => {
      queryClient.setQueryData(guestKeys.me(session.ref), fresh);
      onChange(null);
    },
    onError: (error) => {
      if (!isApiError(error) || error.status !== 422) failed(error, "Couldn’t save your choices.");
    },
  });
  const set = (part: Partial<MusicDraft>) => onChange({ ...draft, ...part });
  const answer = (part: Partial<GuestAnswers>) => set({ answers: { ...draft.answers, ...part } });
  const refused = isApiError(save.error) && save.error.status === 422 ? (Object.values(save.error.fields)[0]?.[0] ?? errorMessage(save.error)) : null;
  const { answers } = draft;
  return (
    <div className="grid gap-8">
      <form
        className="grid gap-8 [&_button]:scroll-mb-20 [&_input]:scroll-mb-20"
        onSubmit={(event) => {
          event.preventDefault();
          save.mutate();
        }}
      >
        <Section title="Artists you like" description="Type any artist. This page doesn’t tell whether the server has their music.">
          <Artists session={session} me={me} artists={draft.artists} onChange={(artists) => set({ artists })} />
        </Section>
        {options.error ? (
          <ErrorState error={options.error} title="Couldn’t load the genres" onRetry={() => void options.refetch()} />
        ) : !options.data ? (
          <LoadingRegion label="Loading the choices">
            <ListSkeleton rows={2} />
          </LoadingRegion>
        ) : (
          <>
            <Section title="Genres you like" description={`Up to ${MAX_GENRES}.`}>
              <div role="group" aria-label="Genres" className="flex flex-wrap gap-2">
                {options.data.genres.map((g) => (
                  <Chip key={g.slug} pressed={draft.genres.includes(g.slug)} disabled={draft.genres.length >= MAX_GENRES} onClick={() => set({ genres: toggled(draft.genres, g.slug) })}>
                    {g.name}
                  </Chip>
                ))}
              </div>
            </Section>
            <Section title="What you feel like">
              <div className="grid gap-5">
                <Question label="Music you know, or new to you" value={answers.discovery} onChange={(discovery) => answer({ discovery })} answers={[{ value: "familiar", label: "Music I know" }, { value: "new", label: "New to me" }]} />
                <Question label="Calm or energetic" value={answers.energy} onChange={(energy) => answer({ energy })} answers={[{ value: "calm", label: "Calm" }, { value: "energetic", label: "Energetic" }]} />
                <Question label="Versions" value={answers.versions} onChange={(versions) => answer({ versions })} answers={[{ value: "original", label: "Original recordings" }, { value: "any", label: "Remixes, covers and live too" }]} />
                <Question label="Explicit lyrics" value={answers.explicit} onChange={(explicit) => answer({ explicit })} answers={[{ value: "any", label: "Fine" }, { value: "clean", label: "Rather not" }]} />
                <ChipGroup label="Decades">
                  {options.data.decades.map((d) => (
                    <Chip key={d} pressed={answers.decades.includes(d)} onClick={() => answer({ decades: toggled(answers.decades, d) })}>
                      {d}s
                    </Chip>
                  ))}
                </ChipGroup>
                <ChipGroup label="Languages" hint="Up to 20.">
                  {options.data.languages.map((code) => (
                    <Chip key={code} pressed={answers.languages.includes(code)} disabled={answers.languages.length >= 20} onClick={() => answer({ languages: toggled(answers.languages, code) })}>
                      {languageLabel(code)}
                    </Chip>
                  ))}
                </ChipGroup>
              </div>
            </Section>
          </>
        )}
        <FormAlert>{refused}</FormAlert>
        <div className="sticky bottom-0 -mx-4 flex flex-wrap items-center gap-3 border-t bg-background/95 px-4 py-3 sm:mx-0 sm:px-0">
          <Button type="submit" disabled={!changed || save.isPending}>
            {save.isPending ? "Saving…" : "Save"}
          </Button>
          <p role="status" className="text-sm text-muted-foreground">
            {changed ? "You have changes that aren’t saved." : save.isSuccess ? "Saved. They count from the next playlist on." : ""}
          </p>
        </div>
      </form>
      <Section title="Bring a list" description="Songs you like, or the taste profile you downloaded from your own Sonara.">
        <Bring session={session} me={me} />
      </Section>
    </div>
  );
}
