"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Check, PencilLine, Plus, Trash2, X } from "lucide-react";
import Link from "next/link";
import { useState, type FormEvent } from "react";
import { toast } from "sonner";
import { useRefreshCatalog } from "@/components/metadata/use-metadata-actions";
import { useTags } from "@/components/metadata/use-tags";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { tagsApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { Tag } from "@/lib/api/types";
import { PageIntro, SettingsSection } from "./settings-section";
import { RecycleBinNote } from "@/components/vault/recovery/bin-note";

function nameError(error: unknown, fallback: string): string {
  if (isApiError(error)) {
    if (error.status === 409) return error.message || "A tag with that name already exists.";
    const field = error.fieldErrors.name;
    if (field) return field.charAt(0).toUpperCase() + field.slice(1);
  }
  return errorMessage(error, fallback);
}

function TagRow({ tag, onDelete }: { tag: Tag; onDelete: () => void }) {
  const queryClient = useQueryClient();
  const refresh = useRefreshCatalog();
  const [editing, setEditing] = useState(false);
  const [name, setName] = useState(tag.name);
  const [error, setError] = useState<string | null>(null);
  const rename = useMutation({
    mutationFn: () => tagsApi.rename(tag.id, name.trim()),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.tags });
      void refresh();
      setEditing(false);
      toast.success("Tag renamed");
    },
    onError: (err) => setError(nameError(err, "Couldn’t rename the tag.")),
  });
  if (editing) {
    return (
      <li className="grid gap-1 px-3 py-2">
        <form
          noValidate
          className="flex min-w-0 items-center gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            if (!name.trim()) return setError("Give the tag a name.");
            rename.mutate();
          }}
        >
          <Input value={name} onChange={(e) => setName(e.target.value)} aria-label={`New name for ${tag.name}`} autoFocus maxLength={100} className="min-w-0 flex-1" aria-invalid={Boolean(error) || undefined} />
          <Button type="submit" size="icon-sm" aria-label="Save name" disabled={rename.isPending}>
            <Check aria-hidden />
          </Button>
          <Button
            type="button"
            size="icon-sm"
            variant="ghost"
            aria-label="Cancel"
            onClick={() => {
              setEditing(false);
              setName(tag.name);
              setError(null);
            }}
          >
            <X aria-hidden />
          </Button>
        </form>
        {error && (
          <p role="alert" className="text-[0.8rem] text-destructive">
            {error}
          </p>
        )}
      </li>
    );
  }
  return (
    <li className="flex min-w-0 items-center gap-2 px-3 py-2" data-testid="tag-row">
      <Link href={`/tags/${tag.id}`} className="min-w-0 flex-1 truncate text-sm font-medium hover:underline">
        {tag.name}
      </Link>
      <span className="shrink-0 font-mono text-xs text-muted-foreground">
        {tag.track_count.toLocaleString()} track{tag.track_count === 1 ? "" : "s"}
      </span>
      <Button size="icon-sm" variant="ghost" aria-label={`Rename ${tag.name}`} onClick={() => setEditing(true)}>
        <PencilLine aria-hidden />
      </Button>
      <Button size="icon-sm" variant="ghost" aria-label={`Delete ${tag.name}`} onClick={onDelete}>
        <Trash2 aria-hidden />
      </Button>
    </li>
  );
}

export function TagsManager() {
  const queryClient = useQueryClient();
  const refresh = useRefreshCatalog();
  const tags = useTags();
  const [name, setName] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [deleting, setDeleting] = useState<Tag | null>(null);
  const create = useMutation({
    mutationFn: () => tagsApi.create(name.trim()),
    onSuccess: (tag) => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.tags });
      setName("");
      setError(null);
      toast.success(`Created tag “${tag.name}”`);
    },
    onError: (err) => setError(nameError(err, "Couldn’t create the tag.")),
  });
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (!name.trim()) return setError("Give the tag a name.");
    create.mutate();
  };
  return (
    <div className="grid min-w-0 gap-6">
      <PageIntro title="Tags" description="Custom labels shared across the library, such as “road trip” or “needs a better copy”. Use them to browse and in smart playlist rules." />
      <SettingsSection title="New tag">
        <form noValidate onSubmit={submit}>
          <FormField label="Name" error={error}>
            {(control) => (
              <div className="flex min-w-0 gap-2">
                <Input {...control} value={name} onChange={(e) => setName(e.target.value)} maxLength={100} className="min-w-0 flex-1 sm:max-w-xs" />
                <Button type="submit" disabled={create.isPending}>
                  <Plus aria-hidden /> Create
                </Button>
              </div>
            )}
          </FormField>
        </form>
      </SettingsSection>
      <SettingsSection title="All tags" description="Renaming keeps the tag on its tracks. Deleting removes it from every track and from smart playlist rules that use it.">
        {tags.isPending ? (
          <ListSkeleton rows={3} />
        ) : tags.isError ? (
          <ErrorState error={tags.error} title="Couldn’t load tags" onRetry={() => void tags.refetch()} />
        ) : tags.data.items.length === 0 ? (
          <EmptyState title="No tags yet" description="Create one above, or from a track’s editor." />
        ) : (
          <ul className="divide-y rounded-xl border" aria-label="Tags">
            {tags.data.items.map((tag) => (
              <TagRow key={`${tag.id}-${tag.name}`} tag={tag} onDelete={() => setDeleting(tag)} />
            ))}
          </ul>
        )}
      </SettingsSection>
      {deleting && (
        <ConfirmDialog
          open
          onOpenChange={(o) => !o && setDeleting(null)}
          title={`Delete “${deleting.name}”?`}
          description={
            <>
              {`It is removed from ${deleting.track_count.toLocaleString()} track${deleting.track_count === 1 ? "" : "s"}. Smart playlists using it report an error until their rules are changed.`}
              <RecycleBinNote />
            </>
          }
          confirmLabel="Delete tag"
          destructive
          onConfirm={async () => {
            try {
              await tagsApi.remove(deleting.id);
              void queryClient.invalidateQueries({ queryKey: queryKeys.tags });
              void refresh();
              toast.success("Tag deleted");
            } catch (err) {
              toast.error(errorMessage(err, "Couldn’t delete the tag."));
              throw err;
            }
          }}
        />
      )}
    </div>
  );
}
