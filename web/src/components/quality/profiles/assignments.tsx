"use client";

/**
 * Sonara Quality (Phase 36), QP: where shared profiles apply. The most specific assignment wins (recording, album,
 * artist, genre, library folder, then the server default); collections use their own. Changing an assignment needs
 * Manage quality; everyone with Use quality sees them.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Plus, Trash2 } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { useGenres } from "@/components/metadata/genre-picker";
import { SingleSelect, type SelectOption } from "@/components/smart/single-select";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { NumberInput, SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { ListSkeleton } from "@/components/ui/states";
import { libraryApi, searchApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import { qualityKeys } from "@/lib/quality/api";
import { type Assignment, type AssignmentTarget, type QualityProfile, qualityProfileKeys, qualityProfilesApi } from "@/lib/quality/profiles";
import { useDebouncedValue } from "@/lib/utils/use-debounced-value";

const NONE = "__none";

export const TARGET_LABELS: Record<AssignmentTarget, string> = {
  server: "Server default",
  library_root: "Library folder",
  genre: "Genre",
  artist: "Artist",
  album: "Album",
  track: "Recording",
  collection: "Collection",
};

type AddKind = "library_root" | "genre" | "artist" | "album";
const ADD_KINDS: readonly AddKind[] = ["library_root", "genre", "artist", "album"];

function TargetPicker({ kind, value, onPick }: { kind: AddKind; value: string | null; onPick: (id: string, label: string) => void }) {
  const [query, setQuery] = useState("");
  const q = useDebouncedValue(query.trim(), 250);
  const roots = useQuery({ queryKey: queryKeys.libraryRoots, queryFn: libraryApi.roots, enabled: kind === "library_root" });
  const genres = useGenres();
  const search = useQuery({ queryKey: ["search", "quality-assign", kind, q], queryFn: ({ signal }) => searchApi.search(q, 15, signal), enabled: (kind === "artist" || kind === "album") && q.length > 0 });
  let options: SelectOption[] = [];
  if (kind === "library_root") options = (roots.data?.items ?? []).map((r) => ({ value: r.id, label: r.name, hint: r.path }));
  else if (kind === "genre") options = (genres.data?.items ?? []).map((g) => ({ value: g.id, label: g.name }));
  else if (kind === "artist") options = (search.data?.artists ?? []).map((a) => ({ value: a.id, label: a.name }));
  else options = (search.data?.albums ?? []).map((a) => ({ value: a.id, label: a.title, hint: a.artist?.name ?? undefined }));
  const searching = kind === "artist" || kind === "album";
  return (
    <SingleSelect
      value={value}
      onChange={(id, option) => onPick(id, option.label)}
      options={options}
      placeholder={`Choose ${kind === "library_root" ? "a library folder" : kind === "album" ? "an album" : `a ${kind}`}`}
      label={TARGET_LABELS[kind]}
      loading={searching ? search.isFetching && options.length === 0 : kind === "library_root" ? roots.isPending : genres.isPending}
      onQueryChange={searching ? setQuery : undefined}
      emptyText={searching && !q ? "Type to search." : "Nothing matches."}
    />
  );
}

function AddAssignmentDialog({ open, onOpenChange, profiles }: { open: boolean; onOpenChange: (open: boolean) => void; profiles: QualityProfile[] }) {
  const queryClient = useQueryClient();
  const [kind, setKind] = useState<AddKind>("library_root");
  const [target, setTarget] = useState<{ id: string; label: string } | null>(null);
  const [profileId, setProfileId] = useState<string>(profiles[0]?.id ?? "");
  const [priority, setPriority] = useState(0);
  const save = useMutation({
    mutationFn: () => qualityProfilesApi.assign({ target_kind: kind, target_id: target?.id, profile_id: profileId, priority: kind === "genre" ? priority : 0 }),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: qualityProfileKeys.all });
      void queryClient.invalidateQueries({ queryKey: qualityKeys.all });
      toast.success(`Assigned to ${target?.label ?? "it"}. Its recordings are reclassified in the background.`);
      onOpenChange(false);
      setTarget(null);
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t assign the profile.")),
  });
  return (
    <Dialog open={open} onOpenChange={(o) => !save.isPending && onOpenChange(o)}>
      <DialogContent className="sm:max-w-md" data-testid="quality-assign-dialog">
        <DialogHeader>
          <DialogTitle>Assign a profile</DialogTitle>
          <DialogDescription>Recordings take the most specific assignment. A recording’s own profile is set on its page.</DialogDescription>
        </DialogHeader>
        <div className="grid gap-4">
          <FormField label="Apply to">
            {(control) => (
              <SelectField<AddKind>
                {...control}
                value={kind}
                onValueChange={(k) => {
                  setKind(k);
                  setTarget(null);
                }}
                options={ADD_KINDS.map((k) => ({ value: k, label: TARGET_LABELS[k] }))}
              />
            )}
          </FormField>
          <div className="grid gap-1.5">
            <span className="text-sm font-medium">{TARGET_LABELS[kind]}</span>
            <TargetPicker key={kind} kind={kind} value={target?.id ?? null} onPick={(id, label) => setTarget({ id, label })} />
          </div>
          <FormField label="Profile">
            {(control) => <SelectField {...control} value={profileId} onValueChange={setProfileId} options={profiles.map((p) => ({ value: p.id, label: p.name }))} data-testid="quality-assign-profile" />}
          </FormField>
          {kind === "genre" && (
            <FormField label="Priority" hint="When a recording has several genres with profiles, the highest priority wins (then the name).">
              {(control) => <NumberInput {...control} value={priority} onValueChange={(v) => setPriority(Number.isNaN(v) ? 0 : Math.min(100, Math.round(v)))} />}
            </FormField>
          )}
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)} disabled={save.isPending}>
            Cancel
          </Button>
          <Button onClick={() => save.mutate()} disabled={!target || !profileId || save.isPending} data-testid="quality-assign-save">
            {save.isPending ? "Assigning…" : "Assign"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/** The server default and the other assignments. `profiles`: shared profiles that can be assigned. */
export function Assignments({ profiles, canManage }: { profiles: QualityProfile[]; canManage: boolean }) {
  const queryClient = useQueryClient();
  const list = useQuery({ queryKey: qualityProfileKeys.assignments, queryFn: () => qualityProfilesApi.assignments() });
  const [adding, setAdding] = useState(false);
  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: qualityProfileKeys.all });
    void queryClient.invalidateQueries({ queryKey: qualityKeys.all });
  };
  const setServer = useMutation({
    mutationFn: (profileId: string | null) => qualityProfilesApi.assign({ target_kind: "server", profile_id: profileId }),
    onSuccess: (_, profileId) => {
      refresh();
      toast.success(profileId ? "Server default changed. Recordings are reclassified in the background." : "No server default now.");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t change the server default.")),
  });
  const remove = useMutation({
    mutationFn: (a: Assignment) => qualityProfilesApi.unassign(a.id),
    onSuccess: () => {
      refresh();
      toast.success("Assignment removed.");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t remove the assignment.")),
  });
  const items = list.data?.items ?? [];
  const server = items.find((a) => a.target_kind === "server");
  const others = items.filter((a) => a.target_kind !== "server");
  return (
    <section className="grid gap-3" aria-labelledby="quality-assignments-title" data-testid="quality-assignments">
      <div className="flex flex-wrap items-end justify-between gap-2">
        <div className="grid gap-0.5">
          <h2 id="quality-assignments-title" className="text-base font-semibold">
            Where profiles apply
          </h2>
          <p className="text-sm text-muted-foreground text-pretty">The most specific wins: a recording, its album, its artist, its genre, its library folder, then the server default.</p>
        </div>
        {canManage && (
          <Button variant="outline" onClick={() => setAdding(true)} disabled={profiles.length === 0} data-testid="quality-assign-add">
            <Plus aria-hidden /> Assign
          </Button>
        )}
      </div>
      {list.isPending ? (
        <ListSkeleton rows={2} />
      ) : list.isError ? (
        <p className="text-sm text-destructive" role="alert">
          {errorMessage(list.error, "Couldn’t load the assignments.")}
        </p>
      ) : (
        <div className="grid gap-3 rounded-2xl border bg-card p-4">
          <FormField label="Server default" hint={server ? undefined : "Without a default, recordings with no other assignment have no profile (and no compliance)."}>
            {(control) => (
              <SelectField
                {...control}
                value={server?.profile_id ?? NONE}
                onValueChange={(v) => setServer.mutate(v === NONE ? null : v)}
                options={[{ value: NONE, label: "None" }, ...profiles.map((p) => ({ value: p.id, label: p.name }))]}
                disabled={!canManage || setServer.isPending}
                data-testid="quality-server-default"
              />
            )}
          </FormField>
          {others.length > 0 ? (
            <ul className="divide-y rounded-xl border" aria-label="Other assignments">
              {others.map((a) => (
                <li key={a.id} className="flex flex-wrap items-center gap-2 px-3 py-2 text-sm" data-testid="quality-assignment">
                  <span className="text-muted-foreground">{TARGET_LABELS[a.target_kind]}</span>
                  <span className="min-w-0 flex-1 truncate font-medium">{a.target_name ?? "(removed)"}</span>
                  <span className="truncate">{a.profile_name}</span>
                  {a.target_kind === "genre" && a.priority !== 0 && <span className="text-xs text-muted-foreground">priority {a.priority}</span>}
                  {canManage && (
                    <Button variant="ghost" size="icon-sm" aria-label={`Remove the assignment of ${a.target_name ?? "this target"}`} onClick={() => remove.mutate(a)} disabled={remove.isPending}>
                      <Trash2 aria-hidden />
                    </Button>
                  )}
                </li>
              ))}
            </ul>
          ) : (
            <p className="text-sm text-muted-foreground">No other assignments.</p>
          )}
        </div>
      )}
      {canManage && adding && <AddAssignmentDialog open={adding} onOpenChange={setAdding} profiles={profiles} />}
    </section>
  );
}
