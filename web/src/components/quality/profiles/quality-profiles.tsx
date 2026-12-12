"use client";

/**
 * Sonara Quality (Phase 36), QP: `/quality/profiles`. Official profiles (read-only, copyable), profiles everyone
 * shares, your own, the profile your own view of compliance uses, and where shared profiles apply.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FileUp, Plus, SlidersHorizontal } from "lucide-react";
import { useId, useState, type FormEvent } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { Textarea } from "@/components/ui/textarea";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage } from "@/lib/api/errors";
import { qualityKeys } from "@/lib/quality/api";
import {
  downloadPortable,
  type ImportResult,
  type ProfileList,
  profileSummary,
  type QualityProfile,
  qualityProfileKeys,
  qualityProfilesApi,
  type ReviewItem,
} from "@/lib/quality/profiles";
import { Assignments } from "./assignments";
import { type EditorTarget, ProfileEditorDialog } from "./profile-editor";
import { RecycleBinNote } from "@/components/vault/recovery/bin-note";

const SHARED = "__shared";

function usedByText(n: number): string {
  if (n === 0) return "Not assigned";
  return `Assigned ${n} time${n === 1 ? "" : "s"}`;
}

function ProfileRow({
  profile,
  isPersonal,
  onOpen,
  onCopy,
  onDelete,
}: {
  profile: QualityProfile;
  isPersonal: boolean;
  onOpen: () => void;
  onCopy: () => void;
  onDelete: () => void;
}) {
  const queryClient = useQueryClient();
  const exporting = useMutation({
    mutationFn: () => qualityProfilesApi.exportFile(profile.id),
    onSuccess: (file) => downloadPortable(file),
    onError: (e) => toast.error(errorMessage(e, "Couldn’t export the profile.")),
  });
  const review = useMutation({
    mutationFn: () => qualityProfilesApi.review(profile.id),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: qualityProfileKeys.all });
      toast.success(`“${profile.name}” is ready to use.`);
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t mark it reviewed.")),
  });
  const off = profile.relies_on.filter((r) => !r.on);
  return (
    <li className="grid gap-2 px-4 py-3" data-testid="quality-profile-row">
      <div className="flex flex-wrap items-center gap-2">
        <p className="font-medium">{profile.name}</p>
        {profile.official && <ToneBadge tone="good">Official</ToneBadge>}
        {profile.scope === "system" && !profile.official && <ToneBadge tone="neutral">For everyone</ToneBadge>}
        {profile.scope === "personal" && <ToneBadge tone="neutral">Only you</ToneBadge>}
        {profile.needs_review && <ToneBadge tone="warning">Needs review</ToneBadge>}
        {isPersonal && <ToneBadge tone="neutral">Your view</ToneBadge>}
      </div>
      {profile.description && <p className="text-sm text-muted-foreground text-pretty">{profile.description}</p>}
      <p className="text-xs text-muted-foreground">
        {profileSummary(profile)}
        {profile.scope === "system" && ` · ${usedByText(profile.used_by)}`}
      </p>
      {profile.relies_on.length > 0 && (
        <div className="text-xs text-muted-foreground">
          {off.length > 0 ? (
            <p>
              <span className="font-medium text-foreground">Relies on settings that are off:</span> {off.map((r) => r.label).join("; ")}. It classifies files without them, but can’t create variants or backups by itself.
            </p>
          ) : (
            <p>Relies on: {profile.relies_on.map((r) => r.label).join("; ")} (on).</p>
          )}
        </div>
      )}
      <div className="flex flex-wrap gap-2">
        <Button variant="outline" size="sm" className="h-8" aria-label={`${profile.editable ? "Edit" : "View"} ${profile.name}`} onClick={onOpen}>
          {profile.editable ? "Edit" : "View"}
        </Button>
        <Button variant="outline" size="sm" className="h-8" aria-label={`Copy ${profile.name}`} onClick={onCopy}>
          Copy
        </Button>
        <Button variant="outline" size="sm" className="h-8" aria-label={`Export ${profile.name}`} onClick={() => exporting.mutate()} disabled={exporting.isPending}>
          Export
        </Button>
        {profile.needs_review && profile.editable && (
          <Button variant="outline" size="sm" className="h-8" aria-label={`Mark reviewed: ${profile.name}`} onClick={() => review.mutate()} disabled={review.isPending}>
            Mark reviewed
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

function CopyDialog({ profile, canManage, onClose, onCopied }: { profile: QualityProfile | null; canManage: boolean; onClose: () => void; onCopied: (copy: QualityProfile) => void }) {
  const queryClient = useQueryClient();
  const [name, setName] = useState("");
  const [scope, setScope] = useState<"personal" | "system">("personal");
  const copy = useMutation({
    mutationFn: () => qualityProfilesApi.copy(profile!.id, { name: name.trim() || undefined, scope }),
    onSuccess: (copied) => {
      void queryClient.invalidateQueries({ queryKey: qualityProfileKeys.all });
      toast.success(`Created “${copied.name}”.`);
      setName("");
      setScope("personal");
      onCopied(copied);
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t copy the profile.")),
  });
  const submit = (event: FormEvent) => {
    event.preventDefault();
    copy.mutate();
  };
  return (
    <Dialog open={profile !== null} onOpenChange={(o) => !o && !copy.isPending && onClose()}>
      <DialogContent className="sm:max-w-md" data-testid="quality-copy-dialog">
        <form onSubmit={submit} className="grid gap-4">
          <DialogHeader>
            <DialogTitle>Copy “{profile?.name}”</DialogTitle>
            <DialogDescription>The copy has the same settings and is yours to edit.</DialogDescription>
          </DialogHeader>
          <FormField label="Name" optional hint={`Leave empty for “${profile?.name} (copy)”.`}>
            {(control) => <Input {...control} value={name} onChange={(e) => setName(e.target.value)} maxLength={100} autoComplete="off" />}
          </FormField>
          {canManage && (
            <fieldset className="grid gap-1.5">
              <legend className="pb-1 text-sm font-medium">Who it’s for</legend>
              <RadioGroup value={scope} onValueChange={(v) => setScope(v as "personal" | "system")} className="grid gap-2 sm:grid-cols-2">
                {(["personal", "system"] as const).map((v) => (
                  <div key={v} className="flex items-center gap-2 rounded-lg border px-3 py-2">
                    <RadioGroupItem id={`quality-copy-${v}`} value={v} />
                    <Label htmlFor={`quality-copy-${v}`} className="font-normal">
                      {v === "personal" ? "Only me" : "Everyone"}
                    </Label>
                  </div>
                ))}
              </RadioGroup>
            </fieldset>
          )}
          <DialogFooter>
            <Button type="button" variant="outline" onClick={onClose} disabled={copy.isPending}>
              Cancel
            </Button>
            <Button type="submit" disabled={copy.isPending} data-testid="quality-copy-submit">
              {copy.isPending ? "Copying…" : "Copy and edit"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function ReviewList({ title, items }: { title: string; items: ReviewItem[] }) {
  if (items.length === 0) return null;
  return (
    <section className="grid gap-1">
      <h3 className="text-sm font-medium">{title}</h3>
      <ul className="list-disc pl-5 text-sm text-muted-foreground">
        {items.map((item, i) => (
          <li key={i}>{item.message}</li>
        ))}
      </ul>
    </section>
  );
}

function ImportDialog({ open, onOpenChange }: { open: boolean; onOpenChange: (open: boolean) => void }) {
  const fileId = useId();
  const queryClient = useQueryClient();
  const [text, setText] = useState("");
  const [name, setName] = useState("");
  const [problem, setProblem] = useState<string | null>(null);
  const [result, setResult] = useState<ImportResult | null>(null);
  const importing = useMutation({
    mutationFn: (content: unknown) => qualityProfilesApi.importFile(content, name.trim()),
    onSuccess: (r) => {
      setResult(r);
      void queryClient.invalidateQueries({ queryKey: qualityProfileKeys.all });
      toast.success(`Imported “${r.profile.name}”. Review it before you use it.`);
    },
    onError: (e) => setProblem(errorMessage(e, "Couldn’t import the profile.")),
  });
  const close = (next: boolean) => {
    if (importing.isPending) return;
    if (!next) {
      setText("");
      setName("");
      setProblem(null);
      setResult(null);
    }
    onOpenChange(next);
  };
  const submit = (event: FormEvent) => {
    event.preventDefault();
    setProblem(null);
    let content: unknown;
    try {
      content = JSON.parse(text);
    } catch {
      setProblem("This isn’t a quality profile file (it isn’t valid JSON).");
      return;
    }
    if (!content || typeof content !== "object" || Array.isArray(content)) {
      setProblem("This isn’t a quality profile file.");
      return;
    }
    importing.mutate(content);
  };
  const r = result?.review;
  return (
    <Dialog open={open} onOpenChange={close}>
      <DialogContent className="max-h-[92dvh] overflow-y-auto sm:max-w-lg" data-testid="quality-import-dialog">
        <DialogHeader>
          <DialogTitle>{result ? `Review “${result.profile.name}”` : "Import a quality profile"}</DialogTitle>
          <DialogDescription>{result ? "It was imported as your own profile for you to review. Here’s what Sonara changed." : "Imported profiles arrive with upgrade searches off and wait for your review before they can be used."}</DialogDescription>
        </DialogHeader>
        {result && r ? (
          <div className="grid gap-3" data-testid="quality-import-review">
            <ReviewList title="Turned off" items={r.turned_off} />
            <ReviewList title="Removed" items={r.stripped} />
            <ReviewList title="Limited by this server" items={r.limited} />
            <ReviewList title="Ignored (unknown to this server)" items={r.ignored} />
            {!r.turned_off.length && !r.stripped.length && !r.limited.length && !r.ignored.length && <p className="text-sm text-muted-foreground">Nothing had to change.</p>}
            <p className="text-sm">Check its tiers, then choose Mark reviewed.</p>
            <DialogFooter>
              <Button onClick={() => close(false)}>Done</Button>
            </DialogFooter>
          </div>
        ) : (
          <form onSubmit={submit} className="grid gap-4" noValidate>
            <div className="grid gap-1.5">
              <Label htmlFor={fileId}>Profile file</Label>
              <Input
                id={fileId}
                type="file"
                accept=".json,application/json"
                onChange={(e) => {
                  setProblem(null);
                  const file = e.target.files?.[0];
                  if (file) void file.text().then(setText);
                }}
              />
            </div>
            <FormField label="Or paste it" error={problem}>
              {(control) => <Textarea {...control} value={text} onChange={(e) => setText(e.target.value)} rows={6} className="font-mono text-xs" data-testid="quality-import-text" />}
            </FormField>
            <FormField label="Name" optional hint="Leave empty to keep the file’s name.">
              {(control) => <Input {...control} value={name} onChange={(e) => setName(e.target.value)} maxLength={100} autoComplete="off" />}
            </FormField>
            <DialogFooter>
              <Button type="button" variant="outline" onClick={() => close(false)}>
                Cancel
              </Button>
              <Button type="submit" disabled={importing.isPending || !text.trim()} data-testid="quality-import-submit">
                {importing.isPending ? "Importing…" : "Import"}
              </Button>
            </DialogFooter>
          </form>
        )}
      </DialogContent>
    </Dialog>
  );
}

function PersonalChoice({ data }: { data: ProfileList }) {
  const queryClient = useQueryClient();
  const set = useMutation({
    mutationFn: (id: string | null) => qualityProfilesApi.setPersonal(id),
    onSuccess: (r) => {
      void queryClient.invalidateQueries({ queryKey: qualityProfileKeys.all });
      void queryClient.invalidateQueries({ queryKey: qualityKeys.all });
      toast.success(r.profile ? `Your view now uses “${r.profile.name}”.` : "Your view now uses the shared profiles.");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t change your view.")),
  });
  const choices = data.items.filter((p) => !p.needs_review);
  return (
    <section className="grid gap-2 rounded-2xl border bg-card p-4" aria-labelledby="quality-personal-title">
      <h2 id="quality-personal-title" className="text-base font-semibold">
        Your view
      </h2>
      <FormField label="Judge compliance for me with" hint="Only what you see changes. Shared files, upgrades and replacements follow the shared profiles.">
        {(control) => (
          <SelectField
            {...control}
            value={data.personal_profile_id ?? SHARED}
            onValueChange={(v) => set.mutate(v === SHARED ? null : v)}
            options={[{ value: SHARED, label: "The shared profiles" }, ...choices.map((p) => ({ value: p.id, label: p.name }))]}
            disabled={set.isPending}
            data-testid="quality-personal-profile"
          />
        )}
      </FormField>
    </section>
  );
}

export function QualityProfiles() {
  const queryClient = useQueryClient();
  const list = useQuery({ queryKey: qualityProfileKeys.list, queryFn: qualityProfilesApi.list });
  const [editing, setEditing] = useState<EditorTarget | null>(null);
  const [copying, setCopying] = useState<QualityProfile | null>(null);
  const [deleting, setDeleting] = useState<QualityProfile | null>(null);
  const [importing, setImporting] = useState(false);
  const remove = useMutation({
    mutationFn: (p: QualityProfile) => qualityProfilesApi.remove(p.id),
    onSuccess: (_, p) => {
      void queryClient.invalidateQueries({ queryKey: qualityProfileKeys.all });
      void queryClient.invalidateQueries({ queryKey: qualityKeys.all });
      toast.success(`Deleted “${p.name}”.`);
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t delete the profile.")),
  });

  if (list.isPending) return <ListSkeleton rows={5} />;
  if (list.isError) return <ErrorState error={list.error} title="Couldn’t load quality profiles" onRetry={() => void list.refetch()} />;
  const data = list.data;
  const officials = data.items.filter((p) => p.official);
  const shared = data.items.filter((p) => p.scope === "system" && !p.official);
  const mine = data.items.filter((p) => p.scope === "personal");
  const assignable = data.items.filter((p) => p.scope === "system" && !p.needs_review);
  const canManage = data.options.can_manage;
  const row = (p: QualityProfile) => (
    <ProfileRow key={p.id} profile={p} isPersonal={data.personal_profile_id === p.id} onOpen={() => setEditing({ profile: p })} onCopy={() => setCopying(p)} onDelete={() => setDeleting(p)} />
  );
  const group = (title: string, items: QualityProfile[], empty: string) => (
    <section className="grid gap-2" aria-label={title}>
      <h2 className="text-base font-semibold">{title}</h2>
      {items.length ? <ul className="divide-y rounded-2xl border bg-card">{items.map(row)}</ul> : <p className="text-sm text-muted-foreground">{empty}</p>}
    </section>
  );
  return (
    <div className="grid min-w-0 gap-6" data-testid="quality-profiles-page">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="grid max-w-2xl gap-1">
          <h2 className="text-lg font-semibold">Quality profiles</h2>
          <p className="text-sm text-muted-foreground text-pretty">
            A profile ranks files in tiers, best first, and says what’s good enough. It judges what you have; it never downloads, replaces or deletes anything by itself.
            {canManage ? " Profiles for everyone can be assigned to the server, library folders, genres, artists, albums and recordings." : " Quality managers assign the profiles everyone shares."}
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          <Button variant="outline" onClick={() => setImporting(true)} data-testid="quality-profile-import">
            <FileUp aria-hidden /> Import
          </Button>
          <Button onClick={() => setEditing({ profile: null })} data-testid="quality-profile-new">
            <Plus aria-hidden /> New profile
          </Button>
        </div>
      </div>
      <PersonalChoice data={data} />
      {group("Official", officials, "No official profiles.")}
      {group("For everyone", shared, canManage ? "None yet. Copy an official profile for everyone, or create one." : "None yet.")}
      {mine.length === 0 ? (
        <section className="grid gap-2" aria-label="Yours">
          <h2 className="text-base font-semibold">Yours</h2>
          <EmptyState icon={SlidersHorizontal} title="No profiles of your own" description="Copy an official profile or create one to judge quality your way." className="py-6" />
        </section>
      ) : (
        group("Yours", mine, "")
      )}
      <Assignments profiles={assignable} canManage={canManage} />
      <ProfileEditorDialog
        target={editing}
        onClose={() => setEditing(null)}
        defaults={data.default_settings}
        options={data.options}
        onCopy={(p) => {
          setEditing(null);
          setCopying(p);
        }}
      />
      <CopyDialog
        profile={copying}
        canManage={canManage}
        onClose={() => setCopying(null)}
        onCopied={(copy) => {
          setCopying(null);
          setEditing({ profile: copy });
        }}
      />
      <ImportDialog open={importing} onOpenChange={setImporting} />
      <ConfirmDialog
        open={deleting !== null}
        onOpenChange={(o) => !o && setDeleting(null)}
        title={`Delete “${deleting?.name ?? "this profile"}”?`}
        description={
          <>
            {deleting && deleting.used_by > 0
              ? `It’s assigned ${deleting.used_by} time${deleting.used_by === 1 ? "" : "s"}; those assignments are removed and the next level applies. No audio is touched.`
              : "No audio is touched."}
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
