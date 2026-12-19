"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { EyeOff, Plus, Search, X } from "lucide-react";
import Link from "next/link";
import { useEffect, useState, type FormEvent } from "react";
import { toast } from "sonner";
import { DemoReason } from "@/components/demo/demo-reason";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { CopyButton } from "@/components/ui/copy-button";
import { useDemoRestriction } from "@/lib/auth/use-demo";
import { SelectField } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { artistsApi, developerApi, searchApi, servicesApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import type { PublicProfile, PublicProfileUpdate } from "@/lib/api/types";
import { handleProblem, privateUntilText, publicUrls } from "@/lib/developer/developer";
import { insightsPageBuilt } from "@/lib/insights/nav";
import { usePlaylistsIndex } from "@/lib/library/use-playlists";
import { HISTORY_STATES } from "@/lib/services/services";
import { useWorkspace } from "@/lib/workspace/use-workspace";
import { SettingsSection } from "./settings-section";

const PROFILE_KEY = ["me", "public-profile"] as const;
const HISTORY_KEY = ["me", "history-import"] as const;

function useSaveProfile() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (body: PublicProfileUpdate) => developerApi.savePublicProfile(body),
    onSuccess: (saved) => queryClient.setQueryData(PROFILE_KEY, saved),
  });
}

/** Pick artists by searching the library; chosen ones show as removable chips. */
export function ArtistPicker({
  ids,
  onChange,
  label = "Hidden artists",
  verb = "Hide",
  testId = "hidden-artists",
}: {
  ids: string[];
  onChange: (ids: string[]) => void;
  label?: string;
  verb?: string;
  testId?: string;
}) {
  const [q, setQ] = useState("");
  const [debounced, setDebounced] = useState("");
  useEffect(() => {
    const t = window.setTimeout(() => setDebounced(q.trim()), 300);
    return () => window.clearTimeout(t);
  }, [q]);
  const results = useQuery({ queryKey: ["search", "hidden-artists", debounced], queryFn: ({ signal }) => searchApi.search(debounced, 8, signal), enabled: debounced.length >= 2 });
  const names = useQuery({
    queryKey: ["artists", "names", ids],
    queryFn: async () => Object.fromEntries(await Promise.all(ids.map(async (id) => [id, await artistsApi.get(id).then((a) => a.name).catch(() => "An artist no longer in the library")]))),
    enabled: ids.length > 0,
  });
  return (
    <div className="grid gap-2" data-testid={testId}>
      <p className="text-sm font-medium">{label}</p>
      {ids.length > 0 && (
        <ul className="flex flex-wrap gap-1.5" aria-label={label}>
          {ids.map((id) => (
            <li key={id} className="flex items-center gap-1 rounded-full border bg-background/40 py-0.5 pr-1 pl-3 text-sm">
              {names.data?.[id] ?? "…"}
              <Button type="button" size="icon-xs" variant="ghost" aria-label={`Remove ${names.data?.[id] ?? "this artist"}`} onClick={() => onChange(ids.filter((x) => x !== id))}>
                <X aria-hidden />
              </Button>
            </li>
          ))}
        </ul>
      )}
      <div className="relative max-w-md">
        <Search className="pointer-events-none absolute top-1/2 left-3 size-4 -translate-y-1/2 text-muted-foreground" aria-hidden />
        <Input value={q} onChange={(e) => setQ(e.target.value)} placeholder={`Search for an artist (${verb.toLowerCase()})`} aria-label={`Search for an artist: ${label}`} className="pl-9" />
      </div>
      {debounced.length >= 2 && results.data && (
        <ul className="grid max-w-md gap-1" aria-label="Artists found">
          {results.data.artists.length === 0 ? (
            <li className="text-sm text-muted-foreground">No artists found.</li>
          ) : (
            results.data.artists
              .filter((a) => !ids.includes(a.id))
              .map((a) => (
                <li key={a.id}>
                  <Button type="button" variant="ghost" size="sm" className="w-full justify-start" onClick={() => {
                      onChange([...ids, a.id]);
                      setQ("");
                    }}>
                    {verb === "Hide" ? <EyeOff aria-hidden /> : <Plus aria-hidden />} {verb} {a.name}
                  </Button>
                </li>
              ))
          )}
        </ul>
      )}
    </div>
  );
}

function ProfileForm({ profile }: { profile: PublicProfile }) {
  const save = useSaveProfile();
  const playlists = usePlaylistsIndex();
  const insights = useWorkspace().data?.insights === true;
  const [handle, setHandle] = useState(profile.handle ?? "");
  const [handleError, setHandleError] = useState<string | null>(null);
  const [minutes, setMinutes] = useState("60");
  const update = async (body: PublicProfileUpdate, success?: string) => {
    try {
      await save.mutateAsync(body);
      if (success) toast.success(success);
      return true;
    } catch (error) {
      if (isApiError(error) && error.fieldErrors.handle) setHandleError(error.fieldErrors.handle);
      else toast.error(errorMessage(error, "Couldn’t save your public profile."));
      return false;
    }
  };
  const submitHandle = async (e: FormEvent) => {
    e.preventDefault();
    const value = handle.trim().toLowerCase();
    const problem = handleProblem(value);
    setHandleError(problem);
    if (problem) return;
    if (await update({ handle: value || null }, value ? `Your handle is “${value}”.` : "Handle removed.")) setHandle(value);
  };
  const origin = typeof window === "undefined" ? "" : window.location.origin;
  const own = (playlists.data?.playlists ?? []).filter((p) => p.is_owner);
  const privateText = privateUntilText(profile.private_until);
  return (
    <div className="grid gap-5" data-testid="public-profile">
      <form onSubmit={submitHandle} noValidate className="grid gap-2">
        <FormField label="Public handle" error={handleError} hint="3–32 lower-case letters, digits, “-” and “_”, starting with a letter or digit. Never your login name unless you type it." optional>
          {(control) => (
            <div className="flex max-w-md gap-2">
              <Input {...control} value={handle} onChange={(e) => setHandle(e.target.value)} autoComplete="off" spellCheck={false} maxLength={32} />
              <Button type="submit" variant="outline" disabled={save.isPending || handle.trim().toLowerCase() === (profile.handle ?? "")}>
                Save
              </Button>
            </div>
          )}
        </FormField>
      </form>
      <div className="grid gap-1">
        <SwitchRow
          className="pt-0"
          title="Share what I’m playing"
          description="Public Now Playing and the widgets. Off by default."
          disabled={!profile.handle}
          control={(p) => <Switch {...p} checked={profile.now_playing} disabled={!profile.handle || save.isPending} onCheckedChange={(v) => void update({ now_playing: v })} />}
        />
        <SwitchRow
          title="Share my listening history"
          description="Recently played tracks."
          disabled={!profile.handle}
          control={(p) => <Switch {...p} checked={profile.history} disabled={!profile.handle || save.isPending} onCheckedChange={(v) => void update({ history: v })} />}
        />
        <SwitchRow
          title="Share my statistics"
          description="30-day totals with your top five tracks and artists. Nothing from private sessions or of hidden artists and playlists is in them."
          disabled={!profile.handle}
          control={(p) => <Switch {...p} checked={profile.statistics} disabled={!profile.handle || save.isPending} onCheckedChange={(v) => void update({ statistics: v })} />}
        />
        <SwitchRow
          title="Hide explicit tracks"
          description="They show as not playing. On by default."
          control={(p) => <Switch {...p} checked={profile.hide_explicit} disabled={save.isPending} onCheckedChange={(v) => void update({ hide_explicit: v })} />}
        />
      </div>
      {!profile.handle && <p className="text-sm text-muted-foreground">Choose a handle to share anything here. Without one, none of this is public.</p>}
      {insightsPageBuilt("shared") && insights && (
        <p className="text-sm text-pretty text-muted-foreground" data-testid="to-insights-profile">
          More statistics, each with its own time, are on your{" "}
          <Link href="/insights/shared?view=profile" className="rounded-sm font-medium text-foreground underline underline-offset-4 outline-none focus-visible:ring-2 focus-visible:ring-ring">
            public page in Insights
          </Link>
          . What you hide here is hidden there too.
        </p>
      )}
      <ArtistPicker ids={profile.hidden_artist_ids} onChange={(ids) => void update({ hidden_artist_ids: ids })} />
      <fieldset className="grid gap-2" data-testid="hidden-playlists">
        <legend className="mb-1 text-sm font-medium">Hidden playlists</legend>
        <p className="text-xs text-muted-foreground">Tracks played from these playlists aren’t shown publicly.</p>
        {own.length === 0 ? (
          <p className="text-sm text-muted-foreground">You have no playlists.</p>
        ) : (
          <ul className="grid gap-1.5 sm:grid-cols-2">
            {own.map((p) => (
              <li key={p.id} className="flex items-center gap-2">
                <Checkbox
                  id={`hide-${p.id}`}
                  checked={profile.hidden_playlist_ids.includes(p.id)}
                  onCheckedChange={(v) => void update({ hidden_playlist_ids: v === true ? [...profile.hidden_playlist_ids, p.id] : profile.hidden_playlist_ids.filter((x) => x !== p.id) })}
                />
                <Label htmlFor={`hide-${p.id}`} className="min-w-0 truncate font-normal">
                  {p.name}
                </Label>
              </li>
            ))}
          </ul>
        )}
      </fieldset>
      <div className="grid gap-2 rounded-xl border bg-background/40 p-3" data-testid="private-session">
        <p className="text-sm font-medium">Private listening session</p>
        <p className="text-sm text-muted-foreground" aria-live="polite">
          {profile.private_session && privateText ? `${privateText}: nothing you play is shared.` : "Pause sharing for a while without changing your settings."}
        </p>
        <div className="flex flex-wrap items-end gap-2">
          {profile.private_session ? (
            <Button type="button" variant="outline" size="sm" disabled={save.isPending} onClick={() => void update({ private_minutes: 0 }, "Private session ended.")}>
              End private session
            </Button>
          ) : (
            <>
              <FormField label="For" className="w-40">
                {(control) => (
                  <SelectField
                    {...control}
                    value={minutes}
                    onValueChange={setMinutes}
                    options={[
                      { value: "30", label: "30 minutes" },
                      { value: "60", label: "1 hour" },
                      { value: "240", label: "4 hours" },
                      { value: "1440", label: "24 hours" },
                    ]}
                  />
                )}
              </FormField>
              <Button type="button" variant="outline" size="sm" disabled={save.isPending} onClick={() => void update({ private_minutes: Number(minutes) }, "Private session started.")}>
                Start private session
              </Button>
            </>
          )}
        </div>
      </div>
      {profile.handle && (
        <div className="grid gap-2" data-testid="public-urls">
          <p className="text-sm font-medium">Your public addresses</p>
          <p className="text-xs text-muted-foreground">Each one answers only while you share it; otherwise it’s “not found”.</p>
          <ul className="grid gap-2">
            {publicUrls(origin, profile.handle).map((u) => (
              <li key={u.url} className="grid min-w-0 gap-1">
                <span className="text-xs text-muted-foreground">{u.label}</span>
                <div className="flex min-w-0 items-center gap-2">
                  <code className="min-w-0 flex-1 rounded-md border bg-background/40 px-2 py-1 font-mono text-xs break-all">{u.url}</code>
                  <CopyButton value={u.url} label="Copy" />
                </div>
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}

export function PublicProfileSection() {
  const profile = useQuery({ queryKey: PROFILE_KEY, queryFn: developerApi.publicProfile });
  const demo = useDemoRestriction("public_sharing");
  return (
    <SettingsSection id="public-profile" title="Public profile" description="Share what you play on a public page, in widgets or with other apps. Everything is off until you turn it on.">
      {profile.isPending ? (
        <Skeleton className="h-40" />
      ) : profile.isError ? (
        <ErrorState error={profile.error} title="Couldn’t load your public profile" onRetry={() => void profile.refetch()} />
      ) : demo ? (
        // Demo guests see the settings, switched off: nothing about a guest becomes public.
        <div className="grid gap-3">
          <DemoReason id="public-profile-demo" />
          <fieldset disabled aria-describedby="public-profile-demo" className="m-0 min-w-0 border-0 p-0 opacity-70">
            <ProfileForm profile={profile.data} />
          </fieldset>
        </div>
      ) : (
        <ProfileForm profile={profile.data} />
      )}
    </SettingsSection>
  );
}

export function HistoryImportSection() {
  const queryClient = useQueryClient();
  const [username, setUsername] = useState("");
  const [problem, setProblem] = useState<string | null>(null);
  const status = useQuery({
    queryKey: HISTORY_KEY,
    queryFn: servicesApi.historyStatus,
    refetchInterval: (q) => (q.state.data?.status && ["queued", "running"].includes(q.state.data.status.state) ? 2000 : false),
  });
  const start = useMutation({
    mutationFn: () => servicesApi.importHistory(username.trim()),
    onSuccess: () => {
      toast.success("Importing your listens in the background.");
      void queryClient.invalidateQueries({ queryKey: HISTORY_KEY });
    },
    onError: (error) => {
      if (isApiError(error) && error.status === 409) setProblem("Listening history is turned off, so there’s nowhere to import into. Turn it on above first.");
      else setProblem(errorMessage(error, "Couldn’t start the import."));
    },
  });
  const s = status.data?.status;
  const running = Boolean(s && ["queued", "running"].includes(s.state));
  return (
    <SettingsSection
      id="history-import"
      title="Import listening history"
      description="Bring in your public listens from ListenBrainz. Listens of recordings that aren’t in this library are kept too and count once the track arrives. Each listen is added once: a listen Sonara already has is linked, not added again, and importing again brings in only newer listens."
    >
      <form
        noValidate
        className="flex max-w-md flex-wrap items-end gap-2"
        onSubmit={(e) => {
          e.preventDefault();
          setProblem(null);
          if (username.trim()) start.mutate();
        }}
        data-testid="history-import"
      >
        <FormField label="ListenBrainz user name" className="min-w-48 flex-1">
          {(control) => <Input {...control} value={username} onChange={(e) => setUsername(e.target.value)} autoComplete="off" spellCheck={false} maxLength={64} />}
        </FormField>
        <Button type="submit" variant="outline" disabled={!username.trim() || start.isPending || running}>
          {running ? "Importing…" : "Import"}
        </Button>
      </form>
      {problem && (
        <p role="alert" className="text-sm text-destructive">
          {problem}
        </p>
      )}
      {s && (
        <div className="grid gap-1 text-sm" aria-live="polite" data-testid="history-import-status">
          <p>
            <span className="font-medium">{HISTORY_STATES[s.state] ?? s.state}</span> · {s.username}
          </p>
          <p className="text-muted-foreground">
            {s.fetched.toLocaleString("en-US")} fetched · {s.added.toLocaleString("en-US")} added ({s.unmatched.toLocaleString("en-US")} of recordings not in your library) ·{" "}
            {s.already_known.toLocaleString("en-US")} already in Sonara
          </p>
          {s.error && <p className="text-destructive">{s.error}</p>}
        </div>
      )}
    </SettingsSection>
  );
}
