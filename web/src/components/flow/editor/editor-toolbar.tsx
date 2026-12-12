"use client";

import Link from "next/link";
import { AlertTriangle, ArrowLeft, Check, CloudOff, Copy, Ellipsis, FlaskConical, GitBranch, History, Keyboard, ListChecks, LoaderCircle, Maximize2, Minimize2, Pencil, Rocket } from "lucide-react";
import { useId, useState } from "react";
import { Button } from "@/components/ui/button";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuLabel, DropdownMenuSeparator, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage } from "@/lib/api/errors";
import type { FlowScope, FlowWorkflow } from "@/lib/flow/types";
import type { SaveStatus } from "./use-autosave";

const SCOPE_LABELS: Record<FlowScope, string> = { personal: "Personal", shared: "Shared", system: "System" };

function NameEditor({ name, readOnly, onRename }: { name: string; readOnly: boolean; onRename: (name: string) => Promise<void> }) {
  const [editing, setEditing] = useState(false);
  const [busy, setBusy] = useState(false);
  if (!editing || readOnly) {
    return (
      <h1 className="flex min-w-0 items-center gap-1 text-lg font-semibold tracking-tight">
        <span className="truncate">{name}</span>
        {!readOnly && (
          <Button type="button" size="icon-xs" variant="ghost" onClick={() => setEditing(true)} aria-label="Rename the workflow">
            <Pencil aria-hidden />
          </Button>
        )}
      </h1>
    );
  }
  const save = async (value: string) => {
    const next = value.trim();
    if (!next || next === name) {
      setEditing(false);
      return;
    }
    setBusy(true);
    try {
      await onRename(next);
      setEditing(false);
    } catch {
      // The caller showed the error; keep editing.
    } finally {
      setBusy(false);
    }
  };
  return (
    <Input
      defaultValue={name}
      autoFocus
      disabled={busy}
      aria-label="Workflow name"
      maxLength={200}
      className="h-8 w-full max-w-sm text-base font-semibold"
      onBlur={(e) => void save(e.currentTarget.value)}
      onKeyDown={(e) => {
        if (e.key === "Enter") void save(e.currentTarget.value);
        if (e.key === "Escape") setEditing(false);
      }}
    />
  );
}

function SaveIndicator({ status, dirty, error, onRetry }: { status: SaveStatus; dirty: boolean; error: unknown; onRetry: () => void }) {
  let content;
  if (status === "error") {
    content = (
      <span className="inline-flex items-center gap-1 text-destructive" title={errorMessage(error)}>
        <CloudOff className="size-3.5" aria-hidden /> Couldn’t save
        <button type="button" className="underline underline-offset-2" onClick={onRetry}>
          Try again
        </button>
      </span>
    );
  } else if (status === "conflict") {
    content = (
      <span className="inline-flex items-center gap-1 text-destructive">
        <CloudOff className="size-3.5" aria-hidden /> Couldn’t save
      </span>
    );
  } else if (status === "saving" || dirty) {
    content = (
      <span className="inline-flex items-center gap-1 text-muted-foreground">
        <LoaderCircle className="size-3.5 animate-spin" aria-hidden /> Saving…
      </span>
    );
  } else {
    content = (
      <span className="inline-flex items-center gap-1 text-muted-foreground">
        <Check className="size-3.5" aria-hidden /> Saved
      </span>
    );
  }
  return (
    <span className="text-xs" role="status" aria-live="polite">
      {content}
    </span>
  );
}

/**
 * The editor's top bar: back to the list, name (inline rename), scope and state, save status, problems, history,
 * test run, publish and the on/off switch (which needs a published version).
 */
export function EditorToolbar({
  workflow,
  readOnly,
  canToggle,
  saveStatus,
  saveError,
  dirty,
  onRetrySave,
  publishing,
  onPublish,
  onEnable,
  onRename,
  onDuplicate,
  onTest,
  onShowProblems,
  problemCount,
  errorCount,
  ruleReason,
  onEditAsRule,
  onShortcuts,
  onVersions,
  fullscreen,
  onFullscreen,
}: {
  workflow: FlowWorkflow;
  readOnly: boolean;
  /** Turning it on and off is for the owner and Flow administrators. */
  canToggle: boolean;
  saveStatus: SaveStatus;
  saveError: unknown;
  dirty: boolean;
  onRetrySave: () => void;
  publishing: boolean;
  onPublish: () => void;
  onEnable: (enabled: boolean) => void;
  onRename: (name: string) => Promise<void>;
  onDuplicate: () => void;
  onTest: () => void;
  onShowProblems: () => void;
  problemCount: number;
  errorCount: number;
  ruleReason: string | null;
  onEditAsRule: () => void;
  onShortcuts: () => void;
  /** Sonara Vault: the workflow's published versions (compare, restore into the draft); absent without `vault.use`. */
  onVersions?: () => void;
  fullscreen: boolean;
  onFullscreen: () => void;
}) {
  const enableId = useId();
  const noVersion = workflow.version === null;
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
      <Button asChild size="icon-sm" variant="ghost" aria-label="All workflows">
        <Link href="/flow">
          <ArrowLeft aria-hidden />
        </Link>
      </Button>
      <div className="grid min-w-0 flex-1 basis-56 gap-0.5">
        <NameEditor name={workflow.name} readOnly={readOnly} onRename={onRename} />
        <div className="flex flex-wrap items-center gap-1.5">
          <ToneBadge tone="neutral">{SCOPE_LABELS[workflow.scope]}</ToneBadge>
          {workflow.suspended ? (
            <ToneBadge tone="bad">Suspended</ToneBadge>
          ) : workflow.enabled ? (
            <ToneBadge tone="good">On</ToneBadge>
          ) : (
            <ToneBadge tone="neutral">Off</ToneBadge>
          )}
          <span className="text-xs text-muted-foreground">{noVersion ? "Not published yet" : `Version ${workflow.version}${workflow.has_draft_changes || dirty ? " · draft has changes" : ""}`}</span>
          {!readOnly && <SaveIndicator status={saveStatus} dirty={dirty} error={saveError} onRetry={onRetrySave} />}
        </div>
      </div>

      <div className="flex flex-wrap items-center gap-1.5">
        <Button type="button" size="sm" variant="ghost" onClick={onShowProblems} title="Problems and warnings">
          {errorCount > 0 ? <AlertTriangle className="text-destructive" aria-hidden /> : <ListChecks aria-hidden />}
          <span className="sr-only sm:not-sr-only">Problems</span> <span className="tabular-nums">{problemCount}</span>
        </Button>
        <Button asChild size="sm" variant="ghost">
          <Link href={`/flow/${workflow.id}/runs`}>
            <History aria-hidden /> <span className="hidden sm:inline">History</span>
          </Link>
        </Button>
        {!readOnly && (
          <>
            <Button type="button" size="sm" variant="outline" onClick={onTest}>
              <FlaskConical aria-hidden /> Test run
            </Button>
            <Button type="button" size="sm" onClick={onPublish} disabled={publishing || saveStatus === "conflict"}>
              {publishing ? <LoaderCircle className="animate-spin" aria-hidden /> : <Rocket aria-hidden />}
              {publishing ? "Publishing…" : "Publish"}
            </Button>
          </>
        )}
        <div
          className="flex items-center gap-1.5 pl-1"
          title={noVersion ? "Publish a version first: the published version is what runs." : !canToggle ? "Only its owner and Flow administrators turn it on or off." : undefined}
        >
          <Switch
            id={enableId}
            checked={workflow.enabled}
            disabled={readOnly || noVersion || !canToggle}
            onCheckedChange={onEnable}
            aria-describedby={noVersion ? `${enableId}-hint` : undefined}
            data-testid="flow-editor-enabled"
          />
          <label htmlFor={enableId} className="text-sm">
            On
          </label>
          {noVersion && (
            <span id={`${enableId}-hint`} className="sr-only">
              Publish a version first.
            </span>
          )}
        </div>
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <Button type="button" size="icon-sm" variant="ghost" aria-label="More workflow actions">
              <Ellipsis aria-hidden />
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end" className="w-64">
            {!readOnly && (
              <>
                {ruleReason === null ? (
                  <DropdownMenuItem onSelect={onEditAsRule}>
                    <ListChecks aria-hidden /> Edit as rule
                  </DropdownMenuItem>
                ) : (
                  <DropdownMenuLabel className="text-xs font-normal text-muted-foreground">
                    The simple rule form can’t show this workflow. {ruleReason}
                  </DropdownMenuLabel>
                )}
                <DropdownMenuItem onSelect={onDuplicate}>
                  <Copy aria-hidden /> Duplicate workflow
                </DropdownMenuItem>
                <DropdownMenuSeparator />
              </>
            )}
            {onVersions && (
              <DropdownMenuItem onSelect={onVersions}>
                <GitBranch aria-hidden /> Versions…
              </DropdownMenuItem>
            )}
            <DropdownMenuItem onSelect={onFullscreen}>
              {fullscreen ? <Minimize2 aria-hidden /> : <Maximize2 aria-hidden />} {fullscreen ? "Leave full screen" : "Full screen"}
            </DropdownMenuItem>
            <DropdownMenuItem onSelect={onShortcuts}>
              <Keyboard aria-hidden /> Keyboard shortcuts
            </DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
        <Button type="button" size="icon-sm" variant="ghost" onClick={onFullscreen} aria-label={fullscreen ? "Leave full screen" : "Full screen"} aria-pressed={fullscreen} className="hidden md:inline-flex">
          {fullscreen ? <Minimize2 aria-hidden /> : <Maximize2 aria-hidden />}
        </Button>
      </div>
    </div>
  );
}
