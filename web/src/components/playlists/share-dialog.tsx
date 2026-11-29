"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Search, UserMinus, UserPlus } from "lucide-react";
import { useId, useState } from "react";
import { toast } from "sonner";
import { DemoReason } from "@/components/demo/demo-reason";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { SelectField } from "@/components/ui/fields";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { playlistsApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { MemberRequest, MemberRole, Playlist, PlaylistMember, PlaylistMembers, PlaylistPerson, PlaylistVisibility } from "@/lib/api/types";
import { invalidatePlaylist } from "@/lib/library/use-playlists";
import { useDemoRestriction } from "@/lib/auth/use-demo";
import { GENERAL_ACCESS, generalAccessNote, initials, personName, roleOptions, viewOnlySharing } from "@/lib/playlists/sharing";
import { useDebouncedValue } from "@/lib/utils/use-debounced-value";

/** The server's own words for a refused change (422 field messages first). */
export function shareErrorMessage(error: unknown, fallback: string): string {
  if (isApiError(error)) {
    const first = Object.values(error.fields).flat()[0];
    if (first) return first.charAt(0).toUpperCase() + first.slice(1) + (/[.!?]$/.test(first) ? "" : ".");
  }
  return errorMessage(error, fallback);
}

export function PersonAvatar({ person, className }: { person: Pick<PlaylistPerson, "display_name" | "username">; className?: string }) {
  return (
    <span className={`grid size-8 shrink-0 place-items-center rounded-full bg-muted text-xs font-semibold text-muted-foreground ${className ?? ""}`} aria-hidden>
      {initials(personName(person))}
    </span>
  );
}

function useMembers(playlistId: string, enabled = true) {
  return useQuery({ queryKey: queryKeys.playlistMembers(playlistId), queryFn: () => playlistsApi.members(playlistId), enabled });
}

function MemberRow({ playlist, member }: { playlist: Playlist; member: PlaylistMember }) {
  const queryClient = useQueryClient();
  const [error, setError] = useState<string | null>(null);
  const name = personName(member.user);
  const save = useMutation({
    mutationFn: (body: MemberRequest) => playlistsApi.setMember(playlist.id, member.user.id, body),
    onSuccess: (members) => {
      setError(null);
      queryClient.setQueryData(queryKeys.playlistMembers(playlist.id), members);
      invalidatePlaylist(queryClient, playlist.id);
      void queryClient.invalidateQueries({ queryKey: queryKeys.playlistActivity(playlist.id) });
    },
    onError: (e) => setError(shareErrorMessage(e, `Couldn’t change what ${name} can do.`)),
  });
  const remove = useMutation({
    mutationFn: () => playlistsApi.removeMember(playlist.id, member.user.id),
    onSuccess: () => {
      queryClient.setQueryData<PlaylistMembers>(queryKeys.playlistMembers(playlist.id), (old) =>
        old ? { ...old, members: old.members.filter((m) => m.user.id !== member.user.id) } : old,
      );
      invalidatePlaylist(queryClient, playlist.id);
      void queryClient.invalidateQueries({ queryKey: queryKeys.playlistActivity(playlist.id) });
      toast.success(`${name} no longer has access`);
    },
    onError: (e) => setError(shareErrorMessage(e, `Couldn’t remove ${name}.`)),
  });
  const busy = save.isPending || remove.isPending;
  const collaborator = member.role === "collaborator";
  const update = (patch: Partial<MemberRequest>) =>
    save.mutate({ role: member.role, can_remove: member.can_remove, can_reorder: member.can_reorder, ...patch });
  return (
    <li className="grid gap-2 rounded-xl border bg-background/40 p-3" data-testid="share-member" data-user-id={member.user.id}>
      <div className="flex min-w-0 flex-wrap items-center gap-3">
        <PersonAvatar person={member.user} />
        <div className="grid min-w-0 flex-1 basis-32">
          <span className="truncate text-sm font-medium">{name}</span>
          <span className="truncate text-xs text-muted-foreground">@{member.user.username}</span>
        </div>
        <div className="flex items-center gap-1">
          <SelectField
            aria-label={`What ${name} can do`}
            className="w-32"
            value={member.role}
            options={roleOptions(playlist.kind)}
            disabled={busy}
            onValueChange={(role: MemberRole) => update({ role, ...(role === "viewer" ? { can_remove: false, can_reorder: false } : {}) })}
          />
          <Button variant="ghost" size="icon-sm" aria-label={`Remove ${name}`} disabled={busy} onClick={() => remove.mutate()}>
            <UserMinus aria-hidden />
          </Button>
        </div>
      </div>
      {collaborator && (
        <div className="grid gap-2 border-t pt-2 sm:pl-11">
          <label className="flex items-center justify-between gap-3 text-sm">
            <span>Can remove anyone’s tracks</span>
            <Switch checked={member.can_remove} disabled={busy} onCheckedChange={(can_remove) => update({ can_remove })} aria-label={`${name} can remove anyone’s tracks`} />
          </label>
          <label className="flex items-center justify-between gap-3 text-sm">
            <span>Can reorder</span>
            <Switch checked={member.can_reorder} disabled={busy} onCheckedChange={(can_reorder) => update({ can_reorder })} aria-label={`${name} can reorder`} />
          </label>
          <p className="text-xs text-muted-foreground">Collaborators can always add tracks and remove the ones they added.</p>
        </div>
      )}
      {error && (
        <p role="alert" className="text-xs text-destructive">
          {error}
        </p>
      )}
    </li>
  );
}

function AddPeople({ playlist, members }: { playlist: Playlist; members: PlaylistMembers }) {
  const queryClient = useQueryClient();
  const searchId = useId();
  const [query, setQuery] = useState("");
  const [role, setRole] = useState<MemberRole>("viewer");
  const [error, setError] = useState<string | null>(null);
  const q = useDebouncedValue(query.trim(), 250);
  const people = useQuery({
    queryKey: queryKeys.people(q),
    queryFn: ({ signal }) => playlistsApi.people(q, signal),
    enabled: q.length > 0,
    staleTime: 30_000,
  });
  const taken = new Set([members.owner.id, ...members.members.map((m) => m.user.id)]);
  const results = (people.data?.items ?? []).filter((p) => !taken.has(p.id));
  const add = useMutation({
    mutationFn: (person: PlaylistPerson) => playlistsApi.setMember(playlist.id, person.id, { role }),
    onSuccess: (next, person) => {
      setError(null);
      setQuery("");
      queryClient.setQueryData(queryKeys.playlistMembers(playlist.id), next);
      invalidatePlaylist(queryClient, playlist.id);
      void queryClient.invalidateQueries({ queryKey: queryKeys.playlistActivity(playlist.id) });
      const becameShared = members.visibility === "private" && next.visibility === "shared";
      toast.success(
        becameShared
          ? `Shared with ${personName(person)}. The playlist was private, so it’s now open to the people you add.`
          : `Shared with ${personName(person)}`,
      );
    },
    onError: (e) => setError(shareErrorMessage(e, "Couldn’t share the playlist.")),
  });
  const options = roleOptions(playlist.kind);
  const demo = useDemoRestriction("public_sharing");
  return (
    <div className="grid gap-2">
      <Label htmlFor={searchId} className="text-sm font-medium">
        Add people
      </Label>
      <div className="flex min-w-0 flex-wrap gap-2">
        <div className="relative min-w-0 flex-1 basis-40">
          <Search className="pointer-events-none absolute left-2.5 top-1/2 size-4 -translate-y-1/2 text-muted-foreground" aria-hidden />
          <Input
            id={searchId}
            type="search"
            autoComplete="off"
            placeholder="Search by name or username"
            className="pl-8"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            disabled={Boolean(demo)}
            aria-describedby={demo ? `${searchId}-demo` : undefined}
          />
        </div>
        <SelectField aria-label="Role for people you add" className="w-32" value={role} onValueChange={setRole} options={options} disabled={Boolean(demo)} />
      </div>
      {demo && <DemoReason id={`${searchId}-demo`} />}
      {viewOnlySharing(playlist.kind) && (
        <p className="text-xs text-muted-foreground">This playlist fills itself, so it can only be shared to view.</p>
      )}
      {error && (
        <p role="alert" className="text-xs text-destructive" data-testid="share-error">
          {error}
        </p>
      )}
      {q.length > 0 && (
        <ul className="grid max-h-56 gap-1 overflow-y-auto" aria-label="People found">
          {people.isPending ? (
            <li>
              <Skeleton className="h-10" />
            </li>
          ) : people.isError ? (
            <li className="text-xs text-destructive">{errorMessage(people.error, "Couldn’t search for people.")}</li>
          ) : results.length === 0 ? (
            <li className="px-1 py-2 text-xs text-muted-foreground">No one else matches “{q}”.</li>
          ) : (
            results.map((person) => (
              <li key={person.id} className="flex min-w-0 items-center gap-3 rounded-lg px-1 py-1">
                <PersonAvatar person={person} />
                <div className="grid min-w-0 flex-1">
                  <span className="truncate text-sm font-medium">{personName(person)}</span>
                  <span className="truncate text-xs text-muted-foreground">@{person.username}</span>
                </div>
                <Button size="sm" variant="outline" disabled={add.isPending} onClick={() => add.mutate(person)} aria-label={`Add ${personName(person)}`}>
                  <UserPlus aria-hidden /> Add
                </Button>
              </li>
            ))
          )}
        </ul>
      )}
    </div>
  );
}

function GeneralAccess({ playlist, memberCount }: { playlist: Playlist; memberCount: number }) {
  const queryClient = useQueryClient();
  const groupId = useId();
  const [error, setError] = useState<string | null>(null);
  const change = useMutation({
    mutationFn: (visibility: PlaylistVisibility) => playlistsApi.update(playlist.id, { visibility }),
    onSuccess: (saved) => {
      setError(null);
      queryClient.setQueryData(queryKeys.playlist(playlist.id), saved);
      queryClient.setQueryData<PlaylistMembers>(queryKeys.playlistMembers(playlist.id), (old) => (old ? { ...old, visibility: saved.visibility } : old));
      invalidatePlaylist(queryClient, playlist.id);
      void queryClient.invalidateQueries({ queryKey: queryKeys.playlistActivity(playlist.id) });
    },
    onError: (e) => setError(shareErrorMessage(e, "Couldn’t change who can open the playlist.")),
  });
  const value = change.isPending && change.variables ? change.variables : playlist.visibility;
  const note = generalAccessNote(value, memberCount);
  // Demo guests keep their playlists private: the other choices stay visible, switched off.
  const demo = useDemoRestriction("public_sharing");
  return (
    <fieldset className="grid gap-2">
      <legend id={groupId} className="pb-1 text-sm font-medium">
        General access
      </legend>
      <RadioGroup value={value} onValueChange={(v) => change.mutate(v as PlaylistVisibility)} aria-labelledby={groupId} className="grid gap-2" disabled={change.isPending}>
        {GENERAL_ACCESS.map((o) => {
          const off = Boolean(demo) && o.value !== "private";
          return (
            <Label
              key={o.value}
              htmlFor={`${groupId}-${o.value}`}
              className="flex cursor-pointer items-start gap-3 rounded-xl border p-3 font-normal has-[[data-state=checked]]:border-brand has-[[data-state=checked]]:bg-brand/5 has-[:disabled]:cursor-not-allowed has-[:disabled]:opacity-60"
            >
              <RadioGroupItem id={`${groupId}-${o.value}`} value={o.value} className="mt-0.5" disabled={off} aria-describedby={off ? `${groupId}-demo` : undefined} />
              <span className="grid gap-0.5">
                <span className="text-sm font-medium">{o.label}</span>
                <span className="text-xs text-muted-foreground">{o.description}</span>
              </span>
            </Label>
          );
        })}
      </RadioGroup>
      {demo && <DemoReason id={`${groupId}-demo`} />}
      {note && (
        <p className="text-xs text-muted-foreground" role="status" data-testid="general-access-note">
          {note}
        </p>
      )}
      {error && (
        <p role="alert" className="text-xs text-destructive">
          {error}
        </p>
      )}
    </fieldset>
  );
}

function ShareBody({ playlist: initial }: { playlist: Playlist }) {
  // Opened from a menu, the playlist object may be older than the server copy; keep it current.
  const playlist = useQuery({ queryKey: queryKeys.playlist(initial.id), queryFn: () => playlistsApi.get(initial.id), placeholderData: initial }).data ?? initial;
  const members = useMembers(playlist.id);
  return (
    <div className="grid min-w-0 gap-5">
      <DialogHeader>
        <DialogTitle>Share “{playlist.name}”</DialogTitle>
        <DialogDescription>Choose who can open this playlist, and who can add to it.</DialogDescription>
      </DialogHeader>
      {members.isPending ? (
        <Skeleton className="h-64" />
      ) : members.isError ? (
        <ErrorState error={members.error} title="Couldn’t load who has access" onRetry={() => void members.refetch()} />
      ) : (
        <>
          <GeneralAccess playlist={playlist} memberCount={members.data.members.length} />
          <AddPeople playlist={playlist} members={members.data} />
          <section className="grid gap-2" aria-label="People with access">
            <h3 className="text-sm font-medium">People with access</h3>
            <div className="flex min-w-0 items-center gap-3 px-3">
              <PersonAvatar person={members.data.owner} />
              <span className="min-w-0 flex-1 truncate text-sm">
                {personName(members.data.owner)} <span className="text-muted-foreground">· Owner</span>
              </span>
            </div>
            {members.data.members.length === 0 ? (
              <p className="px-3 text-xs text-muted-foreground">Nobody else yet.</p>
            ) : (
              <ul className="grid gap-2">
                {members.data.members.map((m) => (
                  <MemberRow key={m.user.id} playlist={playlist} member={m} />
                ))}
              </ul>
            )}
          </section>
        </>
      )}
    </div>
  );
}

/** Sharing for the playlist owner: general access, people and their roles. */
export function ShareDialog({ playlist, open, onOpenChange }: { playlist: Playlist; open: boolean; onOpenChange: (open: boolean) => void }) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-lg" data-testid="share-dialog">
        {open && <ShareBody playlist={playlist} />}
      </DialogContent>
    </Dialog>
  );
}
