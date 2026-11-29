"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { BookOpen, Code2, KeyRound, LayoutTemplate, Pencil, Plus, Trash2 } from "lucide-react";
import Link from "next/link";
import { useEffect, useState, type FormEvent } from "react";
import { toast } from "sonner";
import { DemoAware } from "@/components/demo/demo-reason";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { CopyButton } from "@/components/ui/copy-button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { NumberInput, SelectField } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import { developerApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import type { ApiKey, Widget, WidgetOptions } from "@/lib/api/types";
import { keyState, parseDomains, scopeLabel, SCOPES, widgetCodes, widgetSize } from "@/lib/developer/developer";
import { cn } from "@/lib/utils";
import { formatDateTime, formatRelativeTime } from "@/lib/utils/format";
import { PageIntro, SettingsSection } from "./settings-section";
import { EventWebhooksSection } from "./event-webhooks";

const KEYS = ["me", "api-keys"] as const;
const WIDGETS = ["me", "widgets"] as const;

// --- API keys -----------------------------------------------------------------------------------------------------

function CreateKeyDialog({ onClose }: { onClose: () => void }) {
  const queryClient = useQueryClient();
  const [name, setName] = useState("");
  const [scopes, setScopes] = useState<string[]>(["playback:read"]);
  const [days, setDays] = useState<number>(Number.NaN);
  const [token, setToken] = useState<string | null>(null);
  const daysError = Number.isNaN(days) ? null : !Number.isInteger(days) || days < 1 || days > 3650 ? "Use 1–3,650 days, or leave it empty." : null;
  const create = useMutation({
    mutationFn: () => developerApi.createKey({ name: name.trim(), scopes, expires_in_days: Number.isNaN(days) ? undefined : days }),
    onSuccess: (key) => {
      setToken(key.token);
      void queryClient.invalidateQueries({ queryKey: KEYS });
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t create the key.")),
  });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (name.trim() && scopes.length > 0 && !daysError) create.mutate();
  };
  return (
    <Dialog open onOpenChange={(o) => !o && !create.isPending && onClose()}>
      <DialogContent className="max-h-[92dvh] overflow-y-auto sm:max-w-lg" data-testid="create-key-dialog">
        {token ? (
          <>
            <DialogHeader>
              <DialogTitle>Copy your new key</DialogTitle>
              <DialogDescription>This is the only time it’s shown. Sonara stores only a hash, so you won’t see it again; if you lose it, revoke it and make a new one.</DialogDescription>
            </DialogHeader>
            <code className="block rounded-lg border bg-background/60 px-3 py-2 font-mono text-sm break-all" data-testid="new-key-token">
              {token}
            </code>
            <DialogFooter>
              <CopyButton value={token} label="Copy key" />
              <Button type="button" onClick={onClose}>
                Done
              </Button>
            </DialogFooter>
          </>
        ) : (
          <form onSubmit={submit} noValidate className="grid gap-4">
            <DialogHeader>
              <DialogTitle>New API key</DialogTitle>
              <DialogDescription>It acts as you, limited to the scopes you choose. It can never manage your account, keys, widgets, privacy or server settings.</DialogDescription>
            </DialogHeader>
            <FormField label="Name" hint="So you can tell your keys apart, e.g. “Home Assistant”.">
              {(control) => <Input {...control} value={name} onChange={(e) => setName(e.target.value)} maxLength={100} />}
            </FormField>
            <fieldset className="grid gap-2">
              <legend className="mb-1 text-sm font-medium">Scopes</legend>
              {SCOPES.map((s) => (
                <div key={s.value} className="flex items-start gap-2">
                  <Checkbox
                    id={`scope-${s.value}`}
                    checked={scopes.includes(s.value)}
                    onCheckedChange={(v) => setScopes((cur) => (v === true ? [...cur, s.value] : cur.filter((x) => x !== s.value)))}
                    className="mt-0.5"
                  />
                  <Label htmlFor={`scope-${s.value}`} className="grid gap-0.5 font-normal">
                    <span className="text-sm font-medium">
                      {s.label} <code className="font-mono text-xs text-muted-foreground">{s.value}</code>
                    </span>
                    <span className="text-xs text-muted-foreground">{s.description}</span>
                  </Label>
                </div>
              ))}
              {scopes.length === 0 && <p className="text-sm text-destructive">Choose at least one scope.</p>}
            </fieldset>
            <FormField label="Expires after" error={daysError} hint="Leave empty for a key that doesn’t expire." optional>
              {(control) => <NumberInput {...control} className="max-w-40" value={days} onValueChange={setDays} suffix="days" />}
            </FormField>
            <DialogFooter>
              <Button type="button" variant="outline" onClick={onClose} disabled={create.isPending}>
                Cancel
              </Button>
              <Button type="submit" disabled={create.isPending || !name.trim() || scopes.length === 0 || Boolean(daysError)}>
                {create.isPending ? "Creating…" : "Create key"}
              </Button>
            </DialogFooter>
          </form>
        )}
      </DialogContent>
    </Dialog>
  );
}

function KeyRow({ apiKey, onRevoke }: { apiKey: ApiKey; onRevoke: () => void }) {
  const state = keyState(apiKey);
  return (
    <li className={cn("grid min-w-0 gap-1.5 rounded-xl border p-3", state !== "active" && "border-dashed")} data-testid="api-key">
      <div className="flex min-w-0 flex-wrap items-center gap-2">
        <span className="font-medium">{apiKey.name}</span>
        <code className="font-mono text-xs text-muted-foreground">{apiKey.prefix}…</code>
        {state !== "active" && <span className="rounded-full border px-2 py-px text-[0.7rem]">{state === "revoked" ? "Revoked" : "Expired"}</span>}
        {state === "active" && (
          <Button size="sm" variant="ghost" className="ml-auto text-destructive" onClick={onRevoke} aria-label={`Revoke ${apiKey.name}`}>
            <Trash2 aria-hidden /> Revoke
          </Button>
        )}
      </div>
      <ul className="flex flex-wrap gap-1" aria-label="Scopes">
        {apiKey.scopes.map((s) => (
          <li key={s} className="rounded-md border px-1.5 py-px text-[0.7rem] text-muted-foreground">
            {scopeLabel(s)}
          </li>
        ))}
      </ul>
      <p className="text-xs text-muted-foreground">
        Created {formatDateTime(apiKey.created_at)} · {apiKey.last_used_at ? `last used ${formatRelativeTime(apiKey.last_used_at)}` : "never used"}
        {apiKey.expires_at && ` · ${state === "expired" ? "expired" : "expires"} ${formatDateTime(apiKey.expires_at)}`}
        {apiKey.revoked_at && ` · revoked ${formatDateTime(apiKey.revoked_at)}`}
      </p>
    </li>
  );
}

function ApiKeys() {
  const queryClient = useQueryClient();
  const keys = useQuery({ queryKey: KEYS, queryFn: developerApi.apiKeys });
  const [creating, setCreating] = useState(false);
  const [revoking, setRevoking] = useState<ApiKey | null>(null);
  const revoke = useMutation({
    mutationFn: (id: string) => developerApi.revokeKey(id),
    onSuccess: () => {
      toast.success("Key revoked. Anything using it stops working right away.");
      void queryClient.invalidateQueries({ queryKey: KEYS });
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t revoke the key.")),
  });
  const items = keys.data?.items ?? [];
  return (
    <SettingsSection title="API keys" description="For scripts, bots, home automation and overlays: send it as “Authorization: Bearer snr_…”. Up to 25 active keys.">
      {keys.isPending ? (
        <Skeleton className="h-24" />
      ) : keys.isError ? (
        <ErrorState error={keys.error} title="Couldn’t load your keys" onRetry={() => void keys.refetch()} />
      ) : (
        <div className="grid gap-3" data-testid="api-keys">
          {items.length === 0 ? <p className="text-sm text-muted-foreground">No keys yet.</p> : <ul className="grid gap-2">{items.map((k) => <KeyRow key={k.id} apiKey={k} onRevoke={() => setRevoking(k)} />)}</ul>}
          <div>
            <DemoAware feature="account">
              {(demo) => (
                <Button variant="outline" onClick={() => setCreating(true)} disabled={demo.disabled} aria-describedby={demo["aria-describedby"]}>
                  <KeyRound aria-hidden /> New API key
                </Button>
              )}
            </DemoAware>
          </div>
        </div>
      )}
      {creating && <CreateKeyDialog onClose={() => setCreating(false)} />}
      <ConfirmDialog
        open={Boolean(revoking)}
        onOpenChange={(o) => !o && setRevoking(null)}
        title={`Revoke “${revoking?.name ?? ""}”?`}
        description="Anything using this key gets “not signed in” from now on. This can’t be undone; make a new key if you need one again."
        confirmLabel="Revoke key"
        destructive
        onConfirm={() => (revoking ? revoke.mutateAsync(revoking.id) : undefined)}
      />
    </SettingsSection>
  );
}

// --- widgets ------------------------------------------------------------------------------------------------------

function Preview({ options }: { options: WidgetOptions }) {
  const [debounced, setDebounced] = useState(options);
  useEffect(() => {
    const t = window.setTimeout(() => setDebounced(options), 300);
    return () => window.clearTimeout(t);
  }, [options]);
  const preview = useQuery({ queryKey: ["me", "widgets", "preview", debounced], queryFn: ({ signal }) => developerApi.previewWidget(debounced, signal), retry: false, staleTime: 30_000 });
  return (
    <div className="grid min-w-0 place-items-center rounded-xl border bg-[repeating-conic-gradient(var(--muted)_0%_25%,transparent_0%_50%)] bg-[length:16px_16px] p-4" aria-live="polite" data-testid="widget-preview">
      {preview.isPending ? (
        <Skeleton className="h-28 w-full max-w-md" />
      ) : preview.isError ? (
        <p className="text-sm text-destructive">{errorMessage(preview.error, "Couldn’t preview the widget.")}</p>
      ) : (
        // A data: URL keeps the server's SVG inert (no scripts) and is allowed by the CSP.
        // eslint-disable-next-line @next/next/no-img-element -- an SVG preview from the server, shown as an image
        <img src={`data:image/svg+xml;charset=utf-8,${encodeURIComponent(preview.data.svg)}`} alt="Preview of the widget with what you’re playing now (or the idle state)" className="h-auto max-w-full" />
      )}
    </div>
  );
}

function WidgetDialog({ widget, defaults, fonts, onClose }: { widget: Widget | null; defaults: WidgetOptions; fonts: string[]; onClose: () => void }) {
  const queryClient = useQueryClient();
  const [name, setName] = useState(widget?.name ?? "Now playing");
  const [options, setOptions] = useState<WidgetOptions>(widget?.options ?? defaults);
  const [domains, setDomains] = useState((widget?.allowed_domains ?? []).join("\n"));
  const parsed = parseDomains(domains);
  const set = (patch: Partial<WidgetOptions>) => setOptions((o) => ({ ...o, ...patch }));
  const save = useMutation({
    mutationFn: () =>
      widget ? developerApi.updateWidget(widget.id, { name: name.trim(), options, allowed_domains: parsed.domains }) : developerApi.createWidget({ name: name.trim(), options, allowed_domains: parsed.domains }),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: WIDGETS });
      toast.success(widget ? "Widget saved." : "Widget created. Copy its code below.");
      onClose();
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t save the widget.")),
  });
  const show = (key: "show_artwork" | "show_progress" | "show_artist" | "show_album" | "show_duration", label: string) => (
    <div className="flex items-center gap-2">
      <Checkbox id={`w-${key}`} checked={options[key]} onCheckedChange={(v) => set({ [key]: v === true } as Partial<WidgetOptions>)} />
      <Label htmlFor={`w-${key}`} className="font-normal">
        {label}
      </Label>
    </div>
  );
  return (
    <Dialog open onOpenChange={(o) => !o && !save.isPending && onClose()}>
      <DialogContent className="max-h-[92dvh] overflow-y-auto sm:max-w-3xl" data-testid="widget-dialog">
        <form
          noValidate
          className="grid gap-4"
          onSubmit={(e) => {
            e.preventDefault();
            if (name.trim() && parsed.invalid.length === 0) save.mutate();
          }}
        >
          <DialogHeader>
            <DialogTitle>{widget ? "Edit widget" : "New widget"}</DialogTitle>
            <DialogDescription>Widgets show only what your public profile shares. With public Now Playing off, every widget stays quiet.</DialogDescription>
          </DialogHeader>
          <Preview options={options} />
          <div className="grid gap-4 md:grid-cols-2">
            <FormField label="Name">{(control) => <Input {...control} value={name} onChange={(e) => setName(e.target.value)} maxLength={100} />}</FormField>
            <FormField label="Theme">
              {(control) => (
                <SelectField {...control} value={options.theme} onValueChange={(v) => set({ theme: v })} options={[{ value: "dark", label: "Dark" }, { value: "light", label: "Light" }]} />
              )}
            </FormField>
            <FormField label="Layout">
              {(control) => (
                <SelectField {...control} value={options.layout} onValueChange={(v) => set({ layout: v })} options={[{ value: "expanded", label: "Expanded" }, { value: "compact", label: "Compact" }]} />
              )}
            </FormField>
            <FormField label="Font">
              {(control) => <SelectField {...control} value={options.font} onValueChange={(v) => set({ font: v })} options={fonts.map((f) => ({ value: f, label: f.replace(/^./, (c) => c.toUpperCase()) }))} />}
            </FormField>
            <FormField label="Accent color">
              {(control) => <Input {...control} type="color" value={options.accent} onChange={(e) => set({ accent: e.target.value })} className="h-9 w-20 p-1" />}
            </FormField>
            <FormField label="Background color" hint={options.transparent ? "Not used while the background is transparent." : "Empty uses the theme’s."}>
              {(control) => (
                <div className="flex items-center gap-2">
                  <Input {...control} type="color" value={options.background ?? (options.theme === "dark" ? "#111318" : "#ffffff")} disabled={options.transparent} onChange={(e) => set({ background: e.target.value })} className="h-9 w-20 p-1" />
                  {options.background && !options.transparent && (
                    <Button type="button" size="sm" variant="ghost" onClick={() => set({ background: null })}>
                      Use the theme’s
                    </Button>
                  )}
                </div>
              )}
            </FormField>
            <SwitchRow title="Transparent background" description="For OBS and overlays." control={(p) => <Switch {...p} checked={options.transparent} onCheckedChange={(v) => set({ transparent: v })} />} />
            <FormField label="Corner radius" hint="0–32 pixels.">
              {(control) => <NumberInput {...control} className="max-w-32" value={options.radius} onValueChange={(v) => set({ radius: Number.isFinite(v) ? Math.max(0, Math.min(32, Math.round(v))) : 0 })} suffix="px" />}
            </FormField>
          </div>
          <fieldset className="grid gap-2">
            <legend className="mb-1 text-sm font-medium">Show</legend>
            <div className="flex flex-wrap gap-x-5 gap-y-2">
              {show("show_artwork", "Artwork")}
              {show("show_artist", "Artist")}
              {show("show_album", "Album")}
              {show("show_progress", "Progress")}
              {show("show_duration", "Duration")}
            </div>
          </fieldset>
          <div className="grid gap-4 md:grid-cols-2">
            <FormField label="When nothing is playing">
              {(control) => (
                <SelectField
                  {...control}
                  value={options.when_idle}
                  onValueChange={(v) => set({ when_idle: v })}
                  options={[
                    { value: "last_played", label: "Show the last played track" },
                    { value: "message", label: "Show a message" },
                    { value: "hide", label: "Show nothing" },
                  ]}
                />
              )}
            </FormField>
            {options.when_idle === "message" && (
              <FormField label="Message">{(control) => <Input {...control} value={options.idle_message} maxLength={120} onChange={(e) => set({ idle_message: e.target.value })} />}</FormField>
            )}
          </div>
          <SwitchRow title="Link back to Sonara" description="Clicking the widget opens this server." control={(p) => <Switch {...p} checked={options.link_back} onCheckedChange={(v) => set({ link_back: v })} />} />
          <FormField
            label="Allowed domains"
            hint="One per line, e.g. example.com or *.example.com. When set, only these sites can frame the widget or read its JSON. Images can’t be limited."
            error={parsed.invalid.length > 0 ? `Not host names: ${parsed.invalid.join(", ")}` : null}
            optional
          >
            {(control) => <Textarea {...control} value={domains} onChange={(e) => setDomains(e.target.value)} rows={3} spellCheck={false} />}
          </FormField>
          <DialogFooter>
            <Button type="button" variant="outline" onClick={onClose} disabled={save.isPending}>
              Cancel
            </Button>
            <Button type="submit" disabled={save.isPending || !name.trim() || parsed.invalid.length > 0}>
              {save.isPending ? "Saving…" : widget ? "Save widget" : "Create widget"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function WidgetCodes({ widget }: { widget: Widget }) {
  if (!widget.token) return null;
  const origin = typeof window === "undefined" ? "" : window.location.origin;
  return (
    <ul className="grid gap-3" aria-label={`Embed codes for ${widget.name}`} data-testid="widget-codes">
      {widgetCodes(origin, widget.token, widget.options.layout).map((c) => (
        <li key={c.id} className="grid min-w-0 gap-1">
          <p className="text-sm font-medium">{c.label}</p>
          <p className="text-xs text-muted-foreground">{c.description}</p>
          <div className="flex min-w-0 items-start gap-2">
            <code className="min-w-0 flex-1 rounded-md border bg-background/40 px-2 py-1.5 font-mono text-xs break-all" data-testid={`widget-code-${c.id}`}>
              {c.code}
            </code>
            <CopyButton value={c.code} label="Copy" />
          </div>
        </li>
      ))}
    </ul>
  );
}

function Widgets() {
  const queryClient = useQueryClient();
  const widgets = useQuery({ queryKey: WIDGETS, queryFn: developerApi.widgets });
  const [editing, setEditing] = useState<Widget | "new" | null>(null);
  const [open, setOpen] = useState<string | null>(null);
  const [revoking, setRevoking] = useState<Widget | null>(null);
  const revoke = useMutation({
    mutationFn: (id: string) => developerApi.revokeWidget(id),
    onSuccess: () => {
      toast.success("Widget revoked. Every embed that uses it stops working.");
      void queryClient.invalidateQueries({ queryKey: WIDGETS });
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t revoke the widget.")),
  });
  const items = widgets.data?.items ?? [];
  return (
    <SettingsSection
      id="widgets"
      title="Widgets"
      description="Now Playing for websites, READMEs and stream overlays. Each widget has its own public token, look and allowed sites."
      footer={
        <Link href="/templates?kind=widget" className="mr-auto text-sm font-medium text-brand-text underline-offset-4 hover:underline">
          Widget templates in the Sonara registry
        </Link>
      }
    >
      {widgets.isPending ? (
        <Skeleton className="h-24" />
      ) : widgets.isError ? (
        <ErrorState error={widgets.error} title="Couldn’t load your widgets" onRetry={() => void widgets.refetch()} />
      ) : (
        <div className="grid gap-3" data-testid="widgets">
          {items.length === 0 ? (
            <p className="text-sm text-muted-foreground">No widgets yet.</p>
          ) : (
            <ul className="grid gap-2">
              {items.map((w) => {
                const revoked = Boolean(w.revoked_at);
                const { width, height } = widgetSize(w.options.layout);
                return (
                  <li key={w.id} className={cn("grid min-w-0 gap-2 rounded-xl border p-3", revoked && "border-dashed")} data-testid="widget">
                    <div className="flex min-w-0 flex-wrap items-center gap-2">
                      <span className="font-medium">{w.name}</span>
                      <code className="font-mono text-xs text-muted-foreground">{w.prefix}…</code>
                      <span className="text-xs text-muted-foreground">
                        {w.options.layout}, {width} × {height} · {w.allowed_domains.length ? w.allowed_domains.join(", ") : "any site"}
                      </span>
                      {revoked ? (
                        <span className="rounded-full border px-2 py-px text-[0.7rem]">Revoked</span>
                      ) : (
                        <span className="ml-auto flex flex-wrap gap-1">
                          <Button size="sm" variant="ghost" onClick={() => setOpen(open === w.id ? null : w.id)} aria-expanded={open === w.id} aria-label={`Embed codes for ${w.name}`}>
                            <Code2 aria-hidden /> Codes
                          </Button>
                          <Button size="sm" variant="ghost" onClick={() => setEditing(w)} aria-label={`Edit ${w.name}`}>
                            <Pencil aria-hidden /> Edit
                          </Button>
                          <Button size="sm" variant="ghost" className="text-destructive" onClick={() => setRevoking(w)} aria-label={`Revoke ${w.name}`}>
                            <Trash2 aria-hidden /> Revoke
                          </Button>
                        </span>
                      )}
                    </div>
                    <p className="text-xs text-muted-foreground">
                      Created {formatDateTime(w.created_at)} · {w.last_used_at ? `last shown ${formatRelativeTime(w.last_used_at)}` : "not shown yet"}
                    </p>
                    {open === w.id && !revoked && <WidgetCodes widget={w} />}
                  </li>
                );
              })}
            </ul>
          )}
          <div>
            <DemoAware feature="public_sharing">
              {(demo) => (
                <Button variant="outline" onClick={() => setEditing("new")} disabled={demo.disabled} aria-describedby={demo["aria-describedby"]}>
                  <Plus aria-hidden /> New widget
                </Button>
              )}
            </DemoAware>
          </div>
        </div>
      )}
      {editing && widgets.data && (
        <WidgetDialog widget={editing === "new" ? null : editing} defaults={widgets.data.defaults} fonts={widgets.data.fonts} onClose={() => setEditing(null)} />
      )}
      <ConfirmDialog
        open={Boolean(revoking)}
        onOpenChange={(o) => !o && setRevoking(null)}
        title={`Revoke “${revoking?.name ?? ""}”?`}
        description="Its token stops working everywhere it’s embedded. This can’t be undone; make a new widget if you need one again."
        confirmLabel="Revoke widget"
        destructive
        onConfirm={() => (revoking ? revoke.mutateAsync(revoking.id) : undefined)}
      />
    </SettingsSection>
  );
}

export function DeveloperSettingsPage() {
  return (
    <div className="grid min-w-0 gap-6">
      <PageIntro
        title="Developer"
        description="API keys, Now Playing widgets, event webhooks and the documentation for building on Sonara."
        actions={
          <Button asChild variant="outline" size="sm">
            <Link href="/settings/developer/docs">
              <BookOpen aria-hidden /> Documentation
            </Link>
          </Button>
        }
      />
      <ApiKeys />
      <Widgets />
      <EventWebhooksSection />
      <SettingsSection title="Documentation" description="Authentication, scopes, the event stream, widgets and limits.">
        <div className="flex flex-wrap gap-2">
          <Button asChild variant="outline">
            <Link href="/settings/developer/docs">
              <BookOpen aria-hidden /> Developer guide
            </Link>
          </Button>
          <Button asChild variant="outline">
            <a href="/api/docs" target="_blank" rel="noreferrer">
              <LayoutTemplate aria-hidden /> API reference (OpenAPI)
            </a>
          </Button>
        </div>
      </SettingsSection>
    </div>
  );
}
