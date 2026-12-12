"use client";

/**
 * Sonara Vault (Phase 40), W1: backup policies (`/vault/policies`, vault.manage): the policies with their schedule,
 * next run, last result and 3-2-1 state; run now (with the estimate), export, delete; import a policy file (it comes
 * back turned off, to review); and the eight official profiles ("Use" makes an editable policy from one).
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { DatabaseBackup, FileDown, FileUp, Plus, ShieldCheck, Trash2 } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { EmptyState } from "@/components/ui/states";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { opsKeys, vaultApi } from "@/lib/vault/api";
import { fileSlug, policyFileContent, saveTextFile } from "@/lib/vault/download";
import { formatCount, formatInZone } from "@/lib/vault/format";
import { CHECK_STATUS_LABELS, label, PROTECTION_TARGET_LABELS, ROLE_LABELS } from "@/lib/vault/labels";
import type { OfficialProfile, PolicyImportReview, VaultDestination, VaultPolicy } from "@/lib/vault/types";
import { formatRelativeTime } from "@/lib/utils/format";
import { BackUpNowDialog } from "./back-up-now";
import { Badge, CheckList, QueryState, Section, VaultPage } from "./shared";

export function policyState(policy: Pick<VaultPolicy, "enabled" | "needs_review">): { text: string; tone: "good" | "warning" | "neutral" } {
  if (policy.needs_review) return { text: "Needs review", tone: "warning" };
  return policy.enabled ? { text: "On", tone: "good" } : { text: "Off", tone: "neutral" };
}

function PolicyRow({ policy, onRun, onExport, onDelete }: { policy: VaultPolicy; onRun: () => void; onExport: () => void; onDelete: () => void }) {
  const state = policyState(policy);
  const last = policy.state.last_success_at;
  const failed = policy.state.last_failure_at && (!last || Date.parse(policy.state.last_failure_at) > Date.parse(last));
  return (
    <li className="grid gap-2 rounded-lg border p-3 text-sm" data-testid="vault-policy-row">
      <div className="flex flex-wrap items-center gap-2">
        <Link href={`/vault/policies/${policy.id}`} className="font-medium underline-offset-4 hover:underline">
          {policy.name}
        </Link>
        <Badge tone={state.tone}>{state.text}</Badge>
        {policy.assessment?.met && (
          <Badge tone={policy.assessment.met === "met" ? "good" : policy.assessment.met === "not_met" ? "bad" : "neutral"}>
            {label(PROTECTION_TARGET_LABELS, policy.protection_target).split(":")[0]}: {label(CHECK_STATUS_LABELS, policy.assessment.met).toLowerCase()}
          </Badge>
        )}
      </div>
      <p className="text-muted-foreground">
        {policy.schedule_description}
        {policy.enabled && !policy.needs_review && policy.next_run_at ? ` · next ${formatInZone(policy.next_run_at, policy.timezone)} (${policy.timezone})` : ""}
      </p>
      <p className="text-muted-foreground">
        {last ? `Last success ${formatRelativeTime(last)}` : "No successful backup yet"}
        {failed ? ` · last run failed ${formatRelativeTime(policy.state.last_failure_at)}` : ""}
        {` · ${formatCount(policy.points.total)} recovery points`}
        {` · ${policy.destinations.map((d) => d.name ?? "a removed destination").join(", ") || "no destinations"}`}
      </p>
      <div className="flex flex-wrap gap-2">
        <Button size="sm" variant="outline" onClick={onRun} data-testid="policy-run">
          <DatabaseBackup aria-hidden /> Run now
        </Button>
        <Button size="sm" variant="outline" asChild>
          <Link href={`/vault/policies/${policy.id}`}>Edit</Link>
        </Button>
        <Button size="sm" variant="outline" onClick={onExport}>
          <FileDown aria-hidden /> Export
        </Button>
        <Button size="sm" variant="ghost" onClick={onDelete} aria-label={`Delete ${policy.name}`}>
          <Trash2 aria-hidden /> Delete
        </Button>
      </div>
    </li>
  );
}

function ImportReview({ review }: { review: PolicyImportReview }) {
  const notes = [...review.turned_off, ...review.stripped, ...review.ignored];
  return (
    <div className="grid gap-2 text-sm">
      <ul className="list-disc pl-5 text-muted-foreground">
        {notes.map((n) => (
          <li key={`${n.field}-${n.message}`}>{n.message}</li>
        ))}
      </ul>
      {review.destinations.length > 0 && (
        <p>
          The exported policy used: {review.destinations.map((d) => d.label.toLowerCase()).join("; ")}. Choose matching destinations here.
        </p>
      )}
    </div>
  );
}

function ImportDialog({ open, onOpenChange }: { open: boolean; onOpenChange: (open: boolean) => void }) {
  const queryClient = useQueryClient();
  const router = useRouter();
  const [content, setContent] = useState<unknown>(null);
  const [fileError, setFileError] = useState<string | null>(null);
  const [name, setName] = useState("");
  const [result, setResult] = useState<{ policy: VaultPolicy; review: PolicyImportReview } | null>(null);
  const run = useMutation({
    mutationFn: () => vaultApi.importPolicy(content, name.trim() || undefined),
    onSuccess: async (answer) => {
      setResult(answer);
      await queryClient.invalidateQueries({ queryKey: opsKeys.policies });
    },
    onError: (error) => setFileError(isApiError(error) && Object.keys(error.fields).length ? Object.values(error.fields).flat().join(" ") : errorMessage(error, "The policy couldn’t be imported.")),
  });
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>Import a policy</DialogTitle>
          <DialogDescription>From a Sonara backup policy file. It comes in turned off, without destinations, so you can review it first.</DialogDescription>
        </DialogHeader>
        {result ? (
          <div className="grid gap-3">
            <p className="text-sm font-medium">“{result.policy.name}” was imported.</p>
            <ImportReview review={result.review} />
          </div>
        ) : (
          <>
            <FormField label="Policy file" error={fileError}>
              {(c) => (
                <Input
                  {...c}
                  type="file"
                  accept="application/json,.json"
                  onChange={async (e) => {
                    setFileError(null);
                    setContent(null);
                    const file = e.target.files?.[0];
                    if (!file) return;
                    if (file.size > 64 * 1024) {
                      setFileError("A policy file can be at most 64 KB.");
                      return;
                    }
                    try {
                      setContent(policyFileContent(JSON.parse(await file.text())));
                    } catch {
                      setFileError("This file isn’t JSON.");
                    }
                  }}
                />
              )}
            </FormField>
            <FormField label="Name" optional hint="Leave empty to use the name in the file.">
              {(c) => <Input {...c} value={name} maxLength={100} onChange={(e) => setName(e.target.value)} />}
            </FormField>
          </>
        )}
        <DialogFooter>
          {result ? (
            <Button onClick={() => router.push(`/vault/policies/${result.policy.id}`)}>Review the policy</Button>
          ) : (
            <>
              <Button variant="outline" onClick={() => onOpenChange(false)}>
                Cancel
              </Button>
              <Button onClick={() => run.mutate()} disabled={content === null || run.isPending}>
                <FileUp aria-hidden /> {run.isPending ? "Importing…" : "Import"}
              </Button>
            </>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/** Whether the chosen destinations meet a profile's requirements, as far as the website can tell (the server decides). */
export function profileShortfalls(profile: OfficialProfile, chosen: VaultDestination[]): string[] {
  const out: string[] = [];
  for (const r of profile.requirements) {
    if (r.key === "count" && chosen.length < (r.min ?? 1)) out.push(r.label);
    if (r.key === "encrypted" && chosen.some((d) => d.encryption === "none")) out.push(r.label);
    if (r.key === "independent" && !chosen.some((d) => d.role === "independent")) out.push(r.label);
  }
  return out;
}

function UseProfileDialog({ profile, destinations, onOpenChange }: { profile: OfficialProfile; destinations: VaultDestination[]; onOpenChange: (open: boolean) => void }) {
  const queryClient = useQueryClient();
  const router = useRouter();
  const [chosen, setChosen] = useState<string[]>([]);
  const [name, setName] = useState("");
  const enabled = destinations.filter((d) => d.enabled);
  const shortfalls = profileShortfalls(
    profile,
    enabled.filter((d) => chosen.includes(d.id)),
  );
  const use = useMutation({
    mutationFn: () => vaultApi.useProfile(profile.key, { destination_ids: chosen, ...(name.trim() ? { name: name.trim() } : {}) }),
    onSuccess: async (policy) => {
      toast.success(`“${policy.name}” was created from ${profile.name}.`);
      await queryClient.invalidateQueries({ queryKey: opsKeys.policies });
      router.push(`/vault/policies/${policy.id}`);
    },
    onError: (error) => toast.error(errorMessage(error, "The policy couldn’t be created.")),
  });
  return (
    <Dialog open onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>Use {profile.name}</DialogTitle>
          <DialogDescription>{profile.description}</DialogDescription>
        </DialogHeader>
        <CheckList
          legend="Destinations"
          hint={
            <ul className="list-disc pl-5">
              {profile.requirements.map((r) => (
                <li key={r.key}>{r.label}</li>
              ))}
            </ul>
          }
          options={enabled.map((d) => ({ value: d.id, label: d.name, hint: `${label(ROLE_LABELS, d.role)} · ${d.encryption === "none" ? "not encrypted" : "encrypted"}` }))}
          chosen={chosen}
          onChange={setChosen}
        />
        {enabled.length === 0 && (
          <p className="text-sm text-muted-foreground">
            No destinations are turned on. <Link href="/vault/destinations" className="underline underline-offset-4">Add a destination</Link> first.
          </p>
        )}
        {chosen.length > 0 && shortfalls.length > 0 && <p className="text-sm text-muted-foreground">Still needed: {shortfalls.join("; ").toLowerCase()}.</p>}
        <FormField label="Name" optional hint={`Leave empty to call it ${profile.name}.`}>
          {(c) => <Input {...c} value={name} maxLength={100} onChange={(e) => setName(e.target.value)} />}
        </FormField>
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button onClick={() => use.mutate()} disabled={chosen.length === 0 || use.isPending}>
            {use.isPending ? "Creating…" : "Create the policy"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function Profiles({ destinations }: { destinations: VaultDestination[] }) {
  const query = useQuery({ queryKey: opsKeys.profiles, queryFn: vaultApi.profiles });
  const [using, setUsing] = useState<OfficialProfile | null>(null);
  return (
    <QueryState query={query} label="Loading the official profiles" errorTitle="Couldn’t load the official profiles">
      {(data) => (
        <>
          <ul className="grid gap-3 lg:grid-cols-2" data-testid="vault-profiles">
            {data.items.map((p) => (
              <li key={p.key} className="grid content-start gap-2 rounded-2xl border bg-card p-4 text-sm">
                <p className="font-medium">{p.name}</p>
                <p className="text-muted-foreground">{p.summary}</p>
                {p.requirements.length > 0 && <p className="text-muted-foreground">Needs: {p.requirements.map((r) => r.label.toLowerCase()).join("; ")}.</p>}
                {p.dependencies.length > 0 && (
                  <div className="text-muted-foreground">
                    <p>A recovery also needs what a backup can’t hold:</p>
                    <ul className="list-disc pl-5">
                      {p.dependencies.map((d) => (
                        <li key={d}>{d}</li>
                      ))}
                    </ul>
                  </div>
                )}
                {p.policies.length > 0 && (
                  <p className="text-muted-foreground">
                    In use:{" "}
                    {p.policies.map((pol, i) => (
                      <span key={pol.id}>
                        {i > 0 && ", "}
                        <Link href={`/vault/policies/${pol.id}`} className="underline-offset-4 hover:underline">
                          {pol.name}
                        </Link>
                        {pol.customized ? " (changed)" : ""}
                      </span>
                    ))}
                  </p>
                )}
                <div>
                  {p.usable ? (
                    <Button size="sm" variant="outline" onClick={() => setUsing(p)}>
                      Use
                    </Button>
                  ) : p.settings_link ? (
                    <Button size="sm" variant="outline" asChild>
                      <Link href={p.settings_link.href}>Set it in Vault settings</Link>
                    </Button>
                  ) : null}
                </div>
              </li>
            ))}
          </ul>
          {using && <UseProfileDialog profile={using} destinations={destinations} onOpenChange={(o) => !o && setUsing(null)} />}
        </>
      )}
    </QueryState>
  );
}

function PoliciesBody() {
  const queryClient = useQueryClient();
  const policies = useQuery({ queryKey: opsKeys.policies, queryFn: vaultApi.policies });
  const destinations = useQuery({ queryKey: opsKeys.destinations, queryFn: vaultApi.destinations });
  const [running, setRunning] = useState<string | null>(null);
  const [deleting, setDeleting] = useState<VaultPolicy | null>(null);
  const [importing, setImporting] = useState(false);
  const exportPolicy = async (policy: VaultPolicy) => {
    try {
      const file = await vaultApi.exportPolicy(policy.id);
      saveTextFile(`${fileSlug(policy.name)}.sonara-backup-policy.json`, `${JSON.stringify(file.content, null, 2)}\n`, "application/json");
    } catch (error) {
      toast.error(errorMessage(error, "The policy couldn’t be exported."));
    }
  };
  return (
    <div className="grid gap-8">
      <Section
        id="policies"
        title="Policies"
        description="A policy says what is backed up, where, when and for how long it is kept."
        action={
          <div className="flex flex-wrap gap-2">
            <Button variant="outline" onClick={() => setImporting(true)}>
              <FileUp aria-hidden /> Import
            </Button>
            <Button asChild>
              <Link href="/vault/policies/new" data-testid="policy-new">
                <Plus aria-hidden /> New policy
              </Link>
            </Button>
          </div>
        }
      >
        <QueryState query={policies} label="Loading policies" errorTitle="Couldn’t load the policies">
          {(data) =>
            data.items.length === 0 ? (
              <EmptyState icon={ShieldCheck} title="No policies yet" description="Start from one of the official profiles below, or make your own." />
            ) : (
              <ul className="grid gap-2">
                {data.items.map((p) => (
                  <PolicyRow key={p.id} policy={p} onRun={() => setRunning(p.id)} onExport={() => void exportPolicy(p)} onDelete={() => setDeleting(p)} />
                ))}
              </ul>
            )
          }
        </QueryState>
      </Section>
      <Section id="profiles" title="Official profiles" description="Ready-made policies for common needs. Using one makes a policy you can change.">
        <Profiles destinations={destinations.data?.items ?? []} />
      </Section>
      {running && policies.data && <BackUpNowDialog open onOpenChange={(o) => !o && setRunning(null)} policies={policies.data.items} policyId={running} />}
      {importing && <ImportDialog open onOpenChange={setImporting} />}
      <ConfirmDialog
        open={deleting !== null}
        onOpenChange={(o) => !o && setDeleting(null)}
        title={`Delete “${deleting?.name ?? ""}”?`}
        description={`Its schedule stops. Its ${formatCount(deleting?.points.total ?? 0)} recovery points stay and can still be restored; the policy’s retention rules keep applying to them.`}
        confirmLabel="Delete policy"
        destructive
        onConfirm={async () => {
          if (!deleting) return;
          try {
            const result = await vaultApi.deletePolicy(deleting.id);
            toast.success(`Policy deleted. ${formatCount(result.points_kept)} recovery points kept.`);
          } catch (error) {
            toast.error(errorMessage(error, "The policy couldn’t be deleted."));
            throw error;
          }
          await queryClient.invalidateQueries({ queryKey: opsKeys.policies });
        }}
      />
    </div>
  );
}

export function PoliciesPage() {
  return (
    <VaultPage permission="vault.manage">
      <PoliciesBody />
    </VaultPage>
  );
}
