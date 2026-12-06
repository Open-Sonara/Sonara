"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, CheckCircle2, ExternalLink } from "lucide-react";
import { useEffect, useId, useRef, useState, type FormEvent, type ReactNode } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { serviceKeysApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { ServiceKeyField, ServiceKeyService } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import {
  changedKeys,
  isEditable,
  isSavedSecret,
  keyFieldErrors,
  listNames,
  lowerFirst,
  savedKeysText,
  serviceKeysAnchor,
  serviceKeysStatus,
  type KeyDraft,
} from "@/lib/integrations/service-keys";
import type { FieldErrors } from "@/lib/utils/validation";

/** Answers that change with the keys: services and what they can do, recognition, Last.fm and MusicBrainz, Discover. */
const DEPENDENT_QUERIES: readonly (readonly string[])[] = [
  ["integrations", "providers"],
  queryKeys.tidalStatus,
  queryKeys.recognitionSummary,
  queryKeys.enrichmentOverview,
  queryKeys.acquisitionStatus,
  ["discover", "sources"],
  ["discover", "external"],
];

function useRefreshDependents() {
  const queryClient = useQueryClient();
  return () => {
    // The integrations list itself, not Spotify's or TIDAL's playlists under the same prefix.
    void queryClient.invalidateQueries({ queryKey: queryKeys.integrations, exact: true });
    for (const queryKey of DEPENDENT_QUERIES) void queryClient.invalidateQueries({ queryKey });
  };
}

/** Scrolls to the element the address's #hash names once `ready`, for sections that load after the page does. */
export function useHashScroll(ready: boolean) {
  const done = useRef(false);
  useEffect(() => {
    if (!ready || done.current) return;
    let id = "";
    try {
      id = decodeURIComponent(window.location.hash.slice(1));
    } catch {
      // A malformed hash names nothing.
    }
    if (!id) {
      done.current = true;
      return;
    }
    // After this render's layout; marked done only once it ran (an effect can be cleaned up and run again).
    const frame = window.requestAnimationFrame(() => {
      done.current = true;
      document.getElementById(id)?.scrollIntoView({ block: "start" });
    });
    return () => window.cancelAnimationFrame(frame);
  }, [ready]);
}

function KeyWarning({ children }: { children: ReactNode }) {
  return (
    <span className="flex items-start gap-1.5 text-foreground">
      <AlertTriangle className="mt-0.5 size-3.5 shrink-0 text-warning" aria-hidden />
      <span className="min-w-0">{children}</span>
    </span>
  );
}

function FieldError({ id, children }: { id?: string; children: ReactNode }) {
  return (
    <p id={id} className="text-[0.8rem] text-destructive" role="alert">
      {children}
    </p>
  );
}

interface KeyFieldProps {
  service: ServiceKeyService;
  field: ServiceKeyField;
  value: string;
  replacing: boolean;
  error: string | undefined;
  busy: boolean;
  onChange: (value: string) => void;
  onReplace: () => void;
  onCancel: () => void;
  onRemove: () => void;
}

/** One key: read-only when the server's environment sets it, "Saved" for a saved secret, otherwise an input. */
function KeyField({ service, field, value, replacing, error, busy, onChange, onReplace, onCancel, onRemove }: KeyFieldProps) {
  const labelId = useId();
  const errorId = useId();
  const inputRef = useRef<HTMLInputElement>(null);
  const replaceRef = useRef<HTMLButtonElement>(null);
  const wasReplacing = useRef(replacing);
  // Replace moves focus to the new input; Cancel (or saving) back to Replace.
  useEffect(() => {
    if (wasReplacing.current === replacing) return;
    wasReplacing.current = replacing;
    (replacing ? inputRef.current : replaceRef.current)?.focus();
  }, [replacing]);
  // Read out with the buttons' visible words: "Replace AudD API token".
  const spoken = `${service.name} ${lowerFirst(field.label)}`;

  if (field.source === "environment") {
    return (
      <div role="group" aria-labelledby={labelId} className="grid min-w-0 content-start gap-1" data-testid={`service-key-${field.name}`}>
        <p id={labelId} className="text-sm font-medium">
          {field.label}
        </p>
        {!field.secret && field.value && <p className="font-mono text-sm break-all">{field.value}</p>}
        <p className="text-xs text-muted-foreground [overflow-wrap:anywhere]" data-testid="service-key-environment">
          Set by <code className="font-mono">{field.env}</code> in the server’s environment
        </p>
        {error && <FieldError>{error}</FieldError>}
      </div>
    );
  }

  if (isSavedSecret(field) && !replacing) {
    return (
      <div role="group" aria-labelledby={labelId} aria-describedby={error ? errorId : undefined} className="grid min-w-0 content-start gap-1.5" data-testid={`service-key-${field.name}`}>
        <p id={labelId} className="text-sm font-medium">
          {field.label}
        </p>
        <div className="flex min-w-0 flex-wrap items-center gap-2">
          <span className="inline-flex items-center gap-1.5 text-sm" data-testid="service-key-saved">
            <CheckCircle2 className="size-4 text-success" aria-hidden /> Saved
          </span>
          <Button ref={replaceRef} type="button" size="sm" variant="outline" disabled={busy} onClick={onReplace}>
            Replace{" "}<span className="sr-only">{spoken}</span>
          </Button>
          <Button type="button" size="sm" variant="ghost" disabled={busy} onClick={onRemove}>
            Remove{" "}<span className="sr-only">{spoken}</span>
          </Button>
        </div>
        {error && <FieldError id={errorId}>{error}</FieldError>}
      </div>
    );
  }

  const hint =
    field.error || field.hint ? (
      <span className="grid gap-0.5">
        {field.error && <KeyWarning>{field.error}</KeyWarning>}
        {field.hint && <span>{field.hint}</span>}
      </span>
    ) : undefined;
  return (
    <div className="grid min-w-0 content-start" data-testid={`service-key-${field.name}`}>
      <FormField label={field.label} optional={!field.required} error={error} hint={hint}>
        {(control) => (
          <div className="flex min-w-0 items-center gap-2">
            <Input
              {...control}
              ref={inputRef}
              type={field.secret ? "password" : "text"}
              className="font-mono"
              value={value}
              onChange={(e) => onChange(e.target.value)}
              placeholder={field.placeholder ?? undefined}
              maxLength={field.max_length}
              // A browser's saved password must never be filled into a key field (and then saved as the key).
              autoComplete={field.secret ? "new-password" : "off"}
              data-1p-ignore
              data-lpignore="true"
              autoCapitalize="none"
              autoCorrect="off"
              spellCheck={false}
            />
            {replacing && (
              <Button type="button" size="sm" variant="ghost" onClick={onCancel}>
                Cancel{" "}<span className="sr-only">replacing the {spoken}</span>
              </Button>
            )}
          </div>
        )}
      </FormField>
    </div>
  );
}

/** The record without the given names. */
function without<T>(record: Record<string, T>, names: string[]): Record<string, T> {
  return Object.fromEntries(Object.entries(record).filter(([name]) => !names.includes(name)));
}

function ServiceKeyBlock({ service, linkable, bare }: { service: ServiceKeyService; linkable: boolean; bare: boolean }) {
  const titleId = useId();
  const queryClient = useQueryClient();
  const refresh = useRefreshDependents();
  const [draft, setDraft] = useState<KeyDraft>({});
  const [replacing, setReplacing] = useState<string[]>([]);
  const [errors, setErrors] = useState<FieldErrors>({});
  // The secret to remove, kept while the confirmation closes so its title doesn't change.
  const [removing, setRemoving] = useState<ServiceKeyField | null>(null);
  const [confirming, setConfirming] = useState(false);
  const save = useMutation({ mutationFn: (values: Record<string, string | null>) => serviceKeysApi.save(values) });
  const changes = changedKeys(service, draft);
  const dirty = Object.keys(changes).length > 0;
  const status = serviceKeysStatus(service);
  const editable = service.fields.filter(isEditable);

  /** Sends some keys; resolves false when the server refused (the reasons are on the fields, or in a toast). */
  const send = async (values: Record<string, string | null>): Promise<boolean> => {
    try {
      const saved = await save.mutateAsync(values);
      queryClient.setQueryData(queryKeys.serviceKeys, saved);
      refresh();
      const sent = Object.keys(values);
      setDraft((d) => without(d, sent));
      setReplacing((r) => r.filter((name) => !sent.includes(name)));
      setErrors({});
      toast.success(savedKeysText(service, values));
      return true;
    } catch (error) {
      const fields = isApiError(error) ? keyFieldErrors(error.fieldErrors) : {};
      if (Object.keys(fields).length > 0) {
        setErrors(fields);
        // Not the server's message: it repeats the field errors shown next to the fields.
        toast.error("Check the highlighted fields.");
      } else {
        toast.error(errorMessage(error, `Couldn’t save the ${service.name} keys.`));
      }
      return false;
    }
  };

  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (dirty && !save.isPending) void send(changes);
  };

  const setField = (name: string, value: string) => {
    setDraft((d) => ({ ...d, [name]: value }));
    if (errors[name]) setErrors((e) => without(e, [name]));
  };

  const form = (
    <form noValidate onSubmit={submit} className="grid min-w-0 gap-3">
      <div className="grid min-w-0 gap-3 sm:grid-cols-2">
        {service.fields.map((field) => (
          <KeyField
            key={field.name}
            service={service}
            field={field}
            value={draft[field.name] ?? (field.secret ? "" : (field.value ?? ""))}
            replacing={replacing.includes(field.name)}
            error={errors[field.name]}
            busy={save.isPending}
            onChange={(value) => setField(field.name, value)}
            onReplace={() => setReplacing((r) => [...r, field.name])}
            onCancel={() => {
              setReplacing((r) => r.filter((name) => name !== field.name));
              setDraft((d) => without(d, [field.name]));
              setErrors((e) => without(e, [field.name]));
            }}
            onRemove={() => {
              setRemoving(field);
              setConfirming(true);
            }}
          />
        ))}
      </div>
      {editable.length > 0 && (
        <div className="flex min-w-0 flex-wrap items-end justify-between gap-x-4 gap-y-2">
          <p className="min-w-0 flex-1 basis-48 text-xs text-muted-foreground [overflow-wrap:anywhere]">
            Or set <span className="font-mono">{listNames(editable.map((f) => f.env))}</span> on the server.
          </p>
          <Button type="submit" size="sm" disabled={!dirty || save.isPending}>
            {save.isPending ? (
              "Saving…"
            ) : (
              <>
                Save{" "}<span className="sr-only">{service.name} keys</span>
              </>
            )}
          </Button>
        </div>
      )}
    </form>
  );
  const confirm = (
    <ConfirmDialog
      open={confirming}
      onOpenChange={setConfirming}
      title={removing ? `Remove the ${service.name} ${lowerFirst(removing.label)}?` : ""}
      description="Sonara keeps no copy of it, so it has to be entered again before it can be used."
      confirmLabel="Remove"
      destructive
      onConfirm={async () => {
        if (!removing) return;
        if (!(await send({ [removing.name]: null }))) throw new Error("not removed");
      }}
    />
  );

  // Said even where the page already names the service (bare): it's about the service, not its description.
  const notice = service.notice ? (
    <p className="text-xs text-pretty" data-testid="service-key-notice">
      <KeyWarning>{service.notice}</KeyWarning>
    </p>
  ) : null;

  if (bare) {
    return (
      <div className="grid min-w-0 gap-3" data-testid={serviceKeysAnchor(service.id)}>
        {notice}
        {form}
        {confirm}
      </div>
    );
  }
  return (
    <section
      id={linkable ? serviceKeysAnchor(service.id) : undefined}
      aria-labelledby={titleId}
      className="grid min-w-0 scroll-mt-20 gap-3 rounded-xl border bg-background/40 p-4"
      data-testid={serviceKeysAnchor(service.id)}
    >
      <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1">
        <h3 id={titleId} className="text-sm font-semibold">
          {service.name}
        </h3>
        <span data-testid="service-keys-status">
          <ToneBadge tone={status.tone}>{status.text}</ToneBadge>
        </span>
        {service.url && (
          <a
            href={service.url}
            target="_blank"
            rel="noopener noreferrer"
            className="ml-auto inline-flex min-h-6 items-center gap-1 rounded-sm text-xs font-medium text-brand-text underline-offset-4 outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring"
          >
            Get a key{" "}<span className="sr-only">for {service.name} (opens in a new tab)</span>
            <ExternalLink className="size-3" aria-hidden />
          </a>
        )}
      </div>
      <p className="text-xs text-muted-foreground text-pretty">{service.description}</p>
      {notice}
      {form}
      {confirm}
    </section>
  );
}

interface ServiceKeysProps {
  /** The services to show, in the server's order; all of them when left out. */
  ids?: readonly string[];
  exclude?: readonly string[];
  /** Gives each service the id `service-keys-<id>` for links (only where the page lists them once: Integrations). */
  linkable?: boolean;
  /** Only the fields and Save, without the service's name, status and description (the page already says them). */
  bare?: boolean;
}

function ServiceKeyList({ ids, exclude, linkable = false, bare = false }: ServiceKeysProps) {
  const keys = useQuery({ queryKey: queryKeys.serviceKeys, queryFn: serviceKeysApi.get });
  if (keys.isPending) return <Skeleton className="h-40" />;
  if (keys.isError) return <ErrorState error={keys.error} title="Couldn’t load the API keys" onRetry={() => void keys.refetch()} />;
  const services = keys.data.services.filter((s) => (!ids || ids.includes(s.id)) && !exclude?.includes(s.id));
  return (
    <div className="grid min-w-0 gap-3" data-testid="service-keys">
      {services.map((service) => (
        <ServiceKeyBlock key={service.id} service={service} linkable={linkable} bare={bare} />
      ))}
    </div>
  );
}

/**
 * The API keys of other services (`ids`, or every one but `exclude`), each with what it enables, where to get it and
 * its fields. Secrets are write-only: once saved they show as "Saved" with Replace and Remove. Keys the server's
 * environment sets are shown read-only. Administrators only (system.manage); renders nothing for anyone else.
 */
export function ServiceKeys(props: ServiceKeysProps) {
  const user = useCurrentUser();
  if (!hasPermission(user, "system.manage")) return null;
  return <ServiceKeyList {...props} />;
}
