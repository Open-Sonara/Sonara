"use client";

/**
 * Sonara Migration (Phase 38), MX: the wizard's connection step, one form per way a source type connects (its adapter's
 * `auth_methods`, as the server checks them): export uploads, an account name (with ListenBrainz's optional token or
 * export), a server's address and credential or Plex's own sign-in, a Spotify or TIDAL sign-in that comes back here,
 * a folder on this server or one of its library folders, a Sonara Storage location, and a module's own fields.
 *
 * Secrets (passwords, keys, tokens, a Subsonic user name, a module's secret fields) are never in React state (MX42):
 * they're uncontrolled inputs read when the form is sent, sent once to the server's encrypted credential store, and
 * cleared. A CA certificate (public, stored with the credential) is read the same way but stays in its field, so a
 * retry sends it again. A source whose test fails is corrected in place (PATCH), never connected twice.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ExternalLink, FolderOpen, Upload } from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { type FormEvent, type ReactNode, useEffect, useId, useRef, useState } from "react";
import { toast } from "sonner";
import { DirectoryBrowserDialog } from "@/components/settings/directory-browser-dialog";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { Textarea } from "@/components/ui/textarea";
import { libraryApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { UUID } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { migrationApi, migrationKeys } from "@/lib/migration/api";
import { centerApi, wizardHref } from "@/lib/migration/center";
import { ACCOUNT_SETTING, connectForm, moduleFields, OAUTH_SERVICES, SIGN_IN_LABELS, type SignIn, signInPage, signIns, wizardReturn } from "@/lib/migration/connect";
import { connectionSummary, PLEX_PIN_POLL_MS, type PlexPin, serverKeys, serversApi } from "@/lib/migration/servers";
import type { CredentialInput, CredentialRemoval, ProviderInfo, SourceInput, SourcePatch, SourceView, UploadView } from "@/lib/migration/types";
import { storageApi, storageKeys } from "@/lib/storage/api";
import { formatBytes } from "@/lib/utils/format";
import { availableParts, UPLOAD_PARTS } from "../parts";
import { PartPanel, Section } from "../shared";

/** Saves the draft once the source works: a new plan, or the given draft (a template's, which has no source yet). */
export function useStartDraft(planId?: UUID) {
  const router = useRouter();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async ({ source, name }: { source: SourceView; name: string }) => {
      if (planId) return centerApi.advance(planId, "connection", { source_id: source.id });
      const plan = await migrationApi.createPlan({ source_id: source.id, name });
      await centerApi.advance(plan.id, "connection", { source_id: source.id });
      return plan;
    },
    onSuccess: (plan) => {
      void queryClient.invalidateQueries({ queryKey: migrationKeys.plans });
      void queryClient.invalidateQueries({ queryKey: migrationKeys.sources });
      if (planId) void queryClient.invalidateQueries({ queryKey: migrationKeys.plan(planId) });
      router.replace(wizardHref(plan.id));
    },
    onError: (error) => toast.error(errorMessage(error)),
  });
}

/** What went wrong, in words: the server's field messages when it names fields, else its message. */
export function failureText(error: unknown): string {
  if (isApiError(error)) {
    const lines = Object.values(error.fieldErrors).filter(Boolean);
    if (lines.length) return lines.join(" ");
  }
  return errorMessage(error);
}

/** Reads a field of a form by name (secrets are read here, when the form is sent, and nowhere else). */
function read(form: HTMLFormElement, name: string): string {
  const el = form.elements.namedItem(name);
  return el instanceof HTMLInputElement || el instanceof HTMLTextAreaElement ? el.value.trim() : "";
}

/** Empties the form's secret fields once they were sent. */
function clearSecrets(form: HTMLFormElement) {
  for (const el of Array.from(form.querySelectorAll<HTMLInputElement | HTMLTextAreaElement>("[data-secret]"))) el.value = "";
}

/** Creates the source, or corrects the one whose test failed; then tests it. Returns the outcome. */
function useConnect(planId?: UUID) {
  const [created, setCreated] = useState<SourceView | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [checking, setChecking] = useState(false);
  const start = useStartDraft(planId);

  /** `after` may hold the test back (Plex signs in first); `fresh` connects a new source instead of correcting it. */
  const save = async (input: SourceInput, patch: SourcePatch, options: { after?: (source: SourceView) => boolean; fresh?: boolean } = {}): Promise<SourceView | null> => {
    const { after, fresh = false } = options;
    setChecking(true);
    setFailed(null);
    setFieldErrors({});
    try {
      const source = created && !fresh ? await migrationApi.updateSource(created.id, patch) : await migrationApi.createSource(input);
      setCreated(source);
      if (after && !after(source)) return source;
      await check(source);
      return source;
    } catch (error) {
      setFieldErrors(isApiError(error) ? error.fieldErrors : {});
      setFailed(failureText(error));
      return null;
    } finally {
      setChecking(false);
    }
  };

  const check = async (source: SourceView) => {
    try {
      const tested = await migrationApi.testSource(source.id);
      if (!tested.ok) {
        setFailed(tested.detail ?? "The connection test failed. Check what you entered, then try again.");
        return;
      }
      start.mutate({ source, name: source.name });
    } catch (error) {
      setFailed(failureText(error));
    }
  };

  return { created, failed, setFailed, fieldErrors, checking, setChecking, busy: checking || start.isPending, save, check };
}

interface ConnectProps {
  provider: ProviderInfo;
  onBack: () => void;
  planId?: UUID;
}

function Failure({ text }: { text: string | null }) {
  if (!text) return null;
  return (
    <p role="alert" className="rounded-xl border border-destructive/30 bg-destructive/5 p-3 text-sm" data-testid="connect-failure">
      {text}
    </p>
  );
}

function Requirements({ provider }: { provider: ProviderInfo }) {
  if (provider.requirements.length === 0) return null;
  return (
    <ul className="grid list-disc gap-1 pl-5 text-sm text-muted-foreground" aria-label="What you need">
      {provider.requirements.map((r) => (
        <li key={r}>{r}</li>
      ))}
    </ul>
  );
}

function Actions({ onBack, busy, label = "Connect and continue", checkingLabel = "Checking the connection…", checking }: { onBack: () => void; busy: boolean; label?: string; checkingLabel?: string; checking: boolean }) {
  return (
    <div className="flex flex-wrap gap-2">
      <Button type="button" variant="outline" onClick={onBack}>
        Back
      </Button>
      <Button type="submit" disabled={busy}>
        {checking ? checkingLabel : label}
      </Button>
    </div>
  );
}

function NameField({ value, onChange, placeholder }: { value: string; onChange: (v: string) => void; placeholder: string }) {
  return <FormField label="Name" optional hint="How this source is listed in Sonara.">{(control) => <Input {...control} value={value} onChange={(e) => onChange(e.target.value)} placeholder={placeholder} />}</FormField>;
}

/** A secret input: uncontrolled, never in state, emptied after it's sent. */
function SecretInput(props: { id: string; name: string; required?: boolean; "aria-describedby"?: string; "aria-invalid"?: boolean }) {
  return <Input {...props} type="password" autoComplete="new-password" spellCheck={false} data-secret="" />;
}

function useUploads() {
  const [uploads, setUploads] = useState<UploadView[]>([]);
  const [uploading, setUploading] = useState(false);
  const [failed, setFailed] = useState<string | null>(null);
  const add = async (files: FileList | null) => {
    if (!files?.length) return;
    setUploading(true);
    setFailed(null);
    try {
      for (const file of Array.from(files)) {
        const done = await migrationApi.uploadFile(file, file.name);
        setUploads((prev) => [...prev, done]);
      }
    } catch (error) {
      setFailed(errorMessage(error));
    } finally {
      setUploading(false);
    }
  };
  return { uploads, uploading, failed, add, push: (u: UploadView) => setUploads((prev) => [...prev, u]) };
}

function FileChooser({ formats, onFiles, disabled, label = "Choose files" }: { formats: string[]; onFiles: (files: FileList | null) => void; disabled: boolean; label?: string }) {
  const inputId = useId();
  return (
    <label htmlFor={inputId} className="flex cursor-pointer flex-col items-center gap-2 rounded-xl border border-dashed p-6 text-center text-sm outline-none focus-within:ring-2 focus-within:ring-ring">
      <Upload className="size-5 text-muted-foreground" aria-hidden />
      <span className="font-medium">{label}</span>
      <span className="text-muted-foreground">{formats.length ? formats.join(", ") : "Export files or archives"}</span>
      <input id={inputId} type="file" multiple className="sr-only" onChange={(e) => onFiles(e.target.files)} disabled={disabled} data-testid="upload-input" />
    </label>
  );
}

function UploadedList({ uploads }: { uploads: UploadView[] }) {
  if (uploads.length === 0) return null;
  return (
    <ul className="grid gap-1 text-sm" aria-label="Uploaded files">
      {uploads.map((u) => (
        <li key={u.id} className="flex flex-wrap gap-2">
          <span className="font-medium break-all">{u.filename}</span>
          <span className="text-muted-foreground">
            {formatBytes(u.size_bytes)} · {u.detected_kind}
          </span>
        </li>
      ))}
    </ul>
  );
}

// --- upload ---------------------------------------------------------------------------------------------------------

/** Export files (and a Sonara bundle, through its own part, for that source type alone). */
export function UploadConnect({ provider, onBack, planId }: ConnectProps) {
  const user = useCurrentUser();
  const files = useUploads();
  const [folder, setFolder] = useState("");
  const connect = useConnect(planId);
  const parts = availableParts(UPLOAD_PARTS, user).filter((p) => !p.appliesTo || p.appliesTo({ onUploaded: files.push, adapter: provider.id }));
  const submit = (e: FormEvent) => {
    e.preventDefault();
    const settings = provider.id === "files" && folder.trim() ? { playlist_folder: folder.trim() } : undefined;
    const upload_ids = files.uploads.map((u) => u.id);
    void connect.save({ adapter: provider.id, name: files.uploads.length === 1 ? files.uploads[0].filename : undefined, upload_ids, settings }, { upload_ids, settings });
  };
  return (
    <Section id="wizard-connect" title={`Upload your ${provider.name} files`} description="Files are kept only for this migration and deleted afterwards. Nothing is imported until you approve the preview.">
      <form className="grid gap-3" onSubmit={submit}>
        {parts.length > 0 ? (
          parts.map((part) => (
            <PartPanel key={part.heading} heading={part.heading}>
              <part.Component onUploaded={files.push} disabled={files.uploading} adapter={provider.id} />
            </PartPanel>
          ))
        ) : (
          <FileChooser formats={provider.export_formats} onFiles={(f) => void files.add(f)} disabled={files.uploading} />
        )}
        {files.uploading && (
          <p role="status" className="text-sm">
            Uploading…
          </p>
        )}
        <UploadedList uploads={files.uploads} />
        {provider.id === "files" && (
          <FormField label="Folder the playlists were in" optional hint="Where the playlist files were saved on the computer they come from, for example /home/ana/Music or C:\Users\Ana\Music. Tracks the files name by a relative path are found from there; files with full paths don’t need it.">
            {(control) => <Input {...control} value={folder} onChange={(e) => setFolder(e.target.value)} spellCheck={false} />}
          </FormField>
        )}
        <Failure text={files.failed ?? connect.failed} />
        <Actions onBack={onBack} busy={files.uploads.length === 0 || files.uploading || connect.busy} checking={connect.checking} label="Continue" checkingLabel="Reading the files…" />
      </form>
    </Section>
  );
}

// --- account (user name, maybe a token or an export) ----------------------------------------------------------------

/** A personal account at a service, by its user name (Last.fm reads it with this server's own key). */
export function AccountConnect({ provider, onBack, planId }: ConnectProps) {
  const [name, setName] = useState("");
  const [account, setAccount] = useState("");
  const files = useUploads();
  const connect = useConnect(planId);
  const token = provider.auth_methods.includes("token");
  const exports = provider.auth_methods.includes("upload");
  const nameOptional = token || exports;
  const submit = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const form = e.currentTarget;
    const secret = token ? read(form, "secret") : "";
    const credential: CredentialInput | undefined = secret ? { kind: "token", secret } : undefined;
    const upload_ids = files.uploads.length ? files.uploads.map((u) => u.id) : undefined;
    if (!account.trim() && !secret && !upload_ids) {
      connect.setFailed(`Enter your ${provider.name} user name${exports ? ", or upload your export" : ""}.`);
      return;
    }
    clearSecrets(form);
    const ref = account.trim() || undefined;
    void connect.save({ adapter: provider.id, name: name.trim() || undefined, account_ref: ref, credential, upload_ids }, { name: name.trim() || undefined, account_ref: ref, credential, upload_ids });
  };
  return (
    <Section id="wizard-connect" title={`Connect ${provider.name}`} description="Sonara only reads your account and never changes anything there. Nothing is imported until you approve the preview.">
      <form className="grid gap-4" onSubmit={submit} autoComplete="off">
        <NameField value={name} onChange={setName} placeholder={provider.name} />
        <FormField label={`Your ${provider.name} user name`} optional={nameOptional} error={connect.fieldErrors.account_ref ?? null} hint={provider.id === "lastfm" ? "Sonara reads your public scrobbles and loved tracks with this server’s Last.fm key: no password is needed." : undefined}>
          {(control) => <Input {...control} value={account} onChange={(e) => setAccount(e.target.value)} required={!nameOptional} autoComplete="off" spellCheck={false} />}
        </FormField>
        {token && (
          <FormField label={`Your ${provider.name} token`} optional hint={connect.created ? "Enter it again to try once more: it isn’t kept in this page." : "Only needed for private playlists. From your settings page there; stored encrypted on this server and never shown again."}>
            {(control) => <SecretInput {...control} name="secret" />}
          </FormField>
        )}
        {exports && (
          <div className="grid gap-2">
            <p className="text-sm font-medium">
              Or upload your export <span className="font-normal text-muted-foreground">(optional)</span>
            </p>
            <FileChooser formats={provider.export_formats} onFiles={(f) => void files.add(f)} disabled={files.uploading} label="Choose the export" />
            {files.uploading && (
              <p role="status" className="text-sm">
                Uploading…
              </p>
            )}
            <UploadedList uploads={files.uploads} />
          </div>
        )}
        <Requirements provider={provider} />
        <Failure text={files.failed ?? connect.failed} />
        <Actions onBack={onBack} busy={files.uploading || connect.busy} checking={connect.checking} />
      </form>
    </Section>
  );
}

// --- servers (address and credential, or Plex's sign-in) ------------------------------------------------------------

/** Plex's sign-in: a code to approve on plex.tv, checked every `interval` ms. The token never reaches this page. */
export function PlexSignIn({ source, onConnected, interval = PLEX_PIN_POLL_MS }: { source: SourceView; onConnected: () => void; interval?: number }) {
  const [pin, setPin] = useState<PlexPin | null>(null);
  const [state, setState] = useState<"starting" | "waiting" | "expired" | "failed">("starting");
  const [failed, setFailed] = useState<string | null>(null);
  const connected = useRef(onConnected);
  useEffect(() => {
    connected.current = onConnected;
  });

  const begin = async () => {
    setState("starting");
    setFailed(null);
    try {
      setPin(await serversApi.startPlexPin(source.id));
      setState("waiting");
    } catch (error) {
      setFailed(errorMessage(error));
      setState("failed");
    }
  };

  const began = useRef(false);
  useEffect(() => {
    if (began.current) return;
    began.current = true;
    void begin();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    if (state !== "waiting" || !pin) return;
    let stopped = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const poll = async () => {
      try {
        const { state: next } = await serversApi.checkPlexPin(source.id, pin.pin_id);
        if (stopped) return;
        if (next === "connected") return connected.current();
        if (next === "expired") return setState("expired");
      } catch (error) {
        if (stopped) return;
        setFailed(errorMessage(error));
        return setState("failed");
      }
      timer = setTimeout(() => void poll(), interval);
    };
    timer = setTimeout(() => void poll(), interval);
    return () => {
      stopped = true;
      if (timer) clearTimeout(timer);
    };
  }, [state, pin, source.id, interval]);

  return (
    <div className="grid gap-3 rounded-xl border p-4" data-testid="plex-sign-in">
      {state === "starting" && (
        <p role="status" className="text-sm">
          Asking Plex for a sign-in code…
        </p>
      )}
      {state === "waiting" && pin && (
        <>
          <p className="text-sm">Open Plex’s sign-in page, sign in with the server owner’s Plex account and approve Sonara. This page notices once you have.</p>
          <p className="text-sm">
            Code: <span className="font-mono text-lg font-semibold tracking-widest" data-testid="plex-code">{pin.code}</span>
          </p>
          {/^https:\/\//i.test(pin.auth_url) && (
            <a href={pin.auth_url} target="_blank" rel="noopener noreferrer" className="inline-flex w-fit items-center gap-1.5 text-sm font-medium underline underline-offset-4">
              Open Plex’s sign-in page <ExternalLink className="size-3.5" aria-hidden />
              <span className="sr-only">(opens in a new tab)</span>
            </a>
          )}
          <p role="status" className="text-sm text-muted-foreground">
            Waiting for your approval on plex.tv…
          </p>
        </>
      )}
      {state === "expired" && <p role="alert" className="text-sm">The code expired before it was approved.</p>}
      {state === "failed" && failed && (
        <p role="alert" className="text-sm">
          {failed}
        </p>
      )}
      {(state === "expired" || state === "failed") && (
        <div>
          <Button type="button" variant="outline" onClick={() => void begin()}>
            Start the sign-in again
          </Button>
        </div>
      )}
    </div>
  );
}

const KEEP_OPTIONS: { value: "default" | CredentialRemoval; label: string }[] = [
  { value: "default", label: "As this server does by default" },
  { value: "never", label: "Keep it for later synchronizations" },
  { value: "completion", label: "Delete it when this migration finishes" },
];

/** The fields of a server credential: what each way of signing in needs. Shared with the source page's replacement. */
export function CredentialFields({ method, retry, adapterName }: { method: SignIn; retry: boolean; adapterName: string }) {
  if (method === "plex_pin") {
    return <p className="text-sm text-muted-foreground">After you continue, Sonara shows a code and a link to Plex’s sign-in page. You approve Sonara there; the Plex token is stored encrypted on this server and never reaches this page.</p>;
  }
  const again = retry ? "Enter it again to try once more: it isn’t kept in this page." : "Sent once over this connection and stored encrypted on the server. Sonara never shows it again.";
  return (
    <>
      {method === "password" && (
        <FormField label="User name" hint={`Your ${adapterName} user name. Stored encrypted with the password.`}>
          {(control) => <SecretInput {...control} name="username" required />}
        </FormField>
      )}
      <FormField label={method === "password" ? "Password" : SIGN_IN_LABELS[method]} hint={again}>
        {(control) => <SecretInput {...control} name="secret" required />}
      </FormField>
    </>
  );
}

/** Reads a credential from the form (and nothing into state). */
export function readCredential(form: HTMLFormElement, method: SignIn, keep: "default" | CredentialRemoval = "default"): CredentialInput | undefined {
  const ca_pem = read(form, "ca_pem") || undefined;
  const remove_after = keep === "default" ? undefined : keep;
  if (method === "plex_pin") return ca_pem ? { kind: "token", ca_pem } : undefined;
  const username = method === "password" ? read(form, "username") : "";
  return { kind: method, secret: read(form, "secret"), extra: username ? { username } : undefined, ca_pem, remove_after };
}

function ConnectionSecurity({ tlsVerify, onTlsVerify }: { tlsVerify: boolean; onTlsVerify: (v: boolean) => void }) {
  const tlsId = useId();
  return (
    <details className="rounded-xl border p-3 text-sm">
      <summary className="cursor-pointer font-medium">Connection security (optional)</summary>
      <div className="mt-3 grid gap-3">
        <FormField label="Your own certificate authority" optional hint="For a server whose HTTPS certificate your own certificate authority signed (often on a home network). Paste its certificate, starting with -----BEGIN CERTIFICATE-----. Stored encrypted with the credential.">
          {(control) => <Textarea {...control} name="ca_pem" rows={4} spellCheck={false} className="font-mono text-xs" />}
        </FormField>
        <div className="grid gap-1">
          <label htmlFor={tlsId} className="flex items-start gap-2">
            <Checkbox id={tlsId} checked={!tlsVerify} onCheckedChange={(v) => onTlsVerify(v !== true)} className="mt-0.5" />
            <span>Don’t check the server’s HTTPS certificate</span>
          </label>
          {!tlsVerify && (
            <p className="text-destructive" role="note">
              Only for a server on your own network that you trust: without the check, a device between Sonara and the server could read the credential. Adding the certificate authority above is safer.
            </p>
          )}
        </div>
      </div>
    </details>
  );
}

/** A server: its address and credential (API key, access token, user name and password) or Plex's sign-in. */
export function ServerConnect({ provider, onBack, planId, pollInterval }: ConnectProps & { pollInterval?: number }) {
  const methods = signIns(provider);
  const [method, setMethod] = useState<SignIn>(methods[0] ?? "api_key");
  const [name, setName] = useState("");
  const [baseUrl, setBaseUrl] = useState("");
  const [accountSetting, setAccountSetting] = useState("");
  const [tlsVerify, setTlsVerify] = useState(true);
  const [keep, setKeep] = useState<"default" | CredentialRemoval>("default");
  const [signingIn, setSigningIn] = useState<SourceView | null>(null);
  const connect = useConnect(planId);
  const extra = ACCOUNT_SETTING[provider.id];

  const submit = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const form = e.currentTarget;
    const credential = readCredential(form, method, keep);
    clearSecrets(form);
    const settings: Record<string, unknown> = {};
    if (!tlsVerify) settings.tls_verify = false;
    if (extra && accountSetting.trim()) settings[extra.key] = accountSetting.trim();
    const shared = { name: name.trim() || undefined, base_url: baseUrl.trim(), settings: Object.keys(settings).length ? settings : connect.created ? {} : undefined, credential };
    setSigningIn(null);
    void connect.save({ adapter: provider.id, ...shared }, shared, {
      after: (source) => {
        if (method !== "plex_pin") return true;
        setSigningIn(source);
        return false;
      },
    });
  };

  return (
    <Section id="wizard-connect" title={`Connect ${provider.name}`} description="Sonara only reads from the server and never changes anything there. Nothing is imported until you approve the preview.">
      <form className="grid gap-4" onSubmit={submit} autoComplete="off">
        <NameField value={name} onChange={setName} placeholder={provider.name} />
        <FormField label="Address" hint="The address you open the server at, for example http://192.168.1.20:4533 or https://music.example.org." error={connect.fieldErrors.base_url ?? null}>
          {(control) => <Input {...control} type="url" inputMode="url" value={baseUrl} onChange={(e) => setBaseUrl(e.target.value)} required spellCheck={false} />}
        </FormField>
        {methods.length > 1 && (
          <fieldset className="grid gap-2">
            <legend className="mb-1 text-sm font-medium">Sign in with</legend>
            <RadioGroup value={method} onValueChange={(v) => setMethod(v as SignIn)}>
              {methods.map((m) => (
                <label key={m} className="flex items-center gap-2 text-sm">
                  <RadioGroupItem value={m} aria-label={SIGN_IN_LABELS[m]} />
                  {SIGN_IN_LABELS[m]}
                </label>
              ))}
            </RadioGroup>
          </fieldset>
        )}
        <CredentialFields method={method} retry={Boolean(connect.created)} adapterName={provider.name} />
        {extra && (
          <FormField label={extra.label} optional hint={extra.hint}>
            {(control) => <Input {...control} value={accountSetting} onChange={(e) => setAccountSetting(e.target.value)} spellCheck={false} />}
          </FormField>
        )}
        {method !== "plex_pin" && (
          <FormField label="Keep the credential">{(control) => <SelectField {...control} value={keep} onValueChange={setKeep} options={KEEP_OPTIONS} />}</FormField>
        )}
        <ConnectionSecurity tlsVerify={tlsVerify} onTlsVerify={setTlsVerify} />
        <Requirements provider={provider} />
        {signingIn && (
          <PlexSignIn
            key={signingIn.updated_at}
            source={signingIn}
            interval={pollInterval}
            onConnected={() => {
              setSigningIn(null);
              connect.setChecking(true);
              void connect.check(signingIn).finally(() => connect.setChecking(false));
            }}
          />
        )}
        <Failure text={connect.failed} />
        <Actions onBack={onBack} busy={connect.busy || Boolean(signingIn)} checking={connect.checking} label={method === "plex_pin" ? "Continue to the Plex sign-in" : "Connect and continue"} />
      </form>
    </Section>
  );
}

// --- streaming services (Spotify, TIDAL) ----------------------------------------------------------------------------

/** Your Spotify or TIDAL connection: signs in (asking to read your library) and comes back here. */
export function OAuthConnect({ provider, onBack, planId }: ConnectProps) {
  const service = OAUTH_SERVICES[provider.id];
  const search = useSearchParams();
  const connections = useQuery({ queryKey: serverKeys.connections, queryFn: serversApi.connections });
  const connect = useConnect(planId);
  const authorize = useMutation({
    mutationFn: () => serversApi.authorize(service ?? "spotify", wizardReturn(provider.id, planId)),
    onSuccess: ({ authorize_url }) => signInPage.open(authorize_url),
    onError: (error) => connect.setFailed(errorMessage(error)),
  });
  const outcome = service ? search.get(service) : null;
  const returned = outcome === "error" ? (search.get("message") ?? "The sign-in didn’t finish.") : null;

  if (!service) return <ErrorState title="This source type can’t be connected here" error={new Error("It signs in through a service this page doesn’t know.")} />;
  if (connections.isPending) {
    return (
      <LoadingRegion label="Checking your connection">
        <ListSkeleton rows={2} />
      </LoadingRegion>
    );
  }
  if (connections.isError) return <ErrorState error={connections.error} onRetry={() => void connections.refetch()} />;
  const c = connections.data[service];
  const label = service === "spotify" ? "Spotify" : "TIDAL";
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (!c.provider_account_id) return;
    void connect.save({ adapter: provider.id, provider_account_id: c.provider_account_id }, {});
  };
  return (
    <Section id="wizard-connect" title={`Connect ${provider.name}`} description={`Sonara reads your ${label} account through your own ${label} connection and never changes anything there.`}>
      <form className="grid gap-4" onSubmit={submit}>
        {returned && (
          <p role="alert" className="rounded-xl border border-destructive/30 bg-destructive/5 p-3 text-sm">
            {label} sign-in: {returned}
          </p>
        )}
        {outcome === "connected" && c.connected && (
          <p role="status" className="text-sm">
            Signed in to {label}.
          </p>
        )}
        <p className="text-sm" data-testid="oauth-state">
          {connectionSummary(service, c)}
        </p>
        {c.configured && (!c.connected || !c.library_access) && (
          <div className="flex flex-wrap gap-2">
            <Button type="button" variant={c.connected ? "outline" : "default"} onClick={() => authorize.mutate()} disabled={authorize.isPending}>
              {c.connected ? "Allow library access" : `Connect ${label}`}
            </Button>
          </div>
        )}
        {c.configured && c.connected && !c.library_access && <p className="text-sm text-muted-foreground">Without library access, this migration imports your playlists only. You sign in to {label} again to allow it, and come back here.</p>}
        <Requirements provider={provider} />
        <Failure text={connect.failed} />
        <div className="flex flex-wrap gap-2">
          <Button type="button" variant="outline" onClick={onBack}>
            Back
          </Button>
          {c.connected && c.provider_account_id && (
            <Button type="submit" disabled={connect.busy}>
              {connect.checking ? "Checking the connection…" : c.library_access ? "Continue" : "Continue with playlists only"}
            </Button>
          )}
        </div>
      </form>
    </Section>
  );
}

// --- a folder on this server ----------------------------------------------------------------------------------------

/** A folder under the library bases, or one of the server's library folders (administrators). */
export function FolderConnect({ provider, onBack, planId }: ConnectProps) {
  const [mode, setMode] = useState<"path" | "library">("path");
  const [name, setName] = useState("");
  const [path, setPath] = useState("");
  const [rootId, setRootId] = useState("");
  const [browsing, setBrowsing] = useState(false);
  const [madeAs, setMadeAs] = useState<"path" | "library" | null>(null);
  const connect = useConnect(planId);
  const roots = useQuery({ queryKey: queryKeys.libraryRoots, queryFn: libraryApi.roots, retry: false });
  const folders = (roots.data?.items ?? []).filter((r) => !r.path.startsWith("storage://"));
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (mode === "library" && !rootId) return connect.setFailed("Choose one of the library folders.");
    const shared = mode === "path" ? { name: name.trim() || undefined, settings: { path: path.trim() } } : { name: name.trim() || undefined, library_root_id: rootId };
    // a source on a library folder keeps it: a folder chosen after its failed test is a new source
    const fresh = madeAs === "library" && mode === "path";
    void connect.save({ adapter: provider.id, ...shared }, shared, { fresh }).then((made) => {
      if (made) setMadeAs(mode);
    });
  };
  return (
    <Section id="wizard-connect" title={`Connect a ${provider.name.toLowerCase()}`} description="Sonara only reads the folder: it never moves, renames or deletes anything in it.">
      <form className="grid gap-4" onSubmit={submit} autoComplete="off">
        <NameField value={name} onChange={setName} placeholder={provider.name} />
        <fieldset className="grid gap-2">
          <legend className="mb-1 text-sm font-medium">Where the music is</legend>
          <RadioGroup value={mode} onValueChange={(v) => setMode(v as "path" | "library")}>
            <label className="flex items-center gap-2 text-sm">
              <RadioGroupItem value="path" aria-label="A folder on this server" />A folder on this server
            </label>
            <label className="flex items-center gap-2 text-sm">
              <RadioGroupItem value="library" aria-label="One of Sonara’s library folders" disabled={folders.length === 0} />
              One of Sonara’s library folders
            </label>
          </RadioGroup>
        </fieldset>
        {mode === "path" ? (
          <FormField label="Folder" hint="A folder under the library bases this server allows (as the server sees it, for example /music/old-library). Mount network shares on the server first: Sonara never mounts them itself." error={connect.fieldErrors["settings.path"] ?? null}>
            {(control) => (
              <div className="flex min-w-0 gap-2">
                <Input {...control} value={path} onChange={(e) => setPath(e.target.value)} required spellCheck={false} className="min-w-0 flex-1" />
                <Button type="button" variant="outline" onClick={() => setBrowsing(true)}>
                  <FolderOpen aria-hidden /> Browse
                </Button>
              </div>
            )}
          </FormField>
        ) : (
          <fieldset className="grid gap-2">
            <legend className="mb-1 text-sm font-medium">Library folder</legend>
            <RadioGroup value={rootId} onValueChange={setRootId}>
              {folders.map((r) => (
                <label key={r.id} className="flex min-w-0 items-center gap-2 text-sm">
                  <RadioGroupItem value={r.id} aria-label={r.name} />
                  <span className="min-w-0">
                    <span className="font-medium">{r.name}</span> <span className="break-all text-muted-foreground">{r.path}</span>
                  </span>
                </label>
              ))}
            </RadioGroup>
          </fieldset>
        )}
        <Requirements provider={provider} />
        <Failure text={connect.failed} />
        <Actions onBack={onBack} busy={connect.busy} checking={connect.checking} label="Check the folder and continue" checkingLabel="Checking the folder…" />
      </form>
      <DirectoryBrowserDialog open={browsing} onOpenChange={setBrowsing} onSelect={(chosen) => setPath(chosen)} title="Choose the folder" description="Folders under the library bases this server allows." initialPath={path || null} />
    </Section>
  );
}

// --- a Sonara Storage location --------------------------------------------------------------------------------------

/** A bucket set up in Sonara Storage (administrators). */
export function StorageConnect({ provider, onBack, planId }: ConnectProps) {
  const [name, setName] = useState("");
  const [locationId, setLocationId] = useState("");
  const connect = useConnect(planId);
  const locations = useQuery({ queryKey: storageKeys.locations, queryFn: () => storageApi.locations(), retry: false });
  const remote = (locations.data?.items ?? []).filter((l) => l.provider.kind !== "local");
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (!locationId) return connect.setFailed("Choose the storage location to migrate from.");
    const shared = { name: name.trim() || undefined, storage_location_id: locationId };
    void connect.save({ adapter: provider.id, ...shared }, shared);
  };
  return (
    <Section id="wizard-connect" title={`Connect ${provider.name}`} description="Sonara only reads the location: it never moves or deletes anything in it.">
      <form className="grid gap-4" onSubmit={submit}>
        <NameField value={name} onChange={setName} placeholder={provider.name} />
        {locations.isPending ? (
          <LoadingRegion label="Loading storage locations">
            <ListSkeleton rows={2} />
          </LoadingRegion>
        ) : locations.isError ? (
          <ErrorState title="Couldn’t list the storage locations" error={locations.error} onRetry={() => void locations.refetch()} />
        ) : remote.length === 0 ? (
          <p className="text-sm">
            No bucket is set up in Sonara Storage yet. Add it under{" "}
            <Link href="/settings/storage" className="underline underline-offset-4">
              Settings, Storage
            </Link>
            , then come back.
          </p>
        ) : (
          <fieldset className="grid gap-2">
            <legend className="mb-1 text-sm font-medium">Storage location</legend>
            <RadioGroup value={locationId} onValueChange={setLocationId}>
              {remote.map((l) => (
                <label key={l.id} className="flex min-w-0 items-center gap-2 text-sm">
                  <RadioGroupItem value={l.id} aria-label={l.name} />
                  <span className="min-w-0">
                    <span className="font-medium">{l.name}</span>{" "}
                    <span className="break-all text-muted-foreground">
                      {l.provider.name}
                      {l.bucket ? ` · ${l.bucket}` : ""}
                      {l.enabled ? "" : " · turned off"}
                    </span>
                  </span>
                </label>
              ))}
            </RadioGroup>
          </fieldset>
        )}
        <Requirements provider={provider} />
        <Failure text={connect.failed} />
        <Actions onBack={onBack} busy={connect.busy || remote.length === 0} checking={connect.checking} />
      </form>
    </Section>
  );
}

// --- a module's source type -----------------------------------------------------------------------------------------

/** A module's source type: its own fields, plain ones as settings and secret ones in the encrypted credential. */
export function ModuleConnect({ provider, onBack, planId }: ConnectProps) {
  const fields = moduleFields(provider);
  const [name, setName] = useState("");
  const [config, setConfig] = useState<Record<string, string>>({});
  const connect = useConnect(planId);
  const submit = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const form = e.currentTarget;
    const plain: Record<string, string> = {};
    const secret: Record<string, string> = {};
    for (const f of fields) {
      const value = f.secret ? read(form, `config-${f.key}`) : (config[f.key] ?? "").trim();
      if (value) (f.secret ? secret : plain)[f.key] = value;
    }
    clearSecrets(form);
    const credential: CredentialInput | undefined = Object.keys(secret).length ? { kind: "token", extra: secret } : undefined;
    const shared = { name: name.trim() || undefined, settings: { config: plain }, credential };
    void connect.save({ adapter: provider.id, ...shared }, shared);
  };
  return (
    <Section id="wizard-connect" title={`Connect ${provider.name}`} description="A source type a module adds. Secret fields are stored encrypted on this server and never shown again.">
      <form className="grid gap-4" onSubmit={submit} autoComplete="off">
        <NameField value={name} onChange={setName} placeholder={provider.name} />
        {fields.map((f) => (
          <FormField key={f.key} label={f.label} optional={!f.required} hint={f.description ?? undefined}>
            {(control) => (f.secret ? <SecretInput {...control} name={`config-${f.key}`} required={f.required && !connect.created} /> : <Input {...control} value={config[f.key] ?? ""} onChange={(e) => setConfig((prev) => ({ ...prev, [f.key]: e.target.value }))} required={f.required} />)}
          </FormField>
        ))}
        <Requirements provider={provider} />
        <Failure text={connect.failed} />
        <Actions onBack={onBack} busy={connect.busy} checking={connect.checking} />
      </form>
    </Section>
  );
}

/** The connection form for a source type (null when this page has none for it: the start page lists it as unavailable). */
export function ConnectSource(props: ConnectProps): ReactNode {
  switch (connectForm(props.provider)) {
    case "upload":
      return <UploadConnect {...props} />;
    case "account":
      return <AccountConnect {...props} />;
    case "server":
      return <ServerConnect {...props} />;
    case "oauth":
      return <OAuthConnect {...props} />;
    case "folder":
      return <FolderConnect {...props} />;
    case "storage":
      return <StorageConnect {...props} />;
    case "module":
      return <ModuleConnect {...props} />;
    default:
      return null;
  }
}
