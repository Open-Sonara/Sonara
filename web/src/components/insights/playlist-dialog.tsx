"use client";

/**
 * Sonara Insights (Phase 43, 58.39): "Make a playlist" from any answer with recordings behind it: one dialog for every
 * page. `source` says what it is made of:
 *
 *     <PlaylistButton source={{ items: { dataset: "listening", filters, period } }} name="Most played in March" count={212} />
 *     <PlaylistDialog source={{ query }} name="Top tracks" onClose={close} />   // a question by track alone
 *     <PlaylistDialog source={{ run_id: run.id, widget: "w3" }} onClose={close} />
 */
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Check, ListPlus, Loader2 } from "lucide-react";
import Link from "next/link";
import { type ComponentProps, useEffect, useId, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { SelectField } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { Switch } from "@/components/ui/switch";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { useInsightsStatus } from "@/lib/insights/use-insights";
import { followJob, insightsPlaylistsApi } from "@/lib/insights/w4/api";
import { moving } from "@/lib/insights/w4/periods";
import type { PlaylistKind, PlaylistMade, PlaylistSource } from "@/lib/insights/w4/types";
import { useOpener } from "@/components/ui/use-focus-return";
import { invalidatePlaylist, usePlaylistsIndex } from "@/lib/library/use-playlists";
import { formatCount } from "@/lib/stats/stats";

const NAME_MAX = 120;
const MOST = 5000;
const NEW = "new";

/** What somebody may make of recordings, and whether anything at all. */
export function useCanMakePlaylists(): { playlists: boolean; collections: boolean; any: boolean } {
  const user = useCurrentUser();
  const create = useInsightsStatus().data?.can_create ?? false;
  const playlists = create && hasPermission(user, "playlists.create");
  const collections = create && hasPermission(user, "collections.use");
  return { playlists, collections, any: playlists || collections };
}

/** The button that opens the dialog; nothing for people who may make neither playlists nor collections. */
export function PlaylistButton({
  source,
  name,
  count,
  label = "Make a playlist",
  ...button
}: { source: PlaylistSource; name?: string; count?: number | null; label?: string } & Omit<ComponentProps<typeof Button>, "name" | "onClick" | "children">) {
  const [open, setOpen] = useState(false);
  if (!useCanMakePlaylists().any) return null;
  return (
    <>
      <Button variant="outline" {...button} onClick={() => setOpen(true)} data-testid="insights-make-playlist">
        <ListPlus aria-hidden /> {label}
      </Button>
      {open && <PlaylistDialog source={source} name={name} count={count} onClose={() => setOpen(false)} />}
    </>
  );
}

const ADJUSTED = /^(?:limit|into|playable|description)$/;

export function PlaylistDialog({
  source,
  name: suggested = "",
  count,
  onClose,
  onMade,
}: {
  source: PlaylistSource;
  /** What it is called unless somebody writes something else. */
  name?: string;
  /** How many recordings there are, when the page knows. */
  count?: number | null;
  onClose: () => void;
  onMade?: (made: PlaylistMade) => void;
}) {
  const queryClient = useQueryClient();
  const can = useCanMakePlaylists();
  const id = useId();
  const back = useOpener();
  const [chosen, setKind] = useState<PlaylistKind>("static");
  const kind: PlaylistKind = chosen === "collection" ? (can.collections ? chosen : "static") : can.playlists ? chosen : "collection";
  const [name, setName] = useState(suggested.slice(0, NAME_MAX));
  const [limit, setLimit] = useState("100");
  const [playable, setPlayable] = useState(false);
  const [into, setInto] = useState(NEW);
  const [problems, setProblems] = useState<Record<string, string>>({});
  const index = usePlaylistsIndex();
  const own = (index.data?.playlists ?? []).filter((p) => p.is_owner && (p.kind === "custom" || p.kind === "imported"));
  const done = useRef<HTMLHeadingElement>(null);
  const gone = useRef(false);
  const ready = useRef(false); // the next dialog takes the focus, not the button
  useEffect(() => {
    gone.current = false;
    return () => {
      gone.current = true;
    };
  }, []);

  const make = useMutation({
    mutationFn: async (): Promise<PlaylistMade> => {
      const made = await insightsPlaylistsApi.make({
        ...source,
        kind,
        limit: Number(limit),
        ...(name.trim() && !(kind === "static" && into !== NEW) ? { name: name.trim() } : {}),
        ...(kind === "static" ? { playable, ...(into !== NEW ? { into } : {}) } : {}),
      });
      if (made.status !== "queued" || !made.job_id) return made;
      const job = await followJob(made.job_id);
      if (job.status === "completed") return { ...made, ...(job.result as Partial<PlaylistMade>), status: "ready" };
      throw new Error(job.status === "failed" ? (job.error ?? "The playlist couldn’t be made.") : job.status === "cancelled" ? "Making it was stopped." : "This is taking long. It goes on without this page, and you find it in your library when it’s done.");
    },
    onSuccess: (made) => {
      ready.current = true;
      if (made.kind === "collection") void queryClient.invalidateQueries({ queryKey: ["collections"] });
      else invalidatePlaylist(queryClient, made.playlist_id ?? undefined);
      onMade?.(made);
      if (!gone.current) requestAnimationFrame(() => done.current?.focus());
    },
    onError: (error) => {
      const found: Record<string, string> = {};
      for (const [field, messages] of Object.entries(isApiError(error) ? error.fields : {})) found[field === "name" || ADJUSTED.test(field) ? field : "all"] = messages.join(" ");
      setProblems(Object.keys(found).length ? found : { all: errorMessage(error, "The playlist couldn’t be made.") });
    },
  });

  const submit = () => {
    const n = Number(limit);
    const found: Record<string, string> = {};
    if (!Number.isInteger(n) || n < 1 || n > MOST) found.limit = `Enter a number from 1 to ${formatCount(MOST)}.`;
    if (!name.trim() && suggested === "" && !(kind === "static" && into !== NEW)) found.name = "Give it a name.";
    setProblems(found);
    if (Object.keys(found).length === 0) make.mutate();
  };

  if (make.isSuccess) return <MadeDialog made={make.data} heading={done} back={back} onClose={onClose} />;
  const period = "items" in source ? source.items.period : "query" in source ? source.query.period : undefined;
  const fixed = period !== undefined && !moving(period);
  const kinds: { kind: PlaylistKind; label: string; description: string; shown: boolean }[] = [
    { kind: "static", label: "A playlist", description: "These recordings as they are now. You can change it like any playlist.", shown: can.playlists },
    {
      kind: "smart",
      label: "A playlist that keeps itself up to date",
      description: fixed ? "It is filled again when your library or your history changes. The days it’s about stay the same." : "It is filled again every day, so it’s always about the latest days.",
      shown: can.playlists,
    },
    { kind: "collection", label: "A collection", description: "It keeps what should be in it, also recordings this server has no file of, so they can be looked for.", shown: can.collections },
  ];
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="max-h-[calc(100dvh-2rem)] overflow-y-auto sm:max-w-lg" onCloseAutoFocus={(event) => (ready.current ? event.preventDefault() : back(event))} data-testid="playlist-dialog">
        <form
          noValidate
          className="grid min-w-0 gap-5"
          onSubmit={(e) => {
            e.preventDefault();
            e.stopPropagation();
            if (!make.isPending) submit();
          }}
        >
          <DialogHeader>
            <DialogTitle>Make a playlist</DialogTitle>
            <DialogDescription>{typeof count === "number" ? `There ${count === 1 ? "is one recording" : `are ${formatCount(count)} recordings`} behind this.` : "From the recordings behind this, in their order."}</DialogDescription>
          </DialogHeader>
          <RadioGroup value={kind} onValueChange={(next) => setKind(next as PlaylistKind)} aria-label="What to make" className="gap-3">
            {kinds
              .filter((k) => k.shown)
              .map((k) => (
                <div key={k.kind} className="flex items-start gap-3">
                  <RadioGroupItem id={`${id}-${k.kind}`} value={k.kind} className="mt-0.5" aria-describedby={`${id}-${k.kind}-text`} />
                  <div className="grid min-w-0 gap-0.5">
                    <Label htmlFor={`${id}-${k.kind}`}>{k.label}</Label>
                    <p id={`${id}-${k.kind}-text`} className="text-[0.8rem] text-pretty text-muted-foreground">
                      {k.description}
                    </p>
                  </div>
                </div>
              ))}
          </RadioGroup>
          {kind === "static" && own.length > 0 && (
            <FormField label="Where to" error={problems.into} hint={into === NEW ? undefined : "What is in it now is replaced."}>
              {(c) => <SelectField {...c} value={into} onValueChange={setInto} options={[{ value: NEW, label: "A new playlist" }, ...own.map((p) => ({ value: p.id, label: p.name }))]} />}
            </FormField>
          )}
          {!(kind === "static" && into !== NEW) && (
            <FormField label="Name" error={problems.name}>
              {(c) => <Input {...c} value={name} maxLength={NAME_MAX} placeholder={suggested || undefined} onChange={(e) => setName(e.target.value)} dir="auto" />}
            </FormField>
          )}
          <FormField label="How many at most" error={problems.limit} hint="The first ones in the order shown.">
            {(c) => <Input {...c} inputMode="numeric" className="w-28 tabular-nums" value={limit} onChange={(e) => setLimit(e.target.value.replace(/\D/g, ""))} />}
          </FormField>
          {kind === "static" && (
            <SwitchRow
              className="py-0"
              title="Leave out what can’t be played"
              description="Recordings this server has no file of. Otherwise they keep their place, without playing."
              control={(p) => <Switch {...p} checked={playable} onCheckedChange={setPlayable} />}
            />
          )}
          {problems.all && (
            <p role="alert" className="text-sm text-destructive">
              {problems.all}
            </p>
          )}
          {make.isPending && (
            <p role="status" className="flex items-center gap-2 text-sm text-muted-foreground">
              <Loader2 className="size-4 animate-spin motion-reduce:animate-none" aria-hidden /> Making it. You can close this: it goes on without you.
            </p>
          )}
          <DialogFooter>
            <Button type="button" variant="outline" onClick={onClose}>
              {make.isPending ? "Close" : "Cancel"}
            </Button>
            <Button type="submit" disabled={make.isPending} data-testid="playlist-make">
              {kind === "collection" ? "Make the collection" : kind === "static" && into !== NEW ? "Fill the playlist" : "Make the playlist"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

const recordings = (n: number) => (n === 1 ? "one recording" : `${formatCount(n)} recordings`);

/** What was made, and what isn't in it and why. */
function MadeDialog({ made, heading, back, onClose }: { made: PlaylistMade; heading: React.Ref<HTMLHeadingElement>; back: (event: Event) => void; onClose: () => void }) {
  const what = made.kind === "collection" ? "collection" : "playlist";
  const href = made.collection_id ? `/collections/${made.collection_id}` : made.playlist_id ? `/playlists/${made.playlist_id}` : null;
  const notes = [
    made.created === false && made.changed === false ? "It held the same already." : null,
    made.without_file ? `This server has no file of ${recordings(made.without_file)} in it.` : null,
    made.hidden ? `${recordings(made.hidden)[0].toUpperCase()}${recordings(made.hidden).slice(1)} your account can’t see ${made.hidden === 1 ? "was" : "were"} left out.` : null,
    made.skipped ? `${recordings(made.skipped)[0].toUpperCase()}${recordings(made.skipped).slice(1)} ${made.skipped === 1 ? "was" : "were"} left out: ${made.kind === "collection" ? "only a name is known." : "there is no file."}` : null,
    made.kind === "smart" ? (made.rules ? "It has rules you can change, like any smart playlist." : "Insights fills it once a day.") : null,
  ].filter((n) => n !== null);
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="sm:max-w-md" onCloseAutoFocus={back} data-testid="playlist-made">
        <DialogHeader>
          <DialogTitle ref={heading} tabIndex={-1} className="flex items-center gap-2 pr-6 outline-none">
            <Check className="size-4 shrink-0" aria-hidden />
            {made.created === false ? `The ${what} is filled` : `The ${what} is made`}
          </DialogTitle>
          <DialogDescription>
            <span dir="auto" className="font-medium break-words text-foreground">
              {made.name}
            </span>
            {typeof made.added === "number" && ` has ${recordings(made.added)}.`}
          </DialogDescription>
        </DialogHeader>
        {notes.length > 0 && (
          <ul className="grid gap-1 text-sm text-muted-foreground">
            {notes.map((n) => (
              <li key={n}>{n}</li>
            ))}
          </ul>
        )}
        <DialogFooter>
          <Button type="button" variant="outline" onClick={onClose}>
            Close
          </Button>
          {href && (
            <Button asChild>
              <Link href={href}>Open the {what}</Link>
            </Button>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
