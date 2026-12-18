"use client";

/**
 * Sonara Blend (Phase 42), W1: a Blend's Settings (`/blends/[id]/settings`): name, description, type, time zone, end date,
 * pausing, the rules (the few first, the rest under "More rules"), voting, what each role may do (the owner), what it
 * asks people to share (everyone confirms before more counts), guests; archiving, restoring and deleting (the owner).
 * Saving is optimistic: the edits carry the version they started from. When somebody else saved first, the edits stay,
 * on top of what is there now, and the page says what the others changed. W2's cover and W3's modules come in through
 * the `SETTINGS` slot and save on their own.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Archive, ArchiveRestore, Trash2 } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useId, useRef, useState } from "react";
import { toast } from "sonner";
import { useBlend } from "@/components/blend/blend-shell";
import { BlendSlots } from "@/components/blend/slots/slots";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { ListSkeleton } from "@/components/ui/states";
import { Textarea } from "@/components/ui/textarea";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { binText } from "@/lib/blend/admin";
import { blendsApi } from "@/lib/blend/api";
import { isoToLocal, localToIso } from "@/lib/blend/create";
import { blendKeys } from "@/lib/blend/keys";
import { BLENDS_HOME, blendHref } from "@/lib/blend/nav";
import { type BlendDraft, draftChanges, draftErrors, draftOf, hasChanges, pathLabels, rebase, settingsProblems } from "@/lib/blend/rules";
import type { BlendDetail, BlendOptions } from "@/lib/blend/types";
import { useBlendOptions } from "@/lib/blend/use-blends";
import { timeZones } from "@/lib/rewind/rewind";
import { formatDate } from "@/lib/utils/format";
import { recycleApi, recycleKeys } from "@/lib/vault/recycle";
import { ArchivedNote, focusInstead, isClosed, NotAllowed, OfflineNote, Section, Toggle, useOffline } from "../people/parts";
import { RestoreDialog } from "./restore-dialog";
import { EssentialRules, MoreRules, PermissionRules, SharingRequest, VotingRules } from "./rules-editor";

interface Notice {
  others: string[];
  conflicts: string[];
}

/** The draft of this page, following the Blend: a newer Blend replaces an untouched draft and is put under the edits of
 * a touched one. */
function useDraft(blend: BlendDetail) {
  const [state, setState] = useState(() => ({ version: blend.version, base: draftOf(blend), draft: draftOf(blend) }));
  const [notice, setNotice] = useState<Notice | null>(null);
  if (blend.version !== state.version) {
    const theirs = draftOf(blend);
    if (hasChanges(state.base, state.draft)) {
      const next = rebase(state.base, state.draft, theirs);
      setState({ version: blend.version, base: theirs, draft: next.draft });
      if (next.others.length > 0) setNotice({ others: next.others, conflicts: next.conflicts });
    } else {
      setState({ version: blend.version, base: theirs, draft: theirs });
    }
  }
  return {
    ...state,
    notice,
    setNotice,
    setDraft: (draft: BlendDraft) => setState((s) => ({ ...s, draft })),
    reset: () => setState((s) => ({ ...s, draft: s.base })),
    saved: (next: BlendDetail) => setState({ version: next.version, base: draftOf(next), draft: draftOf(next) }),
  };
}

function TimeZoneField({ value, onChange, disabled, error }: { value: string; onChange: (v: string) => void; disabled?: boolean; error?: string }) {
  const list = useId();
  const [zones] = useState(timeZones);
  return (
    <FormField label="Time zone" hint="Refreshes and “today” follow it." error={error}>
      {(c) => (
        <>
          <Input {...c} list={zones.length > 0 ? list : undefined} value={value} onChange={(e) => onChange(e.target.value)} disabled={disabled} autoComplete="off" spellCheck={false} className="max-w-sm" />
          {zones.length > 0 && (
            <datalist id={list}>
              {zones.map((z) => (
                <option key={z} value={z} />
              ))}
            </datalist>
          )}
        </>
      )}
    </FormField>
  );
}

/** Archive, restore and delete: the owner's. */
function KeepOrDelete({ blend }: { blend: BlendDetail }) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const offline = useOffline();
  const user = useCurrentUser();
  const [archiving, setArchiving] = useState(false);
  const [restoring, setRestoring] = useState(false);
  const [deleting, setDeleting] = useState(false);
  // Archive… and Restore…: one of them is there, and after either the other takes its place and gets focus
  const keepButton = useRef<HTMLButtonElement>(null);
  const deleteButton = useRef<HTMLButtonElement>(null);
  const toKeep = (event: Event) => focusInstead(event, keepButton.current);
  const retention = useQuery({ queryKey: recycleKeys.retention, queryFn: recycleApi.retention, enabled: deleting && hasPermission(user, "vault.use"), staleTime: 5 * 60_000, retry: false });
  const closed = isClosed(blend);
  return (
    <Section title="Keep or delete" testId="blend-keep-or-delete">
      <div className="grid gap-3">
        {closed ? (
          <div className="flex flex-wrap items-center gap-2">
            <p className="text-sm">{blend.status === "expired" ? `It ended${blend.expires_at ? ` on ${formatDate(blend.expires_at)}` : ""}.` : "It’s archived."} Restoring it lets it refresh and change again.</p>
            <Button ref={keepButton} variant="outline" onClick={() => setRestoring(true)} disabled={offline} data-testid="blend-restore">
              <ArchiveRestore aria-hidden /> Restore…
            </Button>
          </div>
        ) : (
          <div className="flex flex-wrap items-center gap-2">
            <p className="text-sm">Archiving keeps it as it is: no refreshes, no votes, no changes until you restore it. Everyone keeps seeing it.</p>
            <Button ref={keepButton} variant="outline" onClick={() => setArchiving(true)} disabled={offline} data-testid="blend-archive">
              <Archive aria-hidden /> Archive…
            </Button>
          </div>
        )}
        <div className="flex flex-wrap items-center gap-2">
          <p className="text-sm">Deleting takes it away for everyone.</p>
          <Button ref={deleteButton} variant="destructive" onClick={() => setDeleting(true)} disabled={offline} data-testid="blend-delete">
            <Trash2 aria-hidden /> Delete…
          </Button>
        </div>
      </div>
      <ConfirmDialog
        open={archiving}
        onOpenChange={setArchiving}
        title={`Archive “${blend.name}”?`}
        description="Nothing refreshes and nobody can vote, suggest or change anything until you restore it. People stay in it and can still play it and change what they share."
        confirmLabel="Archive"
        onCloseAutoFocus={toKeep}
        onConfirm={async () => {
          try {
            const next = await blendsApi.archive(blend.id);
            queryClient.setQueryData(blendKeys.detail(blend.id), next);
            void queryClient.invalidateQueries({ queryKey: blendKeys.list });
            toast.success("Archived.");
          } catch (error) {
            toast.error(errorMessage(error, "Couldn’t archive it."));
            throw error;
          }
        }}
      />
      <RestoreDialog blend={blend} open={restoring} onOpenChange={setRestoring} onCloseAutoFocus={toKeep} />
      <ConfirmDialog
        open={deleting}
        onOpenChange={setDeleting}
        title={`Delete “${blend.name}”?`}
        description={
          <span className="grid gap-2">
            <span>Its playlists, votes, suggestions and history go with it, for everyone. Copies people kept stay as their own playlists. Guests’ access ends at once and nothing about them is kept. Everyone keeps their own record of what they shared.</span>
            <span>{binText(retention.data?.days)}</span>
          </span>
        }
        confirmLabel="Delete"
        destructive
        onCloseAutoFocus={(event) => focusInstead(event, deleteButton.current)}
        onConfirm={async () => {
          try {
            await blendsApi.remove(blend.id);
          } catch (error) {
            toast.error(errorMessage(error, "Couldn’t delete it."));
            throw error;
          }
          queryClient.removeQueries({ queryKey: blendKeys.one(blend.id) });
          void queryClient.invalidateQueries({ queryKey: blendKeys.list });
          toast.success(`“${blend.name}” was deleted.`);
          router.push(BLENDS_HOME);
        }}
      />
    </Section>
  );
}

function SettingsForm({ blend, options }: { blend: BlendDetail; options: BlendOptions }) {
  const queryClient = useQueryClient();
  const offline = useOffline();
  const { version, base, draft, setDraft, reset, saved, notice, setNotice } = useDraft(blend);
  const [serverErrors, setServerErrors] = useState<Record<string, string>>({});
  const [tried, setTried] = useState(false);
  const [moreOpen, setMoreOpen] = useState(false);
  const owner = blend.role === "owner";
  const closed = isClosed(blend);
  const editable = blend.access.configure && !closed;
  const disabled = !editable;
  const local = {
    ...settingsProblems(draft.settings, options.limits),
    ...(draft.name.trim() ? {} : { name: "Give the Blend a name." }),
    ...(draft.type === "genre" && draft.settings.rules.content.genres.include.length === 0 ? { "settings.rules.content.genres.include": "Choose at least one genre for a Genre Blend." } : {}),
    ...(draft.type === "temporary" && !draft.expires_at ? { expires_at: "A Temporary Blend needs an end." } : {}),
    ...(draft.expires_at && new Date(draft.expires_at) <= new Date() && draft.expires_at !== base.expires_at ? { expires_at: "Choose an end in the future." } : {}),
  };
  const errors: Record<string, string> = { ...(tried ? local : {}), ...serverErrors };
  const changed = hasChanges(base, draft);
  const type = options.types.find((t) => t.id === draft.type);
  const update = (next: Partial<BlendDraft>) => {
    setDraft({ ...draft, ...next });
    setServerErrors({});
  };

  const save = useMutation({
    mutationFn: () => blendsApi.update(blend.id, { expected_version: version, ...draftChanges(base, draft) }),
    onSuccess: (next) => {
      // the draft first, so the newer Blend arriving isn't taken for somebody else's change
      saved(next);
      queryClient.setQueryData(blendKeys.detail(blend.id), next);
      void queryClient.invalidateQueries({ queryKey: blendKeys.list });
      setNotice(null);
      setTried(false);
      toast.success(next.outdated.length > 0 ? "Saved. The playlist is made again with the new rules." : "Saved.");
    },
    onError: async (error) => {
      if (isApiError(error) && error.status === 409 && error.code === "conflict") {
        // somebody saved first: fetch theirs; `useDraft` puts my edits on top and says what they changed
        await queryClient.refetchQueries({ queryKey: blendKeys.detail(blend.id), exact: true });
        toast.error("Someone else saved changes meanwhile. Your edits are kept; look at them and save again.");
        return;
      }
      if (isApiError(error) && error.status === 422) {
        const fields = draftErrors(error.fieldErrors);
        setServerErrors(fields);
        if (Object.keys(fields).some((k) => k.startsWith("settings.rules.") && !["settings.rules.length.value", "settings.rules.familiarity"].includes(k))) setMoreOpen(true);
        toast.error("Some settings need another look.");
        return;
      }
      toast.error(errorMessage(error, "Couldn’t save the settings."));
    },
  });

  const submit = () => {
    setTried(true);
    if (Object.keys(local).length > 0) {
      toast.error("Some settings need another look.");
      return;
    }
    save.mutate();
  };

  return (
    <form
      className="grid gap-5"
      noValidate
      onSubmit={(e) => {
        e.preventDefault();
        submit();
      }}
      data-testid="blend-settings-form"
    >
      {notice && (
        <div className="grid gap-1 rounded-lg border border-amber-500/40 bg-amber-500/5 p-3 text-sm" role="status" data-testid="blend-settings-conflict">
          <p className="font-medium">Someone else changed these settings while you were editing: {pathLabels(notice.others).join(", ")}.</p>
          {notice.conflicts.length > 0 ? (
            <p>You both changed {pathLabels(notice.conflicts).join(", ")}: their choice is shown there now. Your other edits are kept. Look and save again.</p>
          ) : (
            <p>Your edits are kept on top of theirs. Save when you’re ready.</p>
          )}
          <Button type="button" variant="ghost" size="sm" className="justify-self-start" onClick={() => setNotice(null)}>
            Got it
          </Button>
        </div>
      )}
      {!blend.access.configure && !closed && <NotAllowed>The owner lets only some roles change these settings. You can see them here.</NotAllowed>}

      <Section title="About">
        <div className="grid gap-3">
          <FormField label="Name" error={errors.name}>
            {(c) => <Input {...c} value={draft.name} onChange={(e) => update({ name: e.target.value })} maxLength={200} disabled={disabled} data-testid="blend-name" />}
          </FormField>
          <FormField label="Description" optional error={errors.description}>
            {(c) => <Textarea {...c} value={draft.description} onChange={(e) => update({ description: e.target.value })} maxLength={2000} rows={3} disabled={disabled} />}
          </FormField>
          <FormField label="Type" hint={type?.description} error={errors.type}>
            {(c) => <SelectField {...c} value={draft.type} onValueChange={(t) => update({ type: t })} options={options.types.map((t) => ({ value: t.id, label: t.label, description: t.description }))} disabled={disabled} />}
          </FormField>
          {draft.type !== blend.type && <p className="text-sm text-muted-foreground">Changing the type keeps the rules below as they are; change them too if you like.</p>}
          <TimeZoneField value={draft.timezone} onChange={(timezone) => update({ timezone })} disabled={disabled} error={errors.timezone} />
          <div className="grid gap-2">
            <FormField label={draft.type === "temporary" ? "Ends" : "Ends (optional)"} hint="In this browser’s time. Afterwards the Blend is kept as it was and can be restored." error={errors.expires_at}>
              {(c) => <Input {...c} type="datetime-local" value={isoToLocal(draft.expires_at)} onChange={(e) => update({ expires_at: localToIso(e.target.value) })} disabled={disabled} className="max-w-xs" />}
            </FormField>
            {draft.expires_at && draft.type !== "temporary" && !disabled && (
              <Button type="button" variant="ghost" size="sm" className="justify-self-start" onClick={() => update({ expires_at: null })}>
                No end
              </Button>
            )}
          </div>
          {!closed && <Toggle title="Paused" description="It doesn’t refresh by itself. People can still ask for a new playlist." checked={draft.paused} onChange={(paused) => update({ paused })} disabled={disabled} />}
        </div>
      </Section>

      <Section title="Rules" description="Saving new rules makes the playlist again." testId="blend-settings-rules">
        <EssentialRules settings={draft.settings} onChange={(settings) => update({ settings })} options={options} errors={errors} disabled={disabled} />
        <MoreRules settings={draft.settings} onChange={(settings) => update({ settings })} options={options} errors={errors} disabled={disabled} labels={blend.labels} type={draft.type} open={moreOpen} onOpenChange={setMoreOpen} />
      </Section>

      <Section title="Voting">
        <VotingRules settings={draft.settings} onChange={(settings) => update({ settings })} options={options} errors={errors} disabled={disabled} />
      </Section>

      <Section title="What it asks of people" description="Each person decides for themselves; asking doesn’t turn anything on.">
        <SharingRequest settings={draft.settings} onChange={(settings) => update({ settings })} options={options} disabled={disabled} before={base.settings.sharing_request} />
      </Section>

      {owner && (
        <Section title="What roles may do" description="For everyone in that role.">
          <PermissionRules settings={draft.settings} onChange={(settings) => update({ settings })} options={options} disabled={disabled} />
        </Section>
      )}

      <Section title="Guests" description="People without an account, through a link of their own.">
        {blend.guests_available ? (
          <p className="text-sm">
            Guests are {blend.allow_guests ? "allowed" : "not allowed"} in this Blend. Turn them on or off, and make guest links, in{" "}
            <Link href={blendHref(blend.id, "/participants")} className="font-medium underline-offset-4 hover:underline">
              Participants
            </Link>
            .
          </p>
        ) : (
          <p className="text-sm text-muted-foreground">Guests are turned off on this server.</p>
        )}
      </Section>

      {editable && (
        <div className="sticky bottom-0 z-10 -mx-1 flex flex-wrap items-center gap-2 border-t bg-background/95 px-1 py-3 backdrop-blur">
          <Button type="submit" disabled={!changed || save.isPending || offline} data-testid="blend-settings-save">
            {save.isPending ? "Saving…" : "Save settings"}
          </Button>
          <Button type="button" variant="ghost" onClick={reset} disabled={!changed || save.isPending}>
            Undo changes
          </Button>
          <span className="text-sm text-muted-foreground" role="status">
            {changed ? "Not saved yet." : ""}
          </span>
        </div>
      )}
    </form>
  );
}

export function BlendSettingsPage() {
  const blend = useBlend();
  const options = useBlendOptions();
  if (!blend.access.configure && !blend.access.delete)
    return (
      <Section title="Settings">
        <NotAllowed>Only the owner, and people the owner lets, can change this Blend’s settings.</NotAllowed>
      </Section>
    );
  return (
    <div className="grid min-w-0 gap-5" data-testid="blend-settings">
      <ArchivedNote blend={blend} />
      <OfflineNote />
      {options.data ? <SettingsForm key={blend.id} blend={blend} options={options.data} /> : options.isError ? <p className="text-sm text-destructive">{errorMessage(options.error, "Couldn’t load the choices.")}</p> : <ListSkeleton rows={4} />}
      <BlendSlots kind="SETTINGS" blend={blend} />
      {blend.access.delete && <KeepOrDelete blend={blend} />}
    </div>
  );
}
