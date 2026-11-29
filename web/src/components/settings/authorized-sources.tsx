"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Plus, ShieldCheck, Trash2, TriangleAlert } from "lucide-react";
import { useState, type FormEvent } from "react";
import { toast } from "sonner";
import { FormAlert } from "@/components/auth/form-alert";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { Textarea } from "@/components/ui/textarea";
import { ACQUISITION_PROVIDERS, acquisitionProvider, defaultScope, scopeLabel, sourceDetail, sourceTitle } from "@/lib/acquisition/sources";
import { acquisitionApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { AcquisitionProvider, AuthorizedSource, SourceScope } from "@/lib/api/types";
import { formatRelativeTime } from "@/lib/utils/format";
import { SettingsSection } from "./settings-section";

function AuthorizeForm({ onDone }: { onDone: () => void }) {
  const queryClient = useQueryClient();
  const status = useQuery({ queryKey: queryKeys.acquisitionStatus, queryFn: acquisitionApi.status, staleTime: 30_000 });
  const [providerId, setProviderId] = useState<AcquisitionProvider>("youtube");
  const [scope, setScope] = useState<SourceScope>("playlist");
  const [url, setUrl] = useState("");
  const [label, setLabel] = useState("");
  const [notes, setNotes] = useState("");
  const [confirmAll, setConfirmAll] = useState(false);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const provider = acquisitionProvider(providerId);
  const current = provider.scopes.find((s) => s.value === scope) ?? provider.scopes[0];
  const wide = current.value === "provider";
  // A service that isn't set up (no client ID) can be authorized, but nothing downloads from it until it is.
  const health = status.data?.providers.find((p) => p.provider === providerId);
  const notReady = health?.available === false;
  const create = useMutation({
    mutationFn: () =>
      acquisitionApi.createSource({
        scope_type: current.value,
        url: wide ? undefined : url.trim(),
        provider: wide ? providerId : undefined,
        label: label.trim() || undefined,
        notes: notes.trim() || undefined,
        confirm_all: wide ? confirmAll : undefined,
      }),
    onSuccess: (source) => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.acquisitionSources });
      toast.success(`Authorized ${sourceTitle(source)}`);
      onDone();
    },
    onError: (err) => setErrors(isApiError(err) && Object.keys(err.fields).length ? err.fieldErrors : { form: errorMessage(err) }),
  });

  return (
    <form
      noValidate
      className="grid gap-4"
      onSubmit={(e: FormEvent) => {
        e.preventDefault();
        const next: Record<string, string> = {};
        if (!wide && !/^https?:\/\//i.test(url.trim())) next.url = provider.linkError;
        if (wide && !confirmAll) next.confirm_all = `Confirm that you want to authorize everything from ${provider.everythingFrom}.`;
        setErrors(next);
        if (Object.keys(next).length === 0) create.mutate();
      }}
    >
      <DialogHeader>
        <DialogTitle>Authorize a source</DialogTitle>
        <DialogDescription>Only authorize content you have the rights to keep. Sonara never downloads protected, private or members-only media.</DialogDescription>
      </DialogHeader>
      <FormAlert>{errors.form}</FormAlert>
      <FormField label="Service" hint={provider.note}>
        {(control) => (
          <SelectField
            {...control}
            className="max-w-xs"
            value={providerId}
            onValueChange={(v: AcquisitionProvider) => {
              setProviderId(v);
              setScope(defaultScope(v));
              setConfirmAll(false);
              setErrors({});
            }}
            options={ACQUISITION_PROVIDERS.map((p) => ({ value: p.id, label: p.name }))}
          />
        )}
      </FormField>
      {notReady && (
        <p className="rounded-xl border border-warning/40 bg-warning/10 p-3 text-sm text-pretty" role="note" data-testid="source-provider-unavailable">
          {health?.reason ? `${health.reason.replace(/\.$/, "")}.` : `${provider.name} isn’t available on this server.`} Nothing downloads from it until then; a grant you add now applies once it is.
        </p>
      )}
      <RadioGroup
        value={current.value}
        onValueChange={(v) => {
          setScope(v as SourceScope);
          setErrors({});
        }}
        className="grid gap-2 sm:grid-cols-2"
        aria-label="What to authorize"
      >
        {provider.scopes.map((s) => (
          <Label
            key={s.value}
            htmlFor={`scope-${s.value}`}
            className="flex cursor-pointer items-start gap-3 rounded-xl border p-3 font-normal has-[[data-state=checked]]:border-brand has-[[data-state=checked]]:bg-brand/5"
          >
            <RadioGroupItem id={`scope-${s.value}`} value={s.value} className="mt-0.5" />
            <span className="grid gap-0.5">
              <span className="text-sm font-medium">{s.title}</span>
              <span className="text-xs text-muted-foreground">{s.description}</span>
            </span>
          </Label>
        ))}
      </RadioGroup>
      {!wide ? (
        <FormField label="Link" error={errors.url}>
          {(control) => <Input {...control} value={url} onChange={(e) => setUrl(e.target.value)} placeholder={current.placeholder} inputMode="url" />}
        </FormField>
      ) : (
        <div className="grid gap-3 rounded-xl border border-warning/40 bg-warning/10 p-3 text-sm">
          <p className="flex items-start gap-2">
            <TriangleAlert className="mt-0.5 size-4 shrink-0 text-warning" aria-hidden />
            {provider.providerWarning}
          </p>
          <div className="flex items-start gap-2">
            <Checkbox id="confirm-all" checked={confirmAll} onCheckedChange={(v) => setConfirmAll(v === true)} aria-describedby={errors.confirm_all ? "confirm-all-error" : undefined} />
            <Label htmlFor="confirm-all" className="text-sm font-normal">
              I understand, and confirm that everything from {provider.everythingFrom} may be acquired.
            </Label>
          </div>
          {errors.confirm_all && (
            <p id="confirm-all-error" role="alert" className="text-[0.8rem] text-destructive">
              {errors.confirm_all}
            </p>
          )}
        </div>
      )}
      <FormField label="Label" optional hint="How this source appears in the list.">
        {(control) => <Input {...control} value={label} onChange={(e) => setLabel(e.target.value)} />}
      </FormField>
      <FormField label="Notes" optional hint="For example, why this source is allowed.">
        {(control) => <Textarea {...control} value={notes} onChange={(e) => setNotes(e.target.value)} className="min-h-16" />}
      </FormField>
      <DialogFooter>
        <Button type="button" variant="outline" onClick={onDone}>
          Cancel
        </Button>
        <Button type="submit" disabled={create.isPending}>
          {create.isPending ? "Authorizing…" : "Authorize"}
        </Button>
      </DialogFooter>
    </form>
  );
}

export function AuthorizedSources() {
  const queryClient = useQueryClient();
  const sources = useQuery({ queryKey: queryKeys.acquisitionSources, queryFn: acquisitionApi.sources });
  const [adding, setAdding] = useState(false);
  const [revoking, setRevoking] = useState<AuthorizedSource | null>(null);

  const revoke = async (source: AuthorizedSource) => {
    try {
      await acquisitionApi.revokeSource(source.id);
      void queryClient.invalidateQueries({ queryKey: queryKeys.acquisitionSources });
      toast.success("Authorization revoked");
    } catch (error) {
      toast.error(errorMessage(error, "Couldn’t revoke the authorization."));
      throw error;
    }
  };

  return (
    <SettingsSection
      title="Authorized sources"
      description="Downloads are only possible from these, except for administrators while “Administrators can download from any source” is on (Rules, above). A playlist grant covers every video in it; a channel, artist, item or feed grant covers everything it holds."
      footer={
        <Button onClick={() => setAdding(true)}>
          <Plus aria-hidden /> Authorize a source
        </Button>
      }
    >
      {sources.isPending ? (
        <ListSkeleton rows={2} />
      ) : sources.isError ? (
        <ErrorState error={sources.error} title="Couldn’t load authorized sources" onRetry={() => void sources.refetch()} />
      ) : sources.data.items.length === 0 ? (
        <EmptyState icon={ShieldCheck} title="Nothing is authorized yet" description="Until you authorize a source, download requests are refused (administrators can still download while “Administrators can download from any source” is on)." />
      ) : (
        <ul className="divide-y rounded-xl border" aria-label="Authorized sources">
          {sources.data.items.map((source) => {
            const title = sourceTitle(source);
            return (
              <li key={source.id} className="flex min-w-0 items-start gap-3 p-3" data-testid="authorized-source">
                <div className="grid min-w-0 flex-1 gap-0.5">
                  <div className="flex min-w-0 flex-wrap items-center gap-2">
                    <span className="truncate text-sm font-medium">{title}</span>
                    <span className="rounded-full border px-2 py-0.5 text-xs text-muted-foreground">{scopeLabel(source.provider, source.scope_type)}</span>
                  </div>
                  <p className="truncate text-xs text-muted-foreground">
                    {sourceDetail(source)} · added {formatRelativeTime(source.created_at)}
                  </p>
                  {source.notes && <p className="text-xs text-muted-foreground">{source.notes}</p>}
                </div>
                <Button size="sm" variant="ghost" onClick={() => setRevoking(source)} aria-label={`Revoke ${title}`}>
                  <Trash2 aria-hidden /> Revoke
                </Button>
              </li>
            );
          })}
        </ul>
      )}
      <Dialog open={adding} onOpenChange={setAdding}>
        <DialogContent className="max-h-[92dvh] overflow-y-auto sm:max-w-lg">{adding && <AuthorizeForm onDone={() => setAdding(false)} />}</DialogContent>
      </Dialog>
      <ConfirmDialog
        open={Boolean(revoking)}
        onOpenChange={(open) => !open && setRevoking(null)}
        title="Revoke this authorization?"
        description="New download requests from this source will be refused. Music already in your library stays."
        confirmLabel="Revoke"
        destructive
        onConfirm={() => (revoking ? revoke(revoking) : undefined)}
      />
    </SettingsSection>
  );
}
