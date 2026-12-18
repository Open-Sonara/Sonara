"use client";

/**
 * Sonara Blend (Phase 42), W1: leaving a Blend, from its Participants page and its Overview. What happens to your data is
 * said in plain words before anything happens; you choose whether your kept copy of the playlist stays and whether the
 * tracks you added stay (without your name). The owner can't leave: the dialog says how to hand the Blend over instead.
 */
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import { useId, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { errorMessage } from "@/lib/api/errors";
import { blendKeys } from "@/lib/blend/keys";
import { BLENDS_HOME } from "@/lib/blend/nav";
import { peopleApi } from "@/lib/blend/people";
import type { BlendDetail } from "@/lib/blend/types";
import { useOffline } from "./parts";

/** What leaving deletes, as the server does it (docs/API.md, "Joining and leaving"). */
export const LEAVING_DELETES = [
  "your votes, vetoes and what you asked to keep out",
  "your notes and your answers to challenges",
  "suggestions of yours that nobody decided on",
  "your scores with the others, and what you took up from them or brought to them",
  "your switches, your notifications about this Blend and the invitations you sent that are still open",
  "your taste profile, when no other Blend uses it",
];

function Choice({ name, options, value, onChange, legend }: { name: string; legend: string; value: boolean; onChange: (v: boolean) => void; options: [string, string] }) {
  return (
    <fieldset className="grid gap-1.5">
      <legend className="mb-1 text-sm font-medium">{legend}</legend>
      {[true, false].map((on, i) => (
        <label key={String(on)} className="flex cursor-pointer items-start gap-2 rounded-lg p-1 has-[:focus-visible]:ring-2 has-[:focus-visible]:ring-ring">
          <input type="radio" name={name} checked={value === on} onChange={() => onChange(on)} className="mt-1 size-4 accent-[var(--foreground)]" />
          <span className="text-sm">{options[i]}</span>
        </label>
      ))}
    </fieldset>
  );
}

export function LeaveDialog({ blend, open, onOpenChange, onCloseAutoFocus }: { blend: BlendDetail; open: boolean; onOpenChange: (open: boolean) => void; onCloseAutoFocus?: (event: Event) => void }) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const offline = useOffline();
  const name = useId();
  const kept = blend.me?.keep_playlist === true && blend.me.playlist_id !== null;
  const [keepPlaylist, setKeepPlaylist] = useState(true);
  const [keepTracks, setKeepTracks] = useState(true);
  const leave = useMutation({
    mutationFn: () => peopleApi.leave(blend.id, { keep_playlist: keepPlaylist, remove_tracks: !keepTracks }),
    onSuccess: () => {
      onOpenChange(false);
      queryClient.removeQueries({ queryKey: blendKeys.one(blend.id) });
      void queryClient.invalidateQueries({ queryKey: blendKeys.list });
      void queryClient.invalidateQueries({ queryKey: ["me", "library"] });
      toast.success(`You left “${blend.name}”.`);
      router.push(BLENDS_HOME);
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t leave the Blend.")),
  });
  return (
    <Dialog open={open} onOpenChange={(next) => !leave.isPending && onOpenChange(next)}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-lg" data-testid="blend-leave-dialog" onCloseAutoFocus={onCloseAutoFocus}>
        <DialogHeader>
          <DialogTitle>Leave “{blend.name}”?</DialogTitle>
          <DialogDescription>From now on nothing about you is used in this Blend. The next playlist is made without your taste.</DialogDescription>
        </DialogHeader>
        <div className="grid gap-4 text-sm">
          <div className="grid gap-1">
            <p className="font-medium">Deleted at once</p>
            <ul className="list-disc space-y-0.5 pl-5 text-muted-foreground">
              {LEAVING_DELETES.map((line) => (
                <li key={line}>{line}</li>
              ))}
            </ul>
            <p className="text-muted-foreground">Past playlists keep the tracks that were there, without your name. Your own record of what you agreed to stays with you. Joining again starts anew.</p>
          </div>
          <Choice name={`${name}-tracks`} legend="Tracks you added to the Blend" value={keepTracks} onChange={setKeepTracks} options={["Leave them in the Blend, without my name", "Take them out"]} />
          {kept && <Choice name={`${name}-copy`} legend="Your copy of the playlist" value={keepPlaylist} onChange={setKeepPlaylist} options={["Keep it as an ordinary playlist of mine", "Delete it"]} />}
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)} disabled={leave.isPending}>
            Stay
          </Button>
          <Button variant="destructive" onClick={() => leave.mutate()} disabled={leave.isPending || offline} data-testid="blend-leave-confirm">
            {leave.isPending ? "Leaving…" : "Leave"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
