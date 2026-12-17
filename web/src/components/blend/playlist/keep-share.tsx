"use client";

/**
 * Sonara Blend (Phase 42), W2: the Blend's playlist in your own playlists. "Keep it in my playlists" is a private
 * playlist that follows every new playlist (`PUT /blends/{id}/keep`); turning it off leaves an ordinary playlist behind
 * or deletes it (into the recycle bin). "Share as a playlist" makes an ordinary playlist of yours from the tracks you can
 * play, shared with people you choose (`POST /blends/{id}/playlists`). Members' ids stay in memory, never in the page.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useId, useState } from "react";
import { toast } from "sonner";
import { RecycleBinNote } from "@/components/vault/recovery/bin-note";
import { PLAYLIST_NAME_MAX } from "@/components/timemachine/shared/item-actions";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import { blendKeys } from "@/lib/blend/keys";
import { playlistApi, playlistKeys, shareCandidates } from "@/lib/blend/playlist";
import type { BlendDetail } from "@/lib/blend/types";
import { invalidatePlaylist } from "@/lib/library/use-playlists";
import { LIBRARY_KEY } from "@/lib/workspace/use-workspace";
import { problemText } from "./track-dialogs";

const tracks = (n: number) => (n === 1 ? "1 track" : `${n.toLocaleString("en-US")} tracks`);

export function KeepSwitch({ blend }: { blend: BlendDetail }) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const [asking, setAsking] = useState(false);
  const me = blend.me;
  const change = useMutation({
    mutationFn: ({ keep, remove }: { keep: boolean; remove: boolean }) => playlistApi.keep(blend.id, keep, remove),
    onSuccess: (answer, { keep, remove }) => {
      void queryClient.invalidateQueries({ queryKey: blendKeys.detail(blend.id) });
      void queryClient.invalidateQueries({ queryKey: LIBRARY_KEY });
      invalidatePlaylist(queryClient, answer.playlist_id ?? undefined);
      if (keep) {
        toast.success(answer.playlist_id ? `It’s in your playlists with ${tracks(answer.tracks)}.` : "It comes into your playlists with the first playlist.", {
          action: answer.playlist_id ? { label: "Open", onClick: () => router.push(`/playlists/${answer.playlist_id}`) } : undefined,
        });
      } else {
        toast.success(remove ? "The playlist is deleted. It’s in the recycle bin for a while." : "It stays in your playlists and no longer changes.");
      }
      setAsking(false);
    },
    onError: (error) => toast.error(problemText(error, "Couldn’t change it.")),
  });
  if (!me) return null;
  return (
    <>
      <SwitchRow
        className="max-w-2xl py-0"
        title="Keep it in my playlists"
        description={
          <>
            A private playlist in Your Library that follows every new playlist, with the tracks you can play.
            {me.keep_playlist && me.playlist_id && (
              <>
                {" "}
                <Link href={`/playlists/${me.playlist_id}`} className="font-medium text-foreground underline underline-offset-4">
                  Open it
                </Link>
              </>
            )}
          </>
        }
        control={(props) => (
          <Switch
            {...props}
            checked={me.keep_playlist}
            disabled={change.isPending}
            onCheckedChange={(on) => (on ? change.mutate({ keep: true, remove: false }) : me.playlist_id ? setAsking(true) : change.mutate({ keep: false, remove: false }))}
            data-testid="blend-keep-switch"
          />
        )}
      />
      <Dialog open={asking} onOpenChange={setAsking}>
        <DialogContent className="sm:max-w-md">{asking && <StopKeeping busy={change.isPending} onCancel={() => setAsking(false)} onChoose={(remove) => change.mutate({ keep: false, remove })} />}</DialogContent>
      </Dialog>
    </>
  );
}

function StopKeeping({ busy, onCancel, onChoose }: { busy: boolean; onCancel: () => void; onChoose: (remove: boolean) => void }) {
  const ids = useId();
  const [remove, setRemove] = useState(false);
  return (
    <form
      className="grid gap-4"
      onSubmit={(event) => {
        event.preventDefault();
        onChoose(remove);
      }}
    >
      <DialogHeader>
        <DialogTitle>Stop keeping it in your playlists?</DialogTitle>
        <DialogDescription>Your copy stops following the Blend. Choose what becomes of it.</DialogDescription>
      </DialogHeader>
      <RadioGroup value={remove ? "remove" : "keep"} onValueChange={(v) => setRemove(v === "remove")}>
        <div className="flex items-start gap-2">
          <RadioGroupItem value="keep" id={`${ids}-keep`} className="mt-0.5" />
          <Label htmlFor={`${ids}-keep`} className="font-normal">
            Keep it as an ordinary playlist with the tracks it has now
          </Label>
        </div>
        <div className="flex items-start gap-2">
          <RadioGroupItem value="remove" id={`${ids}-remove`} className="mt-0.5" />
          <div className="grid gap-0.5">
            <Label htmlFor={`${ids}-remove`} className="font-normal">
              Delete it
            </Label>
            <p className="text-xs text-muted-foreground">
              <RecycleBinNote className="mt-0" />
            </p>
          </div>
        </div>
      </RadioGroup>
      <DialogFooter>
        <Button type="button" variant="outline" onClick={onCancel}>
          Cancel
        </Button>
        <Button type="submit" variant={remove ? "destructive" : "default"} disabled={busy}>
          {busy ? "Working…" : remove ? "Delete it" : "Stop keeping it"}
        </Button>
      </DialogFooter>
    </form>
  );
}

export function SharePlaylistDialog({ open, onOpenChange, blend }: { open: boolean; onOpenChange: (open: boolean) => void; blend: BlendDetail }) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-lg">{open && <ShareForm blend={blend} onDone={() => onOpenChange(false)} />}</DialogContent>
    </Dialog>
  );
}

function ShareForm({ blend, onDone }: { blend: BlendDetail; onDone: () => void }) {
  const ids = useId();
  const router = useRouter();
  const queryClient = useQueryClient();
  const members = useQuery({ queryKey: playlistKeys.members(blend.id), queryFn: () => playlistApi.members(blend.id), retry: false });
  const people = shareCandidates(members.data?.items ?? []);
  const [name, setName] = useState(blend.name.slice(0, PLAYLIST_NAME_MAX));
  const [description, setDescription] = useState("");
  // positions in `people`, so no member id reaches the page
  const [chosen, setChosen] = useState<Set<number>>(new Set());
  const [role, setRole] = useState<"viewer" | "collaborator">("viewer");
  const [error, setError] = useState<string | null>(null);
  const make = useMutation({
    mutationFn: () =>
      playlistApi.sharedPlaylist(blend.id, {
        name: name.trim(),
        description: description.trim() || undefined,
        share_with: people.filter((_, i) => chosen.has(i)).map((p) => p.member_id),
        role,
      }),
    onSuccess: (made) => {
      invalidatePlaylist(queryClient, made.playlist_id);
      void queryClient.invalidateQueries({ queryKey: LIBRARY_KEY });
      toast.success(`Made “${made.name}” with ${tracks(made.tracks)}${made.shared_with > 0 ? `, shared with ${made.shared_with === 1 ? "1 person" : `${made.shared_with} people`}` : ""}.`, {
        description: made.left_out > 0 ? `${tracks(made.left_out)} you can’t play ${made.left_out === 1 ? "is" : "are"} left out.` : undefined,
        action: { label: "Open", onClick: () => router.push(`/playlists/${made.playlist_id}`) },
      });
      onDone();
    },
    onError: (err) => setError(problemText(err, "Couldn’t make the playlist.")),
  });
  return (
    <form
      noValidate
      className="grid gap-4"
      onSubmit={(event) => {
        event.preventDefault();
        setError(null);
        if (!name.trim()) {
          setError("Give the playlist a name.");
          return;
        }
        make.mutate();
      }}
    >
      <DialogHeader>
        <DialogTitle>Share as a playlist</DialogTitle>
        <DialogDescription>An ordinary playlist of yours with the tracks of this playlist you can play, in this order. It doesn’t change with the Blend.</DialogDescription>
      </DialogHeader>
      <FormField label="Name">{(control) => <Input {...control} value={name} maxLength={PLAYLIST_NAME_MAX} onChange={(e) => setName(e.target.value)} />}</FormField>
      <FormField label="Description" optional>
        {(control) => <Textarea {...control} value={description} maxLength={2000} rows={2} onChange={(e) => setDescription(e.target.value)} />}
      </FormField>
      <fieldset className="grid gap-2">
        <legend className="mb-1 text-sm font-medium">Share with</legend>
        {members.isPending ? (
          <Skeleton className="h-16" />
        ) : members.isError ? (
          <ErrorState error={members.error} title="Couldn’t load who is in this Blend" onRetry={() => void members.refetch()} />
        ) : people.length === 0 ? (
          <p className="text-sm text-muted-foreground">Nobody here to share it with: only people with an account whose name you see can be chosen. It’s yours alone.</p>
        ) : (
          <div className="grid gap-2">
            {people.map((p, i) => (
              <div key={i} className="flex items-center gap-2">
                <Checkbox
                  id={`${ids}-p${i}`}
                  checked={chosen.has(i)}
                  onCheckedChange={(v) =>
                    setChosen((s) => {
                      const next = new Set(s);
                      if (v === true) next.add(i);
                      else next.delete(i);
                      return next;
                    })
                  }
                />
                <Label htmlFor={`${ids}-p${i}`} className="min-w-0 font-normal break-words">
                  {p.name}
                </Label>
              </div>
            ))}
            <p className="text-xs text-muted-foreground">People who take part without their name, and guests, can’t be chosen.</p>
          </div>
        )}
      </fieldset>
      {chosen.size > 0 && (
        <fieldset className="grid gap-2">
          <legend className="mb-1 text-sm font-medium">They can</legend>
          <RadioGroup value={role} onValueChange={(v) => setRole(v as "viewer" | "collaborator")}>
            <div className="flex items-center gap-2">
              <RadioGroupItem value="viewer" id={`${ids}-viewer`} />
              <Label htmlFor={`${ids}-viewer`} className="font-normal">
                Listen
              </Label>
            </div>
            <div className="flex items-center gap-2">
              <RadioGroupItem value="collaborator" id={`${ids}-collab`} />
              <Label htmlFor={`${ids}-collab`} className="font-normal">
                Listen and change it
              </Label>
            </div>
          </RadioGroup>
        </fieldset>
      )}
      {error && (
        <p className="text-sm text-destructive" role="alert">
          {error}
        </p>
      )}
      <DialogFooter>
        <Button type="button" variant="outline" onClick={onDone}>
          Cancel
        </Button>
        <Button type="submit" disabled={make.isPending}>
          {make.isPending ? "Making it…" : "Make the playlist"}
        </Button>
      </DialogFooter>
    </form>
  );
}
