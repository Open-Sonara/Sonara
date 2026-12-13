"use client";

/**
 * Sonara Time Machine (Phase 41), W3: Share for any Time Machine subject (a memory, an era, a comparison, a soundtrack
 * snapshot, On This Day, an artist journey, a historical Rewind). People on this server, or everyone with a role, get
 * a frozen copy they open in Time Machine, signed in; there is no public link. The dialog shows the server's preview,
 * which is exactly what is stored, and changes with the "Leave out" switches (all on by default). It lists who already
 * has it, with Stop sharing. "As an image" draws a card of the same preview on this device. `ShareButton` renders
 * nothing for demo guests or while the server's `allow_sharing` is off.
 */
import { useMutation, useQuery, useQueryClient, keepPreviousData } from "@tanstack/react-query";
import { Search, Share2, ShieldCheck, UserMinus, UserPlus, Users, X } from "lucide-react";
import { useId, useMemo, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { playlistsApi, rolesApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission, ROLE_LABELS, roleLabel } from "@/lib/auth/permissions";
import { formatInstantDay } from "@/lib/timemachine/format";
import {
  ALL_REDACTED,
  bytesText,
  isSharingOff,
  MAX_RECIPIENTS,
  recipientText,
  REDACTION_LABELS,
  type Redactions,
  type ShareRecipientInput,
  shareKeys,
  sharesApi,
  type ShareSubject,
  SUBJECT_REDACTIONS,
  subjectLabel,
  subjectRedactions,
} from "@/lib/timemachine/shares";
import { snapshotModel } from "@/lib/timemachine/snapshots";
import { personName } from "@/lib/playlists/sharing";
import { useDebouncedValue } from "@/lib/utils/use-debounced-value";
import { ImageCard } from "./image-card";
import { SnapshotView } from "./snapshot-view";
import { useTimeMachineSharing } from "./use-sharing";

interface Chosen {
  key: string;
  input: ShareRecipientInput;
  name: string;
  role: boolean;
}

function useRoleOptions() {
  const user = useCurrentUser();
  const canList = hasPermission(user, "users.manage");
  const roles = useQuery({ queryKey: ["roles"], queryFn: rolesApi.list, enabled: canList, staleTime: 5 * 60_000, retry: false });
  const list = roles.data ? roles.data.items.map((r) => ({ value: String(r.code), label: r.name || roleLabel(String(r.code)) })) : Object.entries(ROLE_LABELS).map(([value, label]) => ({ value, label }));
  return list.filter((r) => r.value !== "demo");
}

function PersonSearch({ taken, onAdd, disabled }: { taken: Set<string>; onAdd: (c: Chosen) => void; disabled: boolean }) {
  const user = useCurrentUser();
  const searchId = useId();
  const [query, setQuery] = useState("");
  const q = useDebouncedValue(query.trim(), 250);
  const people = useQuery({ queryKey: queryKeys.people(q), queryFn: ({ signal }) => playlistsApi.people(q, signal), enabled: q.length > 0, staleTime: 30_000 });
  const results = (people.data?.items ?? []).filter((p) => p.id !== user.id && !taken.has(`user:${p.id}`));
  return (
    <div className="grid gap-2">
      <Label htmlFor={searchId}>Add people</Label>
      <div className="relative">
        <Search className="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground" aria-hidden />
        <Input id={searchId} value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Name or username" className="pl-8" autoComplete="off" disabled={disabled} data-testid="timemachine-share-search" />
      </div>
      {q.length > 0 && (
        <ul className="grid gap-0.5" aria-label="People found">
          {people.isPending ? (
            <li className="px-1 text-sm text-muted-foreground">Searching…</li>
          ) : people.isError ? (
            <li className="px-1 text-sm text-destructive">{errorMessage(people.error, "Couldn’t search for people.")}</li>
          ) : results.length === 0 ? (
            <li className="px-1 text-sm text-muted-foreground">Nobody else matches.</li>
          ) : (
            results.map((p) => (
              <li key={p.id}>
                <button
                  type="button"
                  className="flex min-h-11 w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left text-sm outline-none hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring"
                  onClick={() => {
                    onAdd({ key: `user:${p.id}`, input: { user_id: p.id }, name: personName(p), role: false });
                    setQuery("");
                  }}
                  data-testid="timemachine-share-person"
                >
                  <UserPlus className="size-4 text-muted-foreground" aria-hidden />
                  <span className="truncate font-medium">{personName(p)}</span>
                  <span className="truncate text-xs text-muted-foreground">@{p.username}</span>
                </button>
              </li>
            ))
          )}
        </ul>
      )}
    </div>
  );
}

function RolePicker({ taken, onAdd, disabled }: { taken: Set<string>; onAdd: (c: Chosen) => void; disabled: boolean }) {
  const roles = useRoleOptions().filter((r) => !taken.has(`role:${r.value}`));
  const [role, setRole] = useState("");
  const chosen = roles.find((r) => r.value === role) ?? null;
  if (roles.length === 0) return null;
  return (
    <div className="grid gap-2">
      <p className="text-sm font-medium">Add everyone with a role</p>
      <div className="flex flex-wrap gap-2">
        <SelectField aria-label="Role" className="min-w-40 flex-1" value={chosen ? role : ""} onValueChange={setRole} options={roles} placeholder="Choose a role" disabled={disabled} />
        <Button
          type="button"
          variant="outline"
          disabled={!chosen || disabled}
          onClick={() => {
            if (!chosen) return;
            onAdd({ key: `role:${chosen.value}`, input: { role: chosen.value }, name: `Everyone with the role ${chosen.label}`, role: true });
            setRole("");
          }}
        >
          <Users aria-hidden /> Add
        </Button>
      </div>
    </div>
  );
}

function Redaction({ name, checked, onChange }: { name: keyof Redactions; checked: boolean; onChange: (v: boolean) => void }) {
  const id = useId();
  const words = REDACTION_LABELS[name];
  return (
    <div className="flex items-start gap-2">
      <Checkbox id={id} checked={checked} onCheckedChange={(v) => onChange(v === true)} className="mt-0.5" data-testid={`timemachine-redact-${name}`} />
      <Label htmlFor={id} className="grid gap-0.5 font-normal">
        <span className="text-sm font-medium">{words.label}</span>
        <span className="text-xs text-muted-foreground">{words.description}</span>
      </Label>
    </div>
  );
}

function ExistingShares({ subject }: { subject: ShareSubject }) {
  const queryClient = useQueryClient();
  const mine = useQuery({ queryKey: shareKeys.mine(subject), queryFn: () => sharesApi.list({ subject, active: true, limit: 100 }) });
  const revoke = useMutation({
    mutationFn: (id: string) => sharesApi.revoke(id),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: shareKeys.all });
      toast.success("Stopped sharing");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t stop sharing.")),
  });
  const items = mine.data?.items ?? [];
  if (mine.isPending || items.length === 0) return null;
  return (
    <section className="grid gap-2" aria-labelledby="timemachine-shared-with">
      <h3 id="timemachine-shared-with" className="text-sm font-semibold">
        Shared with
      </h3>
      <ul className="grid gap-1.5">
        {items.map((s) => {
          const who = recipientText(s.recipient, roleLabel);
          return (
            <li key={s.id} className="flex min-w-0 flex-wrap items-center gap-2 rounded-xl border bg-background/40 p-2 pl-3" data-testid="timemachine-share-row">
              {s.recipient.kind === "role" ? <Users className="size-4 shrink-0 text-muted-foreground" aria-hidden /> : <UserPlus className="size-4 shrink-0 text-muted-foreground" aria-hidden />}
              <span className="grid min-w-0 flex-1">
                <span className="truncate text-sm font-medium">{who}</span>
                <span className="text-xs text-muted-foreground">Since {formatInstantDay(s.created_at)} · a copy as it was then</span>
              </span>
              <Button type="button" variant="ghost" size="sm" onClick={() => revoke.mutate(s.id)} disabled={revoke.isPending} aria-label={`Stop sharing with ${who}`} data-testid="timemachine-share-revoke">
                <UserMinus aria-hidden /> Stop sharing
              </Button>
            </li>
          );
        })}
      </ul>
    </section>
  );
}

export interface ShareDialogProps {
  subject: ShareSubject;
  /** What is shared, for the dialog's title ("Summer in Lisbon"). */
  name: string;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}

export function ShareDialog({ subject, name, open, onOpenChange }: ShareDialogProps) {
  const queryClient = useQueryClient();
  const canSearch = hasPermission(useCurrentUser(), "playlists.create");
  const [chosen, setChosen] = useState<Chosen[]>([]);
  const [switches, setSwitches] = useState<Redactions>(ALL_REDACTED);
  const [title, setTitle] = useState("");
  const debouncedTitle = useDebouncedValue(title.trim(), 400);
  const redactions = useMemo(() => subjectRedactions(subject.kind, switches), [subject.kind, switches]);
  const preview = useQuery({
    queryKey: shareKeys.preview(subject, redactions, debouncedTitle),
    queryFn: () => sharesApi.preview(subject, redactions, debouncedTitle || null),
    enabled: open,
    placeholderData: keepPreviousData,
    retry: false,
  });
  const model = useMemo(() => (preview.data ? snapshotModel(preview.data.snapshot, preview.data.title) : null), [preview.data]);
  const taken = new Set(chosen.map((c) => c.key));
  const full = chosen.length >= MAX_RECIPIENTS;
  const add = (c: Chosen) => setChosen((list) => (list.some((x) => x.key === c.key) || list.length >= MAX_RECIPIENTS ? list : [...list, c]));
  const share = useMutation({
    mutationFn: () => sharesApi.create(subject, redactions, chosen.map((c) => c.input), debouncedTitle || null),
    onSuccess: (made) => {
      void queryClient.invalidateQueries({ queryKey: shareKeys.all });
      toast.success(made.items.length === 1 ? `Shared with ${chosen[0]?.name ?? "1 recipient"}` : `Shared with ${made.items.length} recipients`);
      setChosen([]);
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t share it.")),
  });
  const relevant = SUBJECT_REDACTIONS[subject.kind];

  return (
    <Dialog open={open} onOpenChange={(next) => !share.isPending && onOpenChange(next)}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-2xl" data-testid="timemachine-share-dialog">
        <DialogHeader>
          <DialogTitle>Share “{name}”</DialogTitle>
          <DialogDescription>{subjectLabel(subject.kind)}. People you choose on this server open a copy in Time Machine, signed in. There’s no public link.</DialogDescription>
        </DialogHeader>
        <p className="flex items-start gap-2 rounded-xl border bg-muted/40 p-3 text-sm text-pretty">
          <ShieldCheck className="mt-0.5 size-4 shrink-0 text-muted-foreground" aria-hidden />
          <span>They get it as it is now; later changes aren’t shared. Their own access rules still apply, so music they can’t open shows without its name. You can stop sharing at any time.</span>
        </p>
        <fieldset className="grid gap-3">
          <legend className="mb-1 text-sm font-semibold">Leave out</legend>
          <div className="grid gap-3 sm:grid-cols-2">
            {relevant.map((r) => (
              <Redaction key={r} name={r} checked={switches[r]} onChange={(v) => setSwitches((s) => ({ ...s, [r]: v }))} />
            ))}
          </div>
        </fieldset>
        <FormField label="Title they see" optional hint={preview.data ? `Without one: “${preview.data.title}”.` : undefined}>
          {(control) => <Input {...control} value={title} maxLength={200} onChange={(e) => setTitle(e.target.value)} autoComplete="off" />}
        </FormField>
        <Tabs defaultValue="people" className="min-w-0">
          <TabsList className="w-full sm:w-fit">
            <TabsTrigger value="people" className="min-h-8 px-3">
              With people
            </TabsTrigger>
            <TabsTrigger value="image" className="min-h-8 px-3" data-testid="timemachine-share-image-tab">
              As an image
            </TabsTrigger>
          </TabsList>
          <TabsContent value="people" className="grid min-w-0 gap-4 pt-2">
            <div className="grid gap-4">
              {canSearch && <PersonSearch taken={taken} onAdd={add} disabled={full} />}
              <RolePicker taken={taken} onAdd={add} disabled={full} />
              {chosen.length > 0 && (
                <ul className="flex flex-wrap gap-1.5" aria-label="Will be shared with">
                  {chosen.map((c) => (
                    <li key={c.key} className="inline-flex items-center gap-1 rounded-full border bg-background py-0.5 pr-0.5 pl-2.5 text-sm">
                      {c.name}
                      <Button type="button" variant="ghost" size="icon-xs" className="rounded-full" aria-label={`Remove ${c.name}`} onClick={() => setChosen((list) => list.filter((x) => x.key !== c.key))}>
                        <X aria-hidden />
                      </Button>
                    </li>
                  ))}
                </ul>
              )}
              {full && <p className="text-xs text-muted-foreground">At most {MAX_RECIPIENTS} at once.</p>}
            </div>
            <section className="grid min-w-0 gap-2" aria-labelledby="timemachine-share-preview">
              <div className="flex flex-wrap items-baseline justify-between gap-2">
                <h3 id="timemachine-share-preview" className="text-sm font-semibold">
                  What they’ll see
                </h3>
                {preview.data && <span className="text-xs text-muted-foreground">{bytesText(preview.data.bytes)}</span>}
              </div>
              <div className="rounded-2xl border bg-card p-4" aria-busy={preview.isFetching || undefined} data-testid="timemachine-share-preview">
                {preview.isPending ? (
                  <Skeleton className="h-40" />
                ) : preview.isError ? (
                  <ErrorState
                    error={preview.error}
                    title={isSharingOff(preview.error) ? "Sharing is turned off on this server" : "Couldn’t make the preview"}
                    onRetry={isSharingOff(preview.error) ? undefined : () => void preview.refetch()}
                  />
                ) : (
                  <SnapshotView snapshot={preview.data.snapshot} title={preview.data.title} owner={null} level={4} />
                )}
              </div>
            </section>
            <ExistingShares subject={subject} />
          </TabsContent>
          <TabsContent value="image" className="pt-2">
            {model ? <ImageCard model={model} /> : preview.isError ? <p className="text-sm text-muted-foreground">The image is made from the preview, which isn’t available.</p> : <Skeleton className="h-60" />}
          </TabsContent>
        </Tabs>
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)} disabled={share.isPending}>
            Close
          </Button>
          <Button onClick={() => share.mutate()} disabled={chosen.length === 0 || share.isPending || !preview.data || preview.isError || preview.isPlaceholderData || title.trim() !== debouncedTitle} data-testid="timemachine-share-submit">
            <Share2 aria-hidden /> {share.isPending ? "Sharing…" : chosen.length > 1 ? `Share with ${chosen.length}` : "Share"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/** Share for a Time Machine subject; nothing for demo guests or while sharing is off on this server. */
export function ShareButton({ subject, name, variant = "outline", size = "default" }: { subject: ShareSubject; name: string; variant?: "outline" | "ghost" | "default"; size?: "default" | "sm" }) {
  const sharing = useTimeMachineSharing();
  const [open, setOpen] = useState(false);
  if (!sharing.available) return null;
  return (
    <>
      <Button variant={variant} size={size} onClick={() => setOpen(true)} data-testid="timemachine-share">
        <Share2 aria-hidden /> Share
      </Button>
      {open && <ShareDialog subject={subject} name={name} open={open} onOpenChange={setOpen} />}
    </>
  );
}
