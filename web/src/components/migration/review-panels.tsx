"use client";

/**
 * Sonara Migration (Phase 38): the per-kind choices of the Review queue. Each panel sends what the server's resolution
 * for that kind takes (`services/migrate/reviews.py`): a recording, album or artist among the candidates (a search
 * first for recordings), a value per field for a metadata conflict, replacement rules for a smart playlist (the smart
 * playlist rule editor, starting from the rules that translate), one of the person's own playlists to bring a source
 * playlist into, or the play an imported one duplicates.
 */
import { useMutation, useQuery } from "@tanstack/react-query";
import { Search } from "lucide-react";
import { useMemo, useReducer, useState } from "react";
import { toast } from "sonner";
import { RuleBuilder } from "@/components/smart/rule-builder";
import { useSmartCatalog } from "@/components/smart/smart-playlist-editor";
import { useRuleLookup } from "@/components/smart/use-rule-lookup";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { playlistsApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { RuleGroup, SmartFieldCatalog, UUID } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { candidateData, candidates, centerApi, describeReview, listenPlays, metadataFields } from "@/lib/migration/center";
import type { ReviewItemView } from "@/lib/migration/types";
import { fromApi, mapRuleErrors, newCondition, newGroup, rulesReducer, toApi, type EditorGroup } from "@/lib/smart/rules";
import { formatDateTime, formatDuration } from "@/lib/utils/format";

interface PanelProps {
  item: ReviewItemView;
  onDone: () => void;
}

const DECIDED = "Decided. Later runs keep this choice.";

function useDecide(item: ReviewItemView, onDone: () => void, message = DECIDED) {
  return useMutation({
    mutationFn: ({ action, data }: { action: "choose" | "correct_mapping"; data: Record<string, unknown> }) => centerApi.resolve(item.id, action, data),
    onSuccess: () => {
      toast.success(message);
      onDone();
    },
    onError: (error) => toast.error(errorMessage(error)),
  });
}

const CANDIDATE_WORDS = {
  recording: { label: "Recordings", button: "Use this recording" },
  album: { label: "Albums", button: "Use this album" },
  artist: { label: "Artists", button: "Use this artist" },
} as const;

/** Recordings, albums or artists to choose from (a search of the library first, for recordings). */
export function ChooseCandidate({ item, onDone, what }: PanelProps & { what: keyof typeof CANDIDATE_WORDS }) {
  const described = describeReview(item);
  const [query, setQuery] = useState(String(item.payload?.searched_for ?? described.title));
  const [chosen, setChosen] = useState<string>("");
  const options = candidates(item);
  const search = useMutation({
    mutationFn: () => centerApi.resolve(item.id, "search", { query }),
    onSuccess: (next) => {
      onDone();
      if (candidates(next).length === 0) toast.message("Nothing in your library matches. Try other words, or add it to your wishlist.");
    },
    onError: (error) => toast.error(errorMessage(error)),
  });
  const decide = useDecide(item, onDone);
  const action = item.actions.includes("choose") ? "choose" : "correct_mapping";
  const words = CANDIDATE_WORDS[what];
  return (
    <div className="grid gap-3 rounded-xl bg-muted/40 p-3" data-testid="review-panel" data-panel={what}>
      {what === "recording" && item.actions.includes("search") && (
        <form
          className="flex flex-wrap items-end gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            if (query.trim()) search.mutate();
          }}
        >
          <FormField label="Search your library" className="min-w-0 flex-1">
            {(control) => <Input {...control} type="search" value={query} onChange={(e) => setQuery(e.target.value)} />}
          </FormField>
          <Button type="submit" variant="outline" disabled={search.isPending || !query.trim()}>
            <Search aria-hidden /> Search
          </Button>
        </form>
      )}
      {options.length > 0 && (
        <div className="grid gap-2">
          <RadioGroup value={chosen} onValueChange={setChosen} aria-label={`${words.label} for ${described.title}`}>
            {options.map((c) => (
              <label key={c.dest_id} className="flex min-w-0 items-start gap-2 text-sm">
                <RadioGroupItem value={c.dest_id} className="mt-0.5" />
                <span className="min-w-0">
                  <span className="font-medium">{c.title ?? "Untitled"}</span>
                  <span className="block text-muted-foreground">
                    {[c.artists.join(", ") || null, c.album, c.duration_ms ? formatDuration(c.duration_ms / 1000) : null, c.detail].filter(Boolean).join(" · ")}
                  </span>
                </span>
              </label>
            ))}
          </RadioGroup>
          <div>
            <Button
              size="sm"
              onClick={() => {
                const picked = options.find((c) => c.dest_id === chosen);
                if (picked) decide.mutate({ action, data: candidateData(picked) });
              }}
              disabled={!chosen || decide.isPending}
            >
              {words.button}
            </Button>
          </div>
        </div>
      )}
      {options.length === 0 && what !== "recording" && <p className="text-sm text-muted-foreground">There’s nothing left to choose from: keep it separate or skip it.</p>}
    </div>
  );
}

/** A metadata conflict: Sonara's value or the source's, per field. Every choice becomes a locked edit. */
export function MetadataPanel({ item, onDone }: PanelProps) {
  const fields = metadataFields(item);
  const [choices, setChoices] = useState<Record<string, "source" | "current">>({});
  const decide = useDecide(item, onDone, "Saved. Each field keeps the value you chose, and later runs leave it alone.");
  const complete = fields.every((f) => choices[f.field]);
  return (
    <form
      className="grid gap-3 rounded-xl bg-muted/40 p-3"
      data-testid="review-panel"
      data-panel="metadata"
      onSubmit={(e) => {
        e.preventDefault();
        if (complete) decide.mutate({ action: "choose", data: { fields: choices } });
      }}
    >
      {fields.map((f) => (
        <fieldset key={f.field} className="grid gap-1.5">
          <legend className="text-sm font-medium">{f.label}</legend>
          <RadioGroup value={choices[f.field] ?? ""} onValueChange={(v) => setChoices((c) => ({ ...c, [f.field]: v as "source" | "current" }))} aria-label={f.label} className="grid gap-1.5 sm:grid-cols-2">
            <label className="flex min-w-0 items-start gap-2 text-sm">
              <RadioGroupItem value="current" className="mt-0.5" />
              <span className="min-w-0 break-words">
                <span className="text-muted-foreground">In Sonara: </span>
                {f.current}
              </span>
            </label>
            <label className="flex min-w-0 items-start gap-2 text-sm">
              <RadioGroupItem value="source" className="mt-0.5" />
              <span className="min-w-0 break-words">
                <span className="text-muted-foreground">From the source: </span>
                {f.source}
              </span>
            </label>
          </RadioGroup>
        </fieldset>
      ))}
      <div>
        <Button type="submit" size="sm" disabled={!complete || decide.isPending}>
          Save these values
        </Button>
        {!complete && <span className="ml-2 text-xs text-muted-foreground">Choose a value for every field.</span>}
      </div>
    </form>
  );
}

function RulesForm({ item, onDone, catalog }: PanelProps & { catalog: SmartFieldCatalog }) {
  const start = item.payload?.translated_rules as { rules?: RuleGroup; sort?: string; sort_direction?: string; limit_tracks?: number | null } | undefined;
  const limits = useMemo(() => ({ maxDepth: catalog.max_depth, maxConditions: catalog.max_conditions }), [catalog]);
  const reducer = useMemo(() => rulesReducer(limits), [limits]);
  const [root, dispatch] = useReducer(reducer, null, (): EditorGroup => (start?.rules ? fromApi(start.rules) : newGroup("all", [newCondition(catalog.fields[0])])));
  const [extraLabels, setExtraLabels] = useState<Record<string, string>>({});
  const [errors, setErrors] = useState<Record<string, string>>({});
  const { labels } = useRuleLookup(start?.rules, extraLabels);
  const ruleErrors = mapRuleErrors(root, errors);
  const save = useMutation({
    mutationFn: () =>
      centerApi.resolve(item.id, "choose", {
        rules: toApi(root),
        sort: start?.sort ?? "added",
        sort_direction: start?.sort_direction ?? "desc",
        ...(typeof start?.limit_tracks === "number" ? { limit_tracks: start.limit_tracks } : {}),
      }),
    onSuccess: () => {
      toast.success("Saved. The next run creates the smart playlist with these rules.");
      onDone();
    },
    onError: (error) => {
      if (isApiError(error) && Object.keys(error.fields).length) {
        const fields: Record<string, string> = {};
        for (const [path, message] of Object.entries(error.fieldErrors)) fields[path.replace(/^data\./, "")] = message;
        setErrors(fields);
      }
      toast.error(errorMessage(error));
    },
  });
  const other = Object.values(ruleErrors.other);
  return (
    <form
      className="grid gap-3"
      onSubmit={(e) => {
        e.preventDefault();
        setErrors({});
        save.mutate();
      }}
    >
      <RuleBuilder root={root} dispatch={dispatch} catalog={catalog} errors={ruleErrors.byNode} labels={labels} onLabel={(id, label) => setExtraLabels((l) => ({ ...l, [id]: label }))} />
      {other.length > 0 && (
        <p role="alert" className="text-sm text-destructive">
          {other.join(" ")}
        </p>
      )}
      <div>
        <Button type="submit" size="sm" disabled={save.isPending}>
          Use these rules
        </Button>
      </div>
    </form>
  );
}

/** A smart playlist with rules Sonara can't express: replacement rules in the smart playlist rule editor. */
export function SmartPanel({ item, onDone }: PanelProps) {
  const catalog = useSmartCatalog();
  const untranslated = Array.isArray(item.payload?.untranslated) ? (item.payload.untranslated as unknown[]).filter((u): u is string => typeof u === "string") : [];
  return (
    <div className="grid gap-3 rounded-xl bg-muted/40 p-3" data-testid="review-panel" data-panel="smart">
      {untranslated.length > 0 && (
        <div className="grid gap-1 text-sm">
          <p className="font-medium">Rules Sonara can’t express</p>
          <ul className="list-disc pl-5 text-muted-foreground">
            {untranslated.map((rule) => (
              <li key={rule}>{rule}</li>
            ))}
          </ul>
        </div>
      )}
      <p className="text-sm text-muted-foreground">Write the rules it should have in Sonara. They start from the ones that translate.</p>
      {catalog.isPending ? (
        <LoadingRegion label="Loading the rule fields">
          <ListSkeleton rows={2} />
        </LoadingRegion>
      ) : catalog.isError ? (
        <ErrorState error={catalog.error} title="Couldn’t load the rule fields" onRetry={() => void catalog.refetch()} />
      ) : (
        <RulesForm item={item} onDone={onDone} catalog={catalog.data} />
      )}
    </div>
  );
}

/** A playlist that already exists: bring the source's entries into one of the person's own playlists. */
export function PlaylistPanel({ item, onDone, canManage }: PanelProps & { canManage: boolean }) {
  const me = useCurrentUser();
  const mine = item.owner_id === me.id;
  const playlists = useQuery({ queryKey: queryKeys.playlists, queryFn: playlistsApi.list, enabled: mine });
  const existingId = typeof item.payload?.existing_playlist_id === "string" ? item.payload.existing_playlist_id : null;
  const existingName = typeof item.payload?.existing_name === "string" ? item.payload.existing_name : "The playlist with this name";
  const options = mine
    ? (playlists.data?.playlists ?? []).filter((p) => p.is_owner && (p.kind === "custom" || p.kind === "imported")).map((p) => ({ value: p.id, label: p.name }))
    : existingId
      ? [{ value: existingId, label: existingName }]
      : [];
  const [playlistId, setPlaylistId] = useState<UUID | "">(existingId ?? "");
  const [mode, setMode] = useState<"merge" | "append" | "replace">("merge");
  const [confirmed, setConfirmed] = useState(false);
  const decide = useDecide(item, onDone, "Saved. The next run brings its entries into that playlist and keeps it up to date.");
  const modes = [
    { value: "merge" as const, label: "Add what it lacks" },
    { value: "append" as const, label: "Add every entry after its own" },
    ...(canManage ? [{ value: "replace" as const, label: "Replace its entries" }] : []),
  ];
  const ready = playlistId !== "" && (mode !== "replace" || confirmed);
  return (
    <form
      className="grid gap-3 rounded-xl bg-muted/40 p-3"
      data-testid="review-panel"
      data-panel="playlist"
      onSubmit={(e) => {
        e.preventDefault();
        if (ready) decide.mutate({ action: "choose", data: { playlist_id: playlistId, mode, ...(mode === "replace" ? { confirm_destructive: true } : {}) } });
      }}
    >
      {mine && playlists.isPending ? (
        <LoadingRegion label="Loading your playlists">
          <ListSkeleton rows={1} />
        </LoadingRegion>
      ) : mine && playlists.isError ? (
        <ErrorState error={playlists.error} title="Couldn’t load your playlists" onRetry={() => void playlists.refetch()} />
      ) : options.length === 0 ? (
        <p className="text-sm text-muted-foreground">There’s no playlist to add it to: create it beside yours or leave it out.</p>
      ) : (
        <div className="grid gap-3 sm:grid-cols-2">
          <FormField label="Playlist">{(control) => <SelectField {...control} value={playlistId} onValueChange={(v) => setPlaylistId(v)} options={options} placeholder="Choose a playlist" />}</FormField>
          <FormField label="How">{(control) => <SelectField {...control} value={mode} onValueChange={(v) => { setMode(v); setConfirmed(false); }} options={modes} />}</FormField>
        </div>
      )}
      {mode === "replace" && (
        <label className="flex items-start gap-2 text-sm">
          <Checkbox checked={confirmed} onCheckedChange={(v) => setConfirmed(v === true)} className="mt-0.5" aria-label="Replace its entries with the source’s" />
          <span>Replace its entries with the source’s once, on the next run. Its current entries are kept for rollback.</span>
        </label>
      )}
      {options.length > 0 && (
        <div>
          <Button type="submit" size="sm" disabled={!ready || decide.isPending}>
            Save
          </Button>
        </div>
      )}
    </form>
  );
}

function playLine(play: { started_at: string | null; played_ms: number | null; duration_ms: number | null; source: string | null; native: boolean }): string {
  const length = play.played_ms !== null ? `played ${formatDuration(play.played_ms / 1000)}` : play.duration_ms !== null ? `${formatDuration(play.duration_ms / 1000)} long, how much played unknown` : "how long unknown";
  const where = play.native ? "Played in Sonara" : play.source ? `Imported from ${play.source}` : "Imported";
  return [play.started_at ? formatDateTime(play.started_at) : "Time unknown", length, where].join(" · ");
}

/** An imported play that could be one already in the history: merge it into that one, or keep both. */
export function ListenPanel({ item, onDone }: PanelProps) {
  const plays = listenPlays(item);
  const [chosen, setChosen] = useState<string>("");
  const decide = useDecide(item, onDone, "Merged: they count as one play.");
  const p = item.payload ?? {};
  const imported = {
    started_at: typeof p.started_at === "string" ? p.started_at : null,
    played_ms: typeof p.played_ms === "number" ? p.played_ms : null,
    duration_ms: typeof p.duration_ms === "number" ? p.duration_ms : null,
    source: typeof p.source === "string" ? p.source : null,
    native: false,
  };
  return (
    <div className="grid gap-3 rounded-xl bg-muted/40 p-3" data-testid="review-panel" data-panel="listen">
      <p className="text-sm">
        <span className="font-medium">The imported play: </span>
        {playLine(imported)}
      </p>
      <RadioGroup value={chosen} onValueChange={setChosen} aria-label="The play it duplicates">
        {plays.map((play) => (
          <label key={play.event_id} className="flex min-w-0 items-start gap-2 text-sm">
            <RadioGroupItem value={play.event_id} className="mt-0.5" />
            <span className="min-w-0">{playLine(play)}</span>
          </label>
        ))}
      </RadioGroup>
      <div>
        <Button size="sm" onClick={() => decide.mutate({ action: "choose", data: { event_id: chosen } })} disabled={!chosen || decide.isPending}>
          Same play: merge them
        </Button>
      </div>
    </div>
  );
}
