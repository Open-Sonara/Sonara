"use client";

/**
 * Sonara Watch (Phase 37), WP: `/watch/profiles` (§53.28, §53.29). Official monitoring profiles (read-only: copy one
 * to edit it), yours and the ones shared with everyone; your default monitoring profile; and the effective settings
 * explained (each with where it comes from and the limit that lowered it). Profiles are collection profiles, edited
 * with the same editor as in Collections (which has the Watch keys too).
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { KeyRound, SlidersHorizontal } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { ProfileForm } from "@/components/collections/profiles";
import { SectionIntro } from "@/components/collections/section-intro";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Dialog, DialogContent } from "@/components/ui/dialog";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage } from "@/lib/api/errors";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { collectionKeys } from "@/lib/collections/api";
import { monitoringKeys, type Profile, type ProfileSettings, profileSummary, profilesApi, usedByText } from "@/lib/collections/monitoring";
import { watchKeys, watchPreferencesApi } from "@/lib/watch/api";
import { chainLines, effectiveRows, splitProfiles, watchAutomationKeys, watchProfilesApi, watchSummary } from "@/lib/watch/automation";
import { RecycleBinNote } from "@/components/vault/recovery/bin-note";

function EditDialog({ profile, onClose }: { profile: Profile | null; onClose: () => void }) {
  const options = useQuery({ queryKey: monitoringKeys.profileOptions, queryFn: profilesApi.options, staleTime: 5 * 60_000 });
  const queryClient = useQueryClient();
  return (
    <Dialog open={profile !== null} onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="max-h-[92dvh] overflow-y-auto sm:max-w-2xl" data-testid="watch-profile-dialog">
        {profile && (
          <ProfileForm
            initial={{ name: profile.name, description: profile.description ?? "", scope: profile.scope, settings: JSON.parse(JSON.stringify(profile.settings ?? {})) as ProfileSettings }}
            mode="edit"
            profileId={profile.id}
            options={options.data ?? null}
            onDone={() => {
              void queryClient.invalidateQueries({ queryKey: watchKeys.all });
              onClose();
            }}
          />
        )}
      </DialogContent>
    </Dialog>
  );
}

function ProfileItem({ profile, isDefault, onEdit, onCopy, onDelete, onDefault, busy }: { profile: Profile; isDefault: boolean; onEdit: () => void; onCopy: () => void; onDelete: () => void; onDefault: (on: boolean) => void; busy: boolean }) {
  const watch = watchSummary(profile.settings);
  return (
    <li className="grid gap-2 px-4 py-3" data-testid="watch-profile-row" data-official-key={profile.official_key ?? undefined}>
      <div className="flex flex-wrap items-center gap-2">
        <p className="font-medium">{profile.name}</p>
        {profile.official && <ToneBadge tone="good">Official</ToneBadge>}
        {profile.needs_review && <ToneBadge tone="warning">Needs review</ToneBadge>}
        {isDefault && <ToneBadge tone="neutral">Your default</ToneBadge>}
      </div>
      {profile.description && <p className="text-sm text-muted-foreground text-pretty">{profile.description}</p>}
      <p className="text-xs text-muted-foreground">
        {profileSummary(profile.settings)}
        {watch ? ` · ${watch}` : ""} · {usedByText(profile.used_by)}
      </p>
      <div className="flex flex-wrap gap-2">
        {profile.editable && !profile.official && (
          <Button variant="outline" size="sm" className="h-8" aria-label={`Edit ${profile.name}`} onClick={onEdit}>
            Edit
          </Button>
        )}
        <Button variant="outline" size="sm" className="h-8" aria-label={`Copy ${profile.name} to edit`} onClick={onCopy} disabled={busy} data-testid="watch-profile-copy">
          {profile.official ? "Copy to edit" : "Copy"}
        </Button>
        {!profile.needs_review && (
          <Button variant="outline" size="sm" className="h-8" aria-label={isDefault ? `Stop using ${profile.name} as your default` : `Make ${profile.name} your default monitoring profile`} onClick={() => onDefault(!isDefault)} disabled={busy}>
            {isDefault ? "Stop using as default" : "Make my default"}
          </Button>
        )}
        {profile.editable && !profile.official && (
          <Button variant="outline" size="sm" className="h-8" aria-label={`Delete ${profile.name}`} onClick={onDelete}>
            Delete
          </Button>
        )}
      </div>
    </li>
  );
}

function ProfileList({ label, items, testId, ...rest }: { label: string; items: Profile[]; testId: string; defaultId: string | null; busy: boolean; onEdit: (p: Profile) => void; onCopy: (p: Profile) => void; onDelete: (p: Profile) => void; onDefault: (p: Profile, on: boolean) => void }) {
  if (items.length === 0) return null;
  return (
    <section aria-label={label} className="grid gap-2" data-testid={testId}>
      <h3 className="text-sm font-semibold">{label}</h3>
      <ul className="divide-y rounded-2xl border bg-card">
        {items.map((p) => (
          <ProfileItem key={p.id} profile={p} isDefault={rest.defaultId === p.id} busy={rest.busy} onEdit={() => rest.onEdit(p)} onCopy={() => rest.onCopy(p)} onDelete={() => rest.onDelete(p)} onDefault={(on) => rest.onDefault(p, on)} />
        ))}
      </ul>
    </section>
  );
}

/** Your effective settings (no artist, target or collection: what anything you monitor starts from). */
export function EffectiveSettings() {
  const query = useQuery({ queryKey: watchAutomationKeys.effective(), queryFn: () => watchProfilesApi.effective() });
  return (
    <section aria-labelledby="watch-effective-title" className="grid gap-3 rounded-2xl border bg-card p-4" data-testid="watch-effective">
      <div className="grid gap-1">
        <h3 id="watch-effective-title" className="text-sm font-semibold">
          How your settings combine
        </h3>
        <p className="text-sm text-muted-foreground text-pretty">
          The most specific level wins: an artist’s or target’s own settings, then its profile, the collection’s profile, your default monitoring profile, your library defaults and the server’s. The administrator’s limits apply last. Open an artist or target to see its own.
        </p>
      </div>
      {query.isPending ? (
        <ListSkeleton rows={3} />
      ) : query.isError ? (
        <ErrorState error={query.error} title="Couldn’t load your effective settings" onRetry={() => void query.refetch()} />
      ) : (
        <>
          <ol className="flex flex-wrap gap-1.5 text-xs" aria-label="Levels, most specific first">
            {chainLines(query.data.chain).map((line) => (
              <li key={line.level} className="rounded-full border px-2 py-0.5">
                {line.text}
                {line.state === "skipped" ? " (needs review, skipped)" : line.state === "empty" ? " (nothing set)" : ""}
              </li>
            ))}
          </ol>
          <dl className="grid gap-2 sm:grid-cols-2">
            {effectiveRows(query.data).map((row) => (
              <div key={row.key} className="grid min-w-0 gap-0.5 rounded-lg border p-3" data-testid={`watch-effective-${row.key}`}>
                <dt className="text-xs text-muted-foreground">{row.label}</dt>
                <dd className="text-sm font-medium break-words">{row.value}</dd>
                <dd className="text-xs text-muted-foreground">
                  {row.source}
                  {row.limited ? `. ${row.limited}` : ""}
                </dd>
              </div>
            ))}
          </dl>
        </>
      )}
    </section>
  );
}

export function WatchProfilesPage() {
  const user = useCurrentUser();
  const queryClient = useQueryClient();
  const allowed = hasPermission(user, "collections.use");
  const list = useQuery({ queryKey: monitoringKeys.profiles, queryFn: profilesApi.list, enabled: allowed });
  const prefs = useQuery({ queryKey: watchKeys.preferences, queryFn: watchPreferencesApi.get, enabled: allowed });
  const [editing, setEditing] = useState<Profile | null>(null);
  const [deleting, setDeleting] = useState<Profile | null>(null);
  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: monitoringKeys.profiles });
    void queryClient.invalidateQueries({ queryKey: collectionKeys.all });
    void queryClient.invalidateQueries({ queryKey: watchKeys.all });
  };
  const copy = useMutation({
    mutationFn: (p: Profile) => watchProfilesApi.copy(p.id),
    onSuccess: (copied) => {
      refresh();
      toast.success(`Copied as “${copied.name}”. Make it yours.`);
      setEditing(copied);
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t copy the profile.")),
  });
  const makeDefault = useMutation({
    mutationFn: ({ p, on }: { p: Profile; on: boolean }) => watchPreferencesApi.update({ default_profile_id: on ? p.id : null }),
    onSuccess: (_, { p, on }) => {
      refresh();
      toast.success(on ? `${p.name} is now your default monitoring profile.` : "You have no default monitoring profile now.");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t change your default profile.")),
  });
  const remove = useMutation({
    mutationFn: (p: Profile) => profilesApi.remove(p.id),
    onSuccess: (_, p) => {
      refresh();
      toast.success(`Deleted ${p.name}.`);
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t delete the profile.")),
  });
  if (!allowed) {
    return <EmptyState icon={KeyRound} title="Monitoring isn’t available for your account" description="Monitoring profiles need the permission to use collections (collections.use). Ask an administrator to add it to your role." className="mt-2" />;
  }
  const groups = splitProfiles(list.data?.items ?? []);
  const handlers = {
    defaultId: prefs.data?.default_profile_id ?? null,
    busy: copy.isPending || makeDefault.isPending,
    onEdit: (p: Profile) => setEditing(p),
    onCopy: (p: Profile) => copy.mutate(p),
    onDelete: (p: Profile) => setDeleting(p),
    onDefault: (p: Profile, on: boolean) => makeDefault.mutate({ p, on }),
  };
  return (
    <div className="grid min-w-0 gap-5" data-testid="watch-profiles-page">
      <SectionIntro title="Monitoring profiles" description="Reusable choices for what Sonara Watch monitors and what happens to what it finds. Official profiles can’t be changed: copy one to make it yours. Your default applies to anything you monitor that doesn’t choose a profile." />
      <EffectiveSettings />
      {list.isPending ? (
        <ListSkeleton rows={5} />
      ) : list.isError ? (
        <ErrorState error={list.error} title="Couldn’t load profiles" onRetry={() => void list.refetch()} />
      ) : list.data.items.length === 0 ? (
        <EmptyState icon={SlidersHorizontal} title="No profiles yet" description="Sonara Collections is turned off on this server, or there are no profiles to show." />
      ) : (
        <>
          <ProfileList label="Yours" items={groups.yours} testId="watch-profiles-yours" {...handlers} />
          <ProfileList label="Official" items={groups.official} testId="watch-profiles-official" {...handlers} />
          <ProfileList label="Shared with everyone" items={groups.shared} testId="watch-profiles-shared" {...handlers} />
        </>
      )}
      <EditDialog profile={editing} onClose={() => setEditing(null)} />
      <ConfirmDialog
        open={deleting !== null}
        onOpenChange={(o) => !o && setDeleting(null)}
        title={`Delete ${deleting?.name ?? "this profile"}?`}
        description={
          <>
            Artists, targets and collections that use it keep monitoring with inherited settings. No music is touched.
            <RecycleBinNote />
          </>
        }
        confirmLabel="Delete profile"
        destructive
        onConfirm={() => (deleting ? remove.mutateAsync(deleting) : undefined)}
      />
    </div>
  );
}
