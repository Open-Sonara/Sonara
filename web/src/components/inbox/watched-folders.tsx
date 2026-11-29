"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FolderPlus, Pencil, Trash2 } from "lucide-react";
import { useState, type FormEvent } from "react";
import { toast } from "sonner";
import { SettingsSection } from "@/components/settings/settings-section";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { SelectField } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { PathText } from "@/components/ui/path-text";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { inboxApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { InboxFolder, InboxMode, InboxOperation, LibraryRoot } from "@/lib/api/types";
import { folderPathProblem, modeLabel, MODES, OPERATIONS } from "@/lib/inbox/inbox";
import type { FieldErrors } from "@/lib/utils/validation";

const INHERIT = "inherit";

function apiFieldErrors(error: unknown): FieldErrors {
  if (!isApiError(error)) return {};
  if (error.code === "path_not_allowed" || error.code === "conflict") return { path: error.message, ...error.fieldErrors };
  return error.fieldErrors;
}

function FolderDialog({ folder, destinations, onClose }: { folder: InboxFolder | null; destinations: LibraryRoot[]; onClose: () => void }) {
  const queryClient = useQueryClient();
  const [name, setName] = useState(folder?.name ?? "");
  const [path, setPath] = useState(folder?.path ?? "");
  const [create, setCreate] = useState(false);
  const [enabled, setEnabled] = useState(folder?.enabled ?? true);
  const [mode, setMode] = useState<InboxMode>(folder?.mode ?? "every_5_minutes");
  const [operation, setOperation] = useState<InboxOperation>(folder?.operation ?? "move");
  const [root, setRoot] = useState(folder?.default_root_id ?? INHERIT);
  const [errors, setErrors] = useState<FieldErrors>({});
  const save = useMutation({
    mutationFn: () => {
      const body = { name: name.trim(), enabled, mode, operation, default_root_id: root === INHERIT ? null : root };
      if (folder) return inboxApi.updateFolder(folder.id, path.trim() !== folder.path ? { ...body, path: path.trim(), create } : body);
      return inboxApi.createFolder({ ...body, path: path.trim(), create });
    },
    onSuccess: (saved) => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.inboxFolders });
      void queryClient.invalidateQueries({ queryKey: queryKeys.inboxAll });
      toast.success(folder ? `Saved “${saved.name}”.` : `Sonara now watches “${saved.name}”.`);
      onClose();
    },
    onError: (error) => {
      const fields = apiFieldErrors(error);
      setErrors(fields);
      if (Object.keys(fields).length === 0) toast.error(errorMessage(error, "Couldn’t save the folder."));
    },
  });
  const submit = (event: FormEvent) => {
    event.preventDefault();
    const next: FieldErrors = {};
    if (!name.trim()) next.name = "Give the folder a name.";
    const pathProblem = folderPathProblem(path);
    if (pathProblem) next.path = pathProblem;
    setErrors(next);
    if (Object.keys(next).length === 0) save.mutate();
  };
  const modeInfo = MODES.find((m) => m.value === mode);
  const operationInfo = OPERATIONS.find((o) => o.value === operation);
  return (
    <Dialog open onOpenChange={(open) => !open && !save.isPending && onClose()}>
      <DialogContent className="max-h-[92dvh] overflow-y-auto sm:max-w-lg" data-testid="watched-folder-dialog">
        <form onSubmit={submit} className="grid gap-4" noValidate>
          <DialogHeader>
            <DialogTitle>{folder ? "Edit watched folder" : "Watch another folder"}</DialogTitle>
            <DialogDescription>
              Music dropped here is handled like the inbox’s, with this folder’s own schedule, file operation and default library. Routing rules, templates, quarantine and the
              other inbox settings apply to every folder.
            </DialogDescription>
          </DialogHeader>
          <FormField label="Name" error={errors.name}>
            {(control) => <Input {...control} value={name} maxLength={100} onChange={(e) => setName(e.target.value)} />}
          </FormField>
          <FormField
            label="Folder"
            error={errors.path}
            hint="The path as the server sees it, inside the music locations (SONARA_LIBRARY_BASES), Sonara’s data folder or its downloads folder. It can’t overlap a library, the quarantine or another inbox folder."
          >
            {(control) => <Input {...control} value={path} className="font-mono" spellCheck={false} placeholder="/data/downloads/music" onChange={(e) => setPath(e.target.value)} />}
          </FormField>
          {(!folder || path.trim() !== folder.path) && (
            <div className="flex items-start gap-2">
              <Checkbox id="watched-folder-create" checked={create} onCheckedChange={(v) => setCreate(v === true)} className="mt-0.5" />
              <Label htmlFor="watched-folder-create" className="text-sm font-normal">
                Create the folder if it doesn’t exist
              </Label>
            </div>
          )}
          <SwitchRow
            className="py-0"
            title="Process automatically"
            description="Off: the folder is only handled when someone presses “Process now”."
            control={(p) => <Switch {...p} checked={enabled} onCheckedChange={setEnabled} />}
          />
          <FormField label="How often" hint={modeInfo?.description}>
            {(control) => <SelectField {...control} value={mode} onValueChange={setMode} options={MODES.map((m) => ({ value: m.value, label: m.label }))} />}
          </FormField>
          <FormField label="How files get into the library" hint={operationInfo?.description}>
            {(control) => <SelectField {...control} value={operation} onValueChange={setOperation} options={OPERATIONS.map((o) => ({ value: o.value, label: o.label }))} />}
          </FormField>
          <FormField label="Default library" error={errors.default_root_id} hint="Used when no routing rule matches (or a rule’s library can’t receive files).">
            {(control) => (
              <SelectField
                {...control}
                value={root}
                onValueChange={setRoot}
                options={[
                  { value: INHERIT, label: "The inbox’s default library" },
                  ...destinations.map((r) => ({ value: r.id, label: r.name })),
                  ...(root !== INHERIT && !destinations.some((r) => r.id === root) ? [{ value: root, label: "A library that can’t receive files" }] : []),
                ]}
              />
            )}
          </FormField>
          <DialogFooter>
            <Button type="button" variant="outline" onClick={onClose} disabled={save.isPending}>
              Cancel
            </Button>
            <Button type="submit" disabled={save.isPending}>
              {save.isPending ? "Saving…" : folder ? "Save" : "Watch folder"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

/** Settings → Inbox: extra folders Sonara watches, each with its own schedule, file operation and default library. */
export function WatchedFolders({ destinations }: { destinations: LibraryRoot[] }) {
  const queryClient = useQueryClient();
  const folders = useQuery({ queryKey: queryKeys.inboxFolders, queryFn: inboxApi.folders });
  const [editing, setEditing] = useState<InboxFolder | "new" | null>(null);
  const [removing, setRemoving] = useState<InboxFolder | null>(null);
  const remove = useMutation({
    mutationFn: (folder: InboxFolder) => inboxApi.deleteFolder(folder.id),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.inboxFolders });
      void queryClient.invalidateQueries({ queryKey: queryKeys.inboxAll });
      toast.success("Sonara no longer watches that folder. Its files are where they were.");
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t remove the folder.")),
  });
  const items = folders.data?.items ?? [];
  const libraryName = (id: string | null) => (id ? (destinations.find((r) => r.id === id)?.name ?? "A library that can’t receive files") : "The inbox’s default library");
  return (
    <SettingsSection
      title="Watched folders"
      description="Besides the inbox folder (SONARA_INBOX_DIR, set on the server), Sonara can watch more folders, for example a download client’s finished folder."
      footer={
        <Button type="button" variant="outline" onClick={() => setEditing("new")} disabled={items.length >= 50} data-testid="watched-folder-add">
          <FolderPlus aria-hidden /> Watch a folder…
        </Button>
      }
    >
      <div data-testid="watched-folders">
        {folders.isPending ? (
          <ListSkeleton rows={1} />
        ) : folders.isError ? (
          <ErrorState error={folders.error} title="Couldn’t load the watched folders" onRetry={() => void folders.refetch()} />
        ) : items.length === 0 ? (
          <EmptyState icon={FolderPlus} title="Only the inbox folder" description="Add a folder and Sonara handles music dropped there too." />
        ) : (
          <ul className="grid gap-2" aria-label="Watched folders">
            {items.map((folder) => (
              <li key={folder.id} className="grid min-w-0 gap-2 rounded-xl border bg-background/40 p-3 sm:grid-cols-[1fr_auto] sm:items-center" data-testid="watched-folder">
                <div className="grid min-w-0 gap-1">
                  <p className="text-sm font-medium break-words">{folder.name}</p>
                  <PathText path={folder.path} wrap />
                  <p className="text-xs text-muted-foreground">
                    {folder.enabled ? modeLabel(folder.mode) : "Only when someone presses “Process now”"} · {OPERATIONS.find((o) => o.value === folder.operation)?.label ?? folder.operation} ·{" "}
                    {libraryName(folder.default_root_id)}
                  </p>
                </div>
                <div className="flex gap-1">
                  <Button type="button" size="sm" variant="ghost" onClick={() => setEditing(folder)} aria-label={`Edit ${folder.name}`}>
                    <Pencil aria-hidden /> Edit
                  </Button>
                  <Button type="button" size="sm" variant="ghost" className="text-destructive" onClick={() => setRemoving(folder)} aria-label={`Stop watching ${folder.name}`}>
                    <Trash2 aria-hidden /> Remove
                  </Button>
                </div>
              </li>
            ))}
          </ul>
        )}
      </div>
      {editing && <FolderDialog folder={editing === "new" ? null : editing} destinations={destinations} onClose={() => setEditing(null)} />}
      <ConfirmDialog
        open={removing !== null}
        onOpenChange={(open) => !open && setRemoving(null)}
        title={`Stop watching “${removing?.name ?? ""}”?`}
        description="Sonara stops looking at the folder. Nothing in it is moved or deleted, and its imports stay in the journal (they can still be rolled back)."
        confirmLabel="Stop watching"
        destructive
        onConfirm={() => (removing ? remove.mutateAsync(removing) : undefined)}
      />
    </SettingsSection>
  );
}
