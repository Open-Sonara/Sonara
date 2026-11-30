"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Cloud, FolderOpen, FolderPlus, MoreHorizontal, Pencil, Plus, RefreshCw, ScanSearch, Trash2 } from "lucide-react";
import Link from "next/link";
import { useState, type FormEvent } from "react";
import { toast } from "sonner";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { ListTextarea, SelectField } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { PathText } from "@/components/ui/path-text";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { Skeleton } from "@/components/ui/skeleton";
import { Label } from "@/components/ui/label";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { libraryApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { LibraryRoot } from "@/lib/api/types";
import type { FieldErrors } from "@/lib/utils/validation";
import { useStartScan } from "@/components/library/scan-controls";
import { useAuth } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { storageApi, storageKeys } from "@/lib/storage/api";
import { flavorLabel, isRemoteRoot, rootPlace } from "@/lib/storage/location-display";
import { DirectoryBrowserDialog } from "./directory-browser-dialog";
import { RootHealthSummary, RootStorageSummary, rootHealthProblem } from "./root-health";

function apiFieldErrors(error: unknown): FieldErrors {
  if (!isApiError(error)) return {};
  if (error.code === "path_not_allowed" || error.code === "conflict") {
    return { path: error.message, ...error.fieldErrors };
  }
  return error.fieldErrors;
}

function joinPath(parent: string, name: string): string {
  return `${parent.replace(/\/+$/, "")}/${name.replace(/^\/+/, "")}`;
}

// ---------------------------------------------------------------------------
// Add dialog

type AddMode = "existing" | "create";

/** A friendlier reason for the server's path errors (the overlap rule surprises people with one music mount). */
export function explainPathError(message: string): string {
  if (/overlap/i.test(message)) {
    return "This is inside (or contains) a library folder you already added, and libraries can’t overlap. Use a separate folder next to your music, for example for downloads: with Docker, mount another folder at /data/obtained and add it to SONARA_LIBRARY_BASES (as /data/music,/data/obtained).";
  }
  return message;
}

function AddRootDialog({ open, onOpenChange }: { open: boolean; onOpenChange: (open: boolean) => void }) {
  const { user } = useAuth();
  const canStorage = hasPermission(user, "storage.manage");
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-lg">
        {open && (canStorage ? <AddRootChooser onDone={() => onOpenChange(false)} /> : <AddRootForm onDone={() => onOpenChange(false)} />)}
      </DialogContent>
    </Dialog>
  );
}

type AddWhere = "server" | "storage";

/** Phase 31: a library is a folder on this server (as before) or a storage location (for people who manage storage). */
function AddRootChooser({ onDone }: { onDone: () => void }) {
  const [where, setWhere] = useState<AddWhere>("server");
  return (
    <div className="grid gap-4">
      <DialogHeader>
        <DialogTitle>Add a library</DialogTitle>
        <DialogDescription>Music in a folder on this server, or in a storage location such as an S3 bucket.</DialogDescription>
      </DialogHeader>
      <RadioGroup value={where} onValueChange={(v) => setWhere(v as AddWhere)} className="grid gap-2 sm:grid-cols-2" aria-label="Where the music is" data-testid="add-library-where">
        {([
          ["server", "A folder on this server", "Existing music, or a new folder Sonara manages."],
          ["storage", "A storage location", "Music in a bucket or share added under Storage."],
        ] as const).map(([value, title, desc]) => (
          <Label
            key={value}
            htmlFor={`where-${value}`}
            className="flex cursor-pointer items-start gap-3 rounded-xl border p-3 has-[[data-state=checked]]:border-brand has-[[data-state=checked]]:bg-brand/5"
          >
            <RadioGroupItem id={`where-${value}`} value={value} className="mt-0.5" />
            <span className="grid gap-0.5">
              <span className="text-sm font-medium">{title}</span>
              <span className="text-xs font-normal text-muted-foreground">{desc}</span>
            </span>
          </Label>
        ))}
      </RadioGroup>
      {where === "server" ? <AddRootForm onDone={onDone} showHeader={false} /> : <StorageRootForm onDone={onDone} />}
    </div>
  );
}

/** A library on an enabled storage location that doesn't hold another library (POST /library/roots with storage_location_id). */
function StorageRootForm({ onDone }: { onDone: () => void }) {
  const queryClient = useQueryClient();
  const locations = useQuery({ queryKey: storageKeys.locations, queryFn: () => storageApi.locations() });
  const [locationId, setLocationId] = useState<string | null>(null);
  const [name, setName] = useState("");
  const [errors, setErrors] = useState<FieldErrors>({});
  const all = locations.data?.items ?? [];
  const candidates = all.filter((l) => l.enabled && !l.library_root);
  const disabled = all.filter((l) => !l.enabled && !l.library_root).length;
  const chosen = candidates.find((l) => l.id === locationId) ?? null;
  const create = useMutation({
    mutationFn: () => storageApi.addLibraryRoot({ storage_location_id: chosen?.id ?? "", name: name.trim() }),
    onSuccess: (root) => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.libraryRoots });
      void queryClient.invalidateQueries({ queryKey: storageKeys.locations });
      void queryClient.invalidateQueries({ queryKey: queryKeys.setupSummary });
      toast.success(`Added “${root.name}”. Sonara indexes it in the background.`);
      onDone();
    },
    onError: (error) => {
      const fields = apiFieldErrors(error);
      setErrors(fields);
      if (Object.keys(fields).length === 0) toast.error(errorMessage(error, "Couldn’t add the library."));
    },
  });
  if (locations.isPending) return <Skeleton className="h-32" />;
  if (locations.isError) return <ErrorState error={locations.error} title="Couldn’t load storage locations" onRetry={() => void locations.refetch()} />;
  if (candidates.length === 0) {
    return (
      <div className="grid gap-4" data-testid="no-free-locations">
        <EmptyState
          icon={Cloud}
          title="No storage location is free"
          description={
            disabled > 0
              ? "Only enabled locations that don’t hold another library can be used. Enable a location (it needs a passing connection test) or add a new one."
              : "Only enabled locations that don’t hold another library can be used. Add a storage location first."
          }
          action={
            <Button asChild>
              <Link href="/settings/storage/locations/new">
                <Plus aria-hidden /> Add a storage location
              </Link>
            </Button>
          }
        />
        <DialogFooter>
          <Button type="button" variant="outline" onClick={onDone}>
            Cancel
          </Button>
        </DialogFooter>
      </div>
    );
  }
  return (
    <form
      className="grid gap-4"
      noValidate
      onSubmit={(e) => {
        e.preventDefault();
        const next: FieldErrors = {};
        if (!chosen) next.storage_location_id = "Choose a storage location.";
        if (!name.trim()) next.name = "Give the library a name.";
        setErrors(next);
        if (Object.keys(next).length === 0) create.mutate();
      }}
    >
      <FormField label="Storage location" error={errors.storage_location_id} hint="Enabled locations that don’t hold another library. A general-purpose location becomes a music library.">
        {(control) => (
          <SelectField
            {...control}
            value={locationId ?? ""}
            placeholder="Choose a location"
            onValueChange={(id) => {
              setLocationId(id);
              const l = candidates.find((x) => x.id === id);
              if (l && !name.trim()) setName(l.name);
            }}
            options={candidates.map((l) => ({
              value: l.id,
              label: `${l.name} · ${flavorLabel(l.provider.kind, l.provider.flavor)}${l.purpose === "general" ? " · general storage" : ""}`,
            }))}
          />
        )}
      </FormField>
      <FormField label="Name" error={errors.name}>
        {(control) => <Input {...control} value={name} onChange={(e) => setName(e.target.value)} placeholder="Music on R2" autoComplete="off" />}
      </FormField>
      {chosen && chosen.mode === "read_only" && (
        <p className="text-xs text-muted-foreground">The location is read-only, so Sonara never writes there: no tag edits, moves or downloads into it.</p>
      )}
      <p className="text-xs text-muted-foreground">
        Not listed?{" "}
        <Link href="/settings/storage/locations/new" className="font-medium underline underline-offset-4">
          Add a storage location
        </Link>
        .
      </p>
      <DialogFooter>
        <Button type="button" variant="outline" onClick={onDone}>
          Cancel
        </Button>
        <Button type="submit" disabled={create.isPending}>
          {create.isPending ? "Adding…" : "Add library"}
        </Button>
      </DialogFooter>
    </form>
  );
}

function AddRootForm({ onDone, showHeader = true }: { onDone: () => void; showHeader?: boolean }) {
  const queryClient = useQueryClient();
  const [mode, setMode] = useState<AddMode>("existing");
  const [name, setName] = useState("");
  const [path, setPath] = useState("");
  const [folderName, setFolderName] = useState("");
  const [readOnly, setReadOnly] = useState(true);
  const [managed, setManaged] = useState(false);
  const [errors, setErrors] = useState<FieldErrors>({});
  const [browserOpen, setBrowserOpen] = useState(false);

  const create = useMutation({
    mutationFn: libraryApi.createRoot,
    onSuccess: (root) => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.libraryRoots });
      void queryClient.invalidateQueries({ queryKey: queryKeys.setupStatus });
      void queryClient.invalidateQueries({ queryKey: queryKeys.setupSummary });
      toast.success(`Added “${root.name}”`);
      onDone();
    },
    onError: (error) => {
      const fields = apiFieldErrors(error);
      if (fields.path) fields.path = explainPathError(fields.path);
      if (mode === "create" && fields.path) fields.folder_name = fields.path;
      setErrors(fields);
      if (Object.keys(fields).length === 0) toast.error(errorMessage(error, "Couldn’t add the folder."));
    },
  });

  const submit = (event: FormEvent) => {
    event.preventDefault();
    const next: FieldErrors = {};
    if (!name.trim()) next.name = "Give the library a name.";
    if (!path.trim()) next.path = mode === "create" ? "Choose where to create the folder." : "Choose a folder.";
    if (mode === "create") {
      if (!folderName.trim()) next.folder_name = "Name the new folder.";
      else if (/[\\/]|^\.\.?$/.test(folderName.trim())) next.folder_name = "Use a single folder name without slashes.";
    }
    setErrors(next);
    if (Object.keys(next).length > 0) return;
    const isCreate = mode === "create";
    create.mutate({
      name: name.trim(),
      path: isCreate ? joinPath(path.trim(), folderName.trim()) : path.trim(),
      read_only: isCreate ? false : readOnly,
      managed: isCreate ? true : !readOnly && managed,
      enabled: true,
      excluded_patterns: [],
      create: isCreate,
    });
  };

  return (
    <form onSubmit={submit} className="grid gap-4" noValidate>
      {showHeader && (
        <DialogHeader>
          <DialogTitle>Add a library folder</DialogTitle>
          <DialogDescription>Point Sonara at music you already have, or create an empty folder for music Sonara will acquire.</DialogDescription>
        </DialogHeader>
      )}

      <RadioGroup value={mode} onValueChange={(v) => { setMode(v as AddMode); setErrors({}); }} className="grid gap-2 sm:grid-cols-2" aria-label="Kind of library folder">
        {([
          ["existing", "Existing music", "Use a folder that already holds music."],
          ["create", "New managed library", "Create an empty folder Sonara organises."],
        ] as const).map(([value, title, desc]) => (
          <Label
            key={value}
            htmlFor={`mode-${value}`}
            className="flex cursor-pointer items-start gap-3 rounded-xl border p-3 has-[[data-state=checked]]:border-brand has-[[data-state=checked]]:bg-brand/5"
          >
            <RadioGroupItem id={`mode-${value}`} value={value} className="mt-0.5" />
            <span className="grid gap-0.5">
              <span className="text-sm font-medium">{title}</span>
              <span className="text-xs font-normal text-muted-foreground">{desc}</span>
            </span>
          </Label>
        ))}
      </RadioGroup>

      <FormField label="Name" error={errors.name}>
        {(control) => (
          <Input {...control} value={name} onChange={(e) => setName(e.target.value)} placeholder={mode === "create" ? "Acquired music" : "Main library"} autoComplete="off" />
        )}
      </FormField>

      <FormField
        label={mode === "create" ? "Create inside" : "Folder"}
        error={errors.path}
        hint={
          mode === "create"
            ? "Must be a writable folder inside an allowed location, and not inside another library folder."
            : "Must be inside an allowed location and must not overlap another library folder."
        }
      >
        {(control) => (
          <div className="flex gap-2">
            <Input {...control} className="font-mono" value={path} onChange={(e) => setPath(e.target.value)} placeholder="/data/music" spellCheck={false} autoComplete="off" />
            <Button type="button" variant="outline" onClick={() => setBrowserOpen(true)}>
              <FolderOpen aria-hidden /> Browse
            </Button>
          </div>
        )}
      </FormField>

      {mode === "create" ? (
        <FormField
          label="New folder name"
          error={errors.folder_name}
          hint={path && folderName ? <>Will create <span className="font-mono text-foreground">{joinPath(path, folderName)}</span></> : undefined}
        >
          {(control) => <Input {...control} value={folderName} onChange={(e) => setFolderName(e.target.value)} placeholder="Acquired" autoComplete="off" />}
        </FormField>
      ) : (
        <div className="grid rounded-xl border px-4">
          <SwitchRow
            title="Read-only"
            description="Sonara never writes to this folder: no tag edits, no moves, no downloads into it."
            control={(p) => (
              <Switch
                {...p}
                checked={readOnly}
                onCheckedChange={(on) => {
                  setReadOnly(on);
                  if (on) setManaged(false);
                }}
              />
            )}
          />
          <SwitchRow
            className="border-t"
            title="Managed"
            description={readOnly ? "Turn off read-only to let Sonara manage this folder." : "Sonara may place acquired music here using your organization template."}
            disabled={readOnly}
            control={(p) => <Switch {...p} checked={managed} disabled={readOnly} onCheckedChange={setManaged} />}
          />
        </div>
      )}

      <DialogFooter>
        <Button type="button" variant="outline" onClick={onDone}>
          Cancel
        </Button>
        <Button type="submit" disabled={create.isPending}>
          {create.isPending ? "Adding…" : mode === "create" ? "Create library" : "Add folder"}
        </Button>
      </DialogFooter>

      <DirectoryBrowserDialog
        open={browserOpen}
        onOpenChange={setBrowserOpen}
        requireWritable={mode === "create"}
        title={mode === "create" ? "Where should the new folder go?" : "Choose your music folder"}
        initialPath={path || null}
        onSelect={(selected) => {
          setPath(selected);
          if (!name.trim() && mode === "existing") {
            const last = selected.split("/").filter(Boolean).pop();
            if (last) setName(last.charAt(0).toUpperCase() + last.slice(1));
          }
        }}
      />
    </form>
  );
}

// ---------------------------------------------------------------------------
// Edit dialog

function EditRootDialog({ root, onOpenChange }: { root: LibraryRoot | null; onOpenChange: (open: boolean) => void }) {
  return (
    <Dialog open={Boolean(root)} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-lg">{root && <EditRootForm root={root} onDone={() => onOpenChange(false)} />}</DialogContent>
    </Dialog>
  );
}

function EditRootForm({ root, onDone }: { root: LibraryRoot; onDone: () => void }) {
  const queryClient = useQueryClient();
  const [name, setName] = useState(root.name);
  const [readOnly, setReadOnly] = useState(root.read_only);
  const [managed, setManaged] = useState(root.managed);
  const [enabled, setEnabled] = useState(root.enabled);
  const [patterns, setPatterns] = useState(root.excluded_patterns);
  const [errors, setErrors] = useState<FieldErrors>({});

  const update = useMutation({
    mutationFn: () =>
      libraryApi.updateRoot(root.id, {
        name: name.trim(),
        read_only: readOnly,
        managed: !readOnly && managed,
        enabled,
        excluded_patterns: patterns,
      }),
    onSuccess: (saved) => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.libraryRoots });
      void queryClient.invalidateQueries({ queryKey: queryKeys.setupSummary });
      toast.success(`Saved “${saved.name}”`);
      onDone();
    },
    onError: (error) => {
      const fields = apiFieldErrors(error);
      setErrors(fields);
      toast.error(errorMessage(error, "Couldn’t save the folder."));
    },
  });

  return (
    <form
      className="grid gap-4"
      noValidate
      onSubmit={(e) => {
        e.preventDefault();
        if (!name.trim()) {
          setErrors({ name: "Give the library a name." });
          return;
        }
        update.mutate();
      }}
    >
      <DialogHeader>
        <DialogTitle>Edit library folder</DialogTitle>
        <DialogDescription className={isRemoteRoot(root) ? undefined : "font-mono"}>{rootPlace(root)}</DialogDescription>
      </DialogHeader>
      <FormField label="Name" error={errors.name}>
        {(control) => <Input {...control} value={name} onChange={(e) => setName(e.target.value)} />}
      </FormField>
      <div className="grid rounded-xl border px-4">
        <SwitchRow
          title="Enabled"
          description="Disabled folders are kept but skipped by scans."
          control={(p) => <Switch {...p} checked={enabled} onCheckedChange={setEnabled} />}
        />
        <SwitchRow
          className="border-t"
          title="Read-only"
          description="Sonara never writes to this folder."
          control={(p) => (
            <Switch
              {...p}
              checked={readOnly}
              onCheckedChange={(on) => {
                setReadOnly(on);
                if (on) setManaged(false);
              }}
            />
          )}
        />
        <SwitchRow
          className="border-t"
          title="Managed"
          description={readOnly ? "Turn off read-only to allow management." : "Sonara may place acquired music here."}
          disabled={readOnly}
          control={(p) => <Switch {...p} checked={managed} disabled={readOnly} onCheckedChange={setManaged} />}
        />
      </div>
      {errors.managed && <p role="alert" className="text-[0.8rem] text-destructive">{errors.managed}</p>}
      <FormField label="Excluded patterns" optional error={errors.excluded_patterns} hint="One glob pattern per line, in addition to the server-wide exclusions.">
        {(control) => <ListTextarea {...control} className="min-h-20 font-mono text-sm" value={patterns} onValueChange={setPatterns} spellCheck={false} />}
      </FormField>
      <DialogFooter>
        <Button type="button" variant="outline" onClick={onDone}>
          Cancel
        </Button>
        <Button type="submit" disabled={update.isPending}>
          {update.isPending ? "Saving…" : "Save changes"}
        </Button>
      </DialogFooter>
    </form>
  );
}

// ---------------------------------------------------------------------------
// Manager

export function LibraryRootsManager({ canManage = true }: { canManage?: boolean }) {
  const queryClient = useQueryClient();
  const roots = useQuery({ queryKey: queryKeys.libraryRoots, queryFn: libraryApi.roots });
  const [adding, setAdding] = useState(false);
  const [editing, setEditing] = useState<LibraryRoot | null>(null);
  const [removing, setRemoving] = useState<LibraryRoot | null>(null);
  const { user } = useAuth();
  const canScan = hasPermission(user, "library.scan");
  const canStorage = hasPermission(user, "storage.manage");
  const startScan = useStartScan();

  const remove = async (root: LibraryRoot) => {
    try {
      await libraryApi.deleteRoot(root.id);
      void queryClient.invalidateQueries({ queryKey: queryKeys.libraryRoots });
      void queryClient.invalidateQueries({ queryKey: queryKeys.setupStatus });
      void queryClient.invalidateQueries({ queryKey: queryKeys.setupSummary });
      toast.success(`Removed “${root.name}” from Sonara. No files were deleted.`);
    } catch (error) {
      toast.error(errorMessage(error, "Couldn’t remove the folder."));
      throw error;
    }
  };

  return (
    <div className="grid gap-4">
      {roots.isPending ? (
        <ListSkeleton rows={2} />
      ) : roots.isError ? (
        <ErrorState error={roots.error} title="Couldn’t load library folders" onRetry={() => void roots.refetch()} />
      ) : roots.data.items.length === 0 ? (
        <EmptyState
          icon={FolderPlus}
          title="No library folders yet"
          description="Add the folder where your music lives. Sonara can also create an empty folder for music it acquires."
          action={
            canManage && (
              <Button onClick={() => setAdding(true)}>
                <Plus aria-hidden /> Add a library folder
              </Button>
            )
          }
        />
      ) : (
        <>
          <ul className="grid gap-2" aria-label="Library folders">
            {roots.data.items.map((root) => {
              const remote = isRemoteRoot(root);
              // A remote folder has no path on this server: its health is the storage location's.
              const problem = remote ? null : rootHealthProblem(root.health);
              return (
                <li key={root.id} className="grid min-w-0 gap-2 rounded-xl border bg-card p-4">
                  <div className="flex items-start gap-3">
                    {remote ? (
                      <Cloud className="mt-0.5 size-5 shrink-0 text-muted-foreground" aria-hidden />
                    ) : (
                      <FolderOpen className="mt-0.5 size-5 shrink-0 text-muted-foreground" aria-hidden />
                    )}
                    <div className="grid min-w-0 flex-1 gap-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="font-medium">{root.name}</span>
                        {root.read_only && <Badge variant="secondary">Read-only</Badge>}
                        {root.managed && <Badge variant="secondary">Managed</Badge>}
                        {!root.enabled && <Badge variant="outline">Disabled</Badge>}
                      </div>
                      {!remote && <PathText path={root.path} wrap />}
                      <RootStorageSummary root={root} linkLocation={canStorage} />
                      {!remote && <RootHealthSummary health={root.health} readOnly={root.read_only} />}
                      {problem && <p className="text-xs text-destructive">{problem}</p>}
                    </div>
                    {canManage && (
                      <DropdownMenu>
                        <DropdownMenuTrigger asChild>
                          <Button variant="ghost" size="icon-sm" aria-label={`Actions for ${root.name}`}>
                            <MoreHorizontal aria-hidden />
                          </Button>
                        </DropdownMenuTrigger>
                        <DropdownMenuContent align="end">
                          {canScan && (
                            <>
                              <DropdownMenuItem disabled={!root.enabled} onSelect={() => startScan.mutate({ rootId: root.id, kind: "incremental" })}>
                                <ScanSearch aria-hidden /> Scan now
                              </DropdownMenuItem>
                              <DropdownMenuItem disabled={!root.enabled} onSelect={() => startScan.mutate({ rootId: root.id, kind: "full" })}>
                                <RefreshCw aria-hidden /> Full rescan
                              </DropdownMenuItem>
                            </>
                          )}
                          <DropdownMenuItem onSelect={() => setEditing(root)}>
                            <Pencil aria-hidden /> Edit
                          </DropdownMenuItem>
                          <DropdownMenuItem variant="destructive" onSelect={() => setRemoving(root)}>
                            <Trash2 aria-hidden /> Remove from Sonara
                          </DropdownMenuItem>
                        </DropdownMenuContent>
                      </DropdownMenu>
                    )}
                  </div>
                </li>
              );
            })}
          </ul>
          {canManage && (
            <Button variant="outline" className="justify-self-start" onClick={() => setAdding(true)}>
              <Plus aria-hidden /> Add another folder
            </Button>
          )}
        </>
      )}

      {canManage && (
        <>
          <AddRootDialog open={adding} onOpenChange={setAdding} />
          <EditRootDialog root={editing} onOpenChange={(open) => !open && setEditing(null)} />
          <ConfirmDialog
            open={Boolean(removing)}
            onOpenChange={(open) => !open && setRemoving(null)}
            title={`Remove “${removing?.name ?? ""}”?`}
            description="Sonara will forget this folder. Your files stay exactly where they are; nothing is deleted from disk."
            confirmLabel="Remove folder"
            destructive
            onConfirm={() => (removing ? remove(removing) : undefined)}
          />
        </>
      )}
    </div>
  );
}
