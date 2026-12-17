"use client";

/**
 * Sonara Blend (Phase 42), W1: the center's Settings (`/blends/settings`). Your preferences (`GET/PUT
 * /blends/preferences`): whether people may invite you by name, what the consent dialog starts with when you join, the
 * notifications new Blends start with, and quiet hours. For administrators also the server's `blend` settings group
 * (which works while Blend is off, so it can be turned on here) and the list of every Blend of the server, which says
 * that a Blend exists, whose it is and how big, and nothing that's in it.
 */
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Trash2 } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { BlendsOff } from "@/components/blend/blend-parts";
import { OfflineNote, Section, Toggle, useOffline } from "@/components/blend/people/parts";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { NumberInput, SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { type AdminBlend, adminKeys, binText, blendAdminApi, type BlendServerSettings, SERVER_NUMBERS, serverSettingsProblems } from "@/lib/blend/admin";
import { blendsApi, blendsOff, retryBlends } from "@/lib/blend/api";
import { blendKeys } from "@/lib/blend/keys";
import { same } from "@/lib/blend/rules";
import type { BlendOptions, BlendPreferences } from "@/lib/blend/types";
import { labelOf, useBlendOptions } from "@/lib/blend/use-blends";
import { formatDate } from "@/lib/utils/format";
import { recycleApi, recycleKeys } from "@/lib/vault/recycle";

/** The fields of `after` that differ from `before` (what `PUT /blends/preferences` takes). */
export function preferenceChanges(before: BlendPreferences, after: BlendPreferences): Partial<BlendPreferences> {
  const out: Partial<BlendPreferences> = {};
  for (const key of ["allow_invites", "sharing", "notify", "quiet_hours"] as const) if (!same(before[key], after[key])) (out as Record<string, unknown>)[key] = after[key];
  return out;
}

const TIME = /^([01]\d|2[0-3]):[0-5]\d$/;

function PreferencesForm({ prefs, options }: { prefs: BlendPreferences; options: BlendOptions }) {
  const queryClient = useQueryClient();
  const offline = useOffline();
  const [draft, setDraft] = useState(prefs);
  const [base, setBase] = useState(prefs);
  if (base !== prefs) {
    // saved here or elsewhere: start from it unless there are edits
    if (same(draft, base)) setDraft(prefs);
    setBase(prefs);
  }
  const changes = preferenceChanges(prefs, draft);
  const dirty = Object.keys(changes).length > 0;
  const quietBad = draft.quiet_hours.enabled && (!TIME.test(draft.quiet_hours.start) || !TIME.test(draft.quiet_hours.end));
  const save = useMutation({
    mutationFn: () => blendsApi.savePreferences(changes),
    onSuccess: (next) => {
      queryClient.setQueryData(blendKeys.preferences, next);
      toast.success("Saved.");
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t save your preferences.")),
  });
  const quiet = draft.quiet_hours;
  return (
    <form
      className="grid gap-5"
      onSubmit={(e) => {
        e.preventDefault();
        if (!quietBad) save.mutate();
      }}
      data-testid="blend-preferences"
    >
      <Section title="Invitations">
        <Toggle
          title="People may invite me by name"
          description="Off: nobody finds you when they invite people, and whoever tries gets the same answer as for anyone who can’t be invited. Links people send you still work."
          checked={draft.allow_invites}
          onChange={(allow_invites) => setDraft({ ...draft, allow_invites })}
          testId="blend-allow-invites"
        />
      </Section>
      <Section title="What I share when I join" description="What the switches start with when you join a Blend; you choose again each time, and only what that Blend asks for starts on. Changing these changes no Blend you’re in: that’s My privacy in each Blend.">
        <ul className="divide-y">
          {options.switches.map((s) => (
            <li key={s.id}>
              <Toggle title={s.label} description={s.description} checked={draft.sharing[s.id] === true} onChange={(v) => setDraft({ ...draft, sharing: { ...draft.sharing, [s.id]: v } })} />
            </li>
          ))}
        </ul>
      </Section>
      <Section title="Notifications" description="What new Blends start with; each Blend can be changed on its own.">
        <ul className="divide-y">
          {options.notification_kinds.map((k) => (
            <li key={k.id}>
              <Toggle title={k.label} description={k.description || undefined} checked={draft.notify[k.id] ?? k.default} onChange={(v) => setDraft({ ...draft, notify: { ...draft.notify, [k.id]: v } })} />
            </li>
          ))}
        </ul>
        <div className="grid gap-3 border-t pt-3">
          <Toggle title="Quiet hours" description="Notifications by email, push or chat wait until they end, in your time zone. In Sonara they arrive as usual." checked={quiet.enabled} onChange={(enabled) => setDraft({ ...draft, quiet_hours: { ...quiet, enabled } })} />
          {quiet.enabled && (
            <div className="grid max-w-md gap-3 sm:grid-cols-2">
              <FormField label="From" error={quietBad && !TIME.test(quiet.start) ? "Enter a time like 22:00." : null}>
                {(c) => <Input {...c} type="time" value={quiet.start} onChange={(e) => setDraft({ ...draft, quiet_hours: { ...quiet, start: e.target.value } })} />}
              </FormField>
              <FormField label="Until" error={quietBad && !TIME.test(quiet.end) ? "Enter a time like 08:00." : null}>
                {(c) => <Input {...c} type="time" value={quiet.end} onChange={(e) => setDraft({ ...draft, quiet_hours: { ...quiet, end: e.target.value } })} />}
              </FormField>
            </div>
          )}
        </div>
      </Section>
      <div className="flex flex-wrap items-center gap-2">
        <Button type="submit" disabled={!dirty || quietBad || save.isPending || offline} data-testid="blend-preferences-save">
          {save.isPending ? "Saving…" : "Save preferences"}
        </Button>
        {dirty && (
          <Button type="button" variant="ghost" onClick={() => setDraft(prefs)} disabled={save.isPending}>
            Undo changes
          </Button>
        )}
      </div>
    </form>
  );
}

function Preferences() {
  const options = useBlendOptions();
  const prefs = useQuery({ queryKey: blendKeys.preferences, queryFn: blendsApi.preferences, retry: retryBlends });
  if (options.isPending || prefs.isPending)
    return (
      <LoadingRegion label="Loading your preferences">
        <ListSkeleton rows={3} />
      </LoadingRegion>
    );
  if (blendsOff(prefs.error) || blendsOff(options.error)) return <BlendsOff />;
  if (options.isError) return <ErrorState error={options.error} title="Couldn’t load the choices" onRetry={() => void options.refetch()} />;
  if (prefs.isError) return <ErrorState error={prefs.error} title="Couldn’t load your preferences" onRetry={() => void prefs.refetch()} />;
  return <PreferencesForm prefs={prefs.data} options={options.data} />;
}

// --- administrators -------------------------------------------------------------------------------------------------

function ServerSettingsForm({ value }: { value: BlendServerSettings }) {
  const queryClient = useQueryClient();
  const offline = useOffline();
  const [draft, setDraft] = useState(value);
  const [base, setBase] = useState(value);
  const [tried, setTried] = useState(false);
  const [serverErrors, setServerErrors] = useState<Record<string, string>>({});
  if (base !== value) {
    if (same(draft, base)) setDraft(value);
    setBase(value);
  }
  const problems = serverSettingsProblems(draft);
  const errors = { ...(tried ? problems : {}), ...serverErrors };
  const dirty = !same(draft, value);
  const set = (changes: Partial<BlendServerSettings>) => {
    setDraft({ ...draft, ...changes });
    setServerErrors({});
  };
  const save = useMutation({
    mutationFn: () => blendAdminApi.saveSettings(draft),
    onSuccess: (next) => {
      queryClient.setQueryData(adminKeys.settings, next);
      // what the server allows shows everywhere in Blend
      void queryClient.invalidateQueries({ queryKey: blendKeys.all });
      setTried(false);
      toast.success(next.enabled ? "Saved." : "Saved. Blend is off: nothing was deleted, and it all comes back when it’s turned on.");
    },
    onError: (error) => {
      if (isApiError(error) && error.status === 422) setServerErrors(error.fieldErrors);
      toast.error(errorMessage(error, "Couldn’t save the settings."));
    },
  });
  return (
    <form
      className="grid gap-4"
      noValidate
      onSubmit={(e) => {
        e.preventDefault();
        setTried(true);
        if (Object.keys(problems).length === 0) save.mutate();
      }}
      data-testid="blend-server-settings"
    >
      <Toggle title="Blend is on for this server" description="Off: Blend pages say it’s off and nothing runs; nothing is deleted." checked={draft.enabled} onChange={(enabled) => set({ enabled })} testId="blend-server-enabled" />
      <div className="grid gap-3 sm:grid-cols-2">
        {SERVER_NUMBERS.map((n) => (
          <FormField key={n.key} label={n.label} hint={`${n.hint} ${n.min.toLocaleString("en-US")} to ${n.max.toLocaleString("en-US")}.`} error={errors[n.key]}>
            {(c) => <NumberInput {...c} value={draft[n.key]} onValueChange={(v) => set({ [n.key]: v } as Partial<BlendServerSettings>)} suffix={n.unit} className="max-w-48" />}
          </FormField>
        ))}
      </div>
      <Toggle title="Invitation links" description="Off: people can only be invited by name; links that exist stop working." checked={draft.allow_links} onChange={(allow_links) => set({ allow_links })} />
      <Toggle title="Guests" description="People without an account, through guest links." checked={draft.guests_enabled} onChange={(guests_enabled) => set({ guests_enabled })} />
      <Toggle title="Music from outside the library" description="Blends may look for new music at this server’s discovery providers." checked={draft.external_discovery} onChange={(external_discovery) => set({ external_discovery })} />
      <Toggle title="Compare how music sounds" description="Off: comparisons use genres and artists only, without loading the library’s sound index (for small machines)." checked={draft.advanced_analysis} onChange={(advanced_analysis) => set({ advanced_analysis })} />
      <FormField label="Routine Blend notifications" hint="Together, once per Blend and period, unless people choose otherwise. Off: each at once.">
        {(c) => (
          <SelectField
            {...c}
            value={draft.digest_frequency}
            onValueChange={(digest_frequency) => set({ digest_frequency })}
            options={[
              { value: "off", label: "Each at once" },
              { value: "daily", label: "Once a day" },
              { value: "weekly", label: "Once a week" },
            ]}
            className="max-w-48"
          />
        )}
      </FormField>
      <div className="flex flex-wrap items-center gap-2">
        <Button type="submit" disabled={!dirty || save.isPending || offline} data-testid="blend-server-save">
          {save.isPending ? "Saving…" : "Save server settings"}
        </Button>
        {dirty && (
          <Button type="button" variant="ghost" onClick={() => setDraft(value)} disabled={save.isPending}>
            Undo changes
          </Button>
        )}
      </div>
    </form>
  );
}

function ServerSettings() {
  const query = useQuery({ queryKey: adminKeys.settings, queryFn: blendAdminApi.settings });
  return (
    <Section title="Server settings" description="For everyone on this server. Works while Blend is off." testId="blend-server-section">
      {query.isPending ? <ListSkeleton rows={3} /> : query.isError ? <ErrorState error={query.error} title="Couldn’t load the server settings" onRetry={() => void query.refetch()} /> : <ServerSettingsForm value={query.data} />}
    </Section>
  );
}

function AdminRow({ item, onDelete }: { item: AdminBlend; onDelete: (item: AdminBlend) => void }) {
  const options = useBlendOptions().data;
  return (
    <TableRow data-testid="blend-admin-row">
      <TableCell className="max-w-56 truncate font-medium">{item.name}</TableCell>
      <TableCell>{item.owner ?? <span className="text-muted-foreground">Without their name</span>}</TableCell>
      <TableCell>{labelOf(options?.statuses, item.status) ?? item.status}</TableCell>
      <TableCell className="tabular-nums">{item.participants.toLocaleString("en-US")}</TableCell>
      <TableCell className="tabular-nums">{item.snapshots.toLocaleString("en-US")}</TableCell>
      <TableCell>{formatDate(item.created_at)}</TableCell>
      <TableCell>{item.last_generated_at ? formatDate(item.last_generated_at) : "Never"}</TableCell>
      <TableCell>
        <Button variant="ghost" size="icon-sm" onClick={() => onDelete(item)} aria-label={`Delete ${item.name}`}>
          <Trash2 aria-hidden />
        </Button>
      </TableCell>
    </TableRow>
  );
}

function Administration() {
  const queryClient = useQueryClient();
  const user = useCurrentUser();
  const [deleting, setDeleting] = useState<AdminBlend | null>(null);
  const list = useInfiniteQuery({
    queryKey: adminKeys.list,
    queryFn: ({ pageParam }) => blendAdminApi.list(pageParam),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
    retry: retryBlends,
  });
  const retention = useQuery({ queryKey: recycleKeys.retention, queryFn: recycleApi.retention, enabled: deleting !== null && hasPermission(user, "vault.use"), retry: false, staleTime: 5 * 60_000 });
  const items = list.data?.pages.flatMap((p) => p.items) ?? [];
  return (
    <Section
      title="Every Blend on this server"
      description="Administrators see that a Blend exists, its name, its owner (unless they take part without their name), how many people are in it and its dates. Not its tracks, votes, notes or what anyone shares."
      testId="blend-administration"
    >
      {list.isPending ? (
        <ListSkeleton rows={3} />
      ) : blendsOff(list.error) ? (
        <p className="text-sm text-muted-foreground">Blend is off, so the list isn’t shown. Turn it on above to see it.</p>
      ) : list.isError ? (
        <ErrorState error={list.error} title="Couldn’t load the Blends" onRetry={() => void list.refetch()} />
      ) : items.length === 0 ? (
        <p className="text-sm text-muted-foreground">Nobody has started a Blend yet.</p>
      ) : (
        <div className="grid gap-2">
          <div className="overflow-x-auto rounded-xl border bg-background">
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Name</TableHead>
                  <TableHead>Owner</TableHead>
                  <TableHead>Status</TableHead>
                  <TableHead>People</TableHead>
                  <TableHead>Playlists</TableHead>
                  <TableHead>Started</TableHead>
                  <TableHead>Last made</TableHead>
                  <TableHead>
                    <span className="sr-only">Actions</span>
                  </TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {items.map((item) => (
                  <AdminRow key={item.id} item={item} onDelete={setDeleting} />
                ))}
              </TableBody>
            </Table>
          </div>
          {list.hasNextPage && (
            <Button variant="outline" className="justify-self-start" onClick={() => void list.fetchNextPage()} disabled={list.isFetchingNextPage}>
              {list.isFetchingNextPage ? "Loading…" : "Show more"}
            </Button>
          )}
        </div>
      )}
      <ConfirmDialog
        open={deleting !== null}
        onOpenChange={(open) => !open && setDeleting(null)}
        title={`Delete “${deleting?.name ?? ""}”?`}
        description={`Its playlists, votes and history go for everyone in it, and they’re told. Copies people kept stay as their own playlists. ${binText(retention.data?.days)}`}
        confirmLabel="Delete"
        destructive
        onConfirm={async () => {
          if (!deleting) return;
          try {
            await blendAdminApi.remove(deleting.id);
          } catch (error) {
            toast.error(errorMessage(error, "Couldn’t delete it."));
            throw error;
          }
          void queryClient.invalidateQueries({ queryKey: adminKeys.list });
          void queryClient.invalidateQueries({ queryKey: blendKeys.list });
          toast.success(`“${deleting.name}” was deleted.`);
        }}
      />
    </Section>
  );
}

export function CenterSettingsPage() {
  const user = useCurrentUser();
  const admin = hasPermission(user, "system.manage");
  return (
    <div className="grid min-w-0 gap-5" data-testid="blend-center-settings">
      <OfflineNote />
      <Preferences />
      {admin && (
        <>
          <h2 className="pt-2 text-lg font-semibold tracking-tight">For administrators</h2>
          <ServerSettings />
          <Administration />
        </>
      )}
    </div>
  );
}
