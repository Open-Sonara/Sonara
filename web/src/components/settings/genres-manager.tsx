"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Ban, CheckCheck, Merge, MoreHorizontal, PencilLine, Plus, Search, Tags, Trash2, X } from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useEffect, useMemo, useState, type FormEvent } from "react";
import { toast } from "sonner";
import { FormAlert } from "@/components/auth/form-alert";
import { GenrePicker, useGenres } from "@/components/metadata/genre-picker";
import { useRefreshCatalog } from "@/components/metadata/use-metadata-actions";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { ErrorState, ListSkeleton } from "@/components/ui/states";
import { Textarea } from "@/components/ui/textarea";
import { genresApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { Genre } from "@/lib/api/types";
import { buildGenreTree, descendantIds, filterTree, flattenTree, matchesGenre, needsReview, parentChoices, type GenreNode } from "@/lib/metadata/genre-tree";
import { cn } from "@/lib/utils";
import { PageIntro, SettingsSection } from "./settings-section";
import { RecycleBinNote } from "@/components/vault/recovery/bin-note";

const NO_PARENT = "__none";

function sentence(message: string): string {
  return message ? message.charAt(0).toUpperCase() + message.slice(1) : message;
}

function useGenreMutationHelpers() {
  const queryClient = useQueryClient();
  const refresh = useRefreshCatalog();
  return () => {
    void queryClient.invalidateQueries({ queryKey: queryKeys.genres });
    void refresh();
  };
}

// ---------------------------------------------------------------------------
// Create / edit

function GenreFormDialog({ genre, genres, open, onOpenChange }: { genre: Genre | null; genres: Genre[]; open: boolean; onOpenChange: (open: boolean) => void }) {
  const after = useGenreMutationHelpers();
  const [name, setName] = useState(genre?.name ?? "");
  const [parent, setParent] = useState(genre?.parent_id ?? NO_PARENT);
  const [description, setDescription] = useState(genre?.description ?? "");
  const [errors, setErrors] = useState<Record<string, string>>({});
  const choices = useMemo(() => parentChoices(genres, genre?.id ?? null), [genres, genre]);
  const options = [{ value: NO_PARENT, label: "None (top level)" }, ...choices.map((c) => ({ value: c.id, label: `${" ".repeat(c.depth - 1)}${c.label}` }))];

  const save = useMutation({
    mutationFn: () => {
      const parentId = parent === NO_PARENT ? null : parent;
      const desc = description.trim() || null;
      if (!genre) return genresApi.create({ name: name.trim(), parent_id: parentId, description: desc });
      const body: Parameters<typeof genresApi.update>[1] = {};
      if (name.trim() !== genre.name) body.name = name.trim();
      if (parentId !== genre.parent_id) body.parent_id = parentId;
      if (desc !== (genre.description ?? null)) body.description = desc;
      return genresApi.update(genre.id, body);
    },
    onSuccess: (saved) => {
      after();
      toast.success(genre ? `Saved “${saved.name}”` : `Created “${saved.name}”`);
      onOpenChange(false);
    },
    onError: (error) => {
      if (isApiError(error) && Object.keys(error.fields).length) {
        const fields = error.fieldErrors;
        setErrors({ name: fields.name ? sentence(fields.name) : "", parent: fields.parent_id ? sentence(fields.parent_id) : "", description: fields.description ? sentence(fields.description) : "", form: "" });
      } else if (isApiError(error) && error.status === 409) setErrors({ name: error.message });
      else setErrors({ form: errorMessage(error, "Couldn’t save the genre.") });
    },
  });

  const submit = (event: FormEvent) => {
    event.preventDefault();
    const next: Record<string, string> = {};
    if (!name.trim()) next.name = "Give the genre a name.";
    else if (name.trim().length > 100) next.name = "Up to 100 characters.";
    setErrors(next);
    if (Object.keys(next).length === 0) save.mutate();
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-lg">
        <form noValidate onSubmit={submit} className="grid gap-4">
          <DialogHeader>
            <DialogTitle>{genre ? `Edit “${genre.name}”` : "New genre"}</DialogTitle>
            <DialogDescription>
              {genre
                ? "Renaming keeps the old name as an alias, so files tagged with it still land here."
                : "Tracks already tagged with this name (in any spelling) join it straight away."}
            </DialogDescription>
          </DialogHeader>
          <FormAlert>{errors.form}</FormAlert>
          <FormField label="Name" error={errors.name || null}>
            {(control) => <Input {...control} value={name} onChange={(e) => setName(e.target.value)} autoFocus maxLength={100} />}
          </FormField>
          <FormField label="Parent genre" error={errors.parent || null} hint="Up to four levels deep. A genre can’t sit under one of its own sub-genres.">
            {(control) => <SelectField {...control} value={parent} onValueChange={setParent} options={options} />}
          </FormField>
          <FormField label="Description" optional error={errors.description || null}>
            {(control) => <Textarea {...control} value={description} onChange={(e) => setDescription(e.target.value)} maxLength={2000} className="min-h-20" />}
          </FormField>
          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
              Cancel
            </Button>
            <Button type="submit" disabled={save.isPending}>
              {save.isPending ? "Saving…" : genre ? "Save" : "Create genre"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

// ---------------------------------------------------------------------------
// Aliases

function AliasesDialog({ genre, open, onOpenChange }: { genre: Genre; open: boolean; onOpenChange: (open: boolean) => void }) {
  const after = useGenreMutationHelpers();
  const [alias, setAlias] = useState("");
  const [error, setError] = useState<string | null>(null);
  const add = useMutation({
    mutationFn: () => genresApi.addAlias(genre.id, alias.trim()),
    onSuccess: () => {
      after();
      setAlias("");
      setError(null);
    },
    onError: (err) => setError(isApiError(err) && err.fieldErrors.alias ? sentence(err.fieldErrors.alias) : errorMessage(err, "Couldn’t add that spelling.")),
  });
  const remove = useMutation({
    mutationFn: (spelling: string) => genresApi.removeAlias(spelling),
    onSuccess: () => after(),
    onError: (err) => toast.error(errorMessage(err, "Couldn’t remove that spelling.")),
  });
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>Other spellings of “{genre.name}”</DialogTitle>
          <DialogDescription>
            Tags with any of these spellings are filed under {genre.name}. Spellings are compared without case, accents, spaces or punctuation, so they’re
            shown in that form (e.g. “hiphoprap”).
          </DialogDescription>
        </DialogHeader>
        {genre.aliases.length === 0 ? (
          <p className="text-sm text-muted-foreground">No other spellings yet.</p>
        ) : (
          <ul className="flex flex-wrap gap-1.5" aria-label="Spellings">
            {genre.aliases.map((a) => (
              <li key={a}>
                <span className="inline-flex h-7 items-center gap-1 rounded-full border bg-muted/50 pl-2.5 pr-1 font-mono text-xs">
                  {a}
                  <button
                    type="button"
                    onClick={() => remove.mutate(a)}
                    disabled={remove.isPending}
                    className="grid size-5 place-items-center rounded-full text-muted-foreground outline-none hover:bg-accent hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring"
                    aria-label={`Remove spelling ${a}`}
                  >
                    <X className="size-3" aria-hidden />
                  </button>
                </span>
              </li>
            ))}
          </ul>
        )}
        <form
          noValidate
          className="grid gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            if (!alias.trim()) return setError("Type a spelling to add.");
            add.mutate();
          }}
        >
          <FormField label="Add a spelling" error={error}>
            {(control) => (
              <div className="flex gap-2">
                <Input {...control} value={alias} onChange={(e) => setAlias(e.target.value)} placeholder="e.g. Hip Hop/Rap" maxLength={120} className="min-w-0 flex-1" />
                <Button type="submit" variant="outline" disabled={add.isPending}>
                  <Plus aria-hidden /> Add
                </Button>
              </div>
            )}
          </FormField>
        </form>
        <DialogFooter>
          <Button type="button" onClick={() => onOpenChange(false)}>
            Done
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

// ---------------------------------------------------------------------------
// Merge

function MergeGenresDialog({ genre, genres, open, onOpenChange }: { genre: Genre; genres: Genre[]; open: boolean; onOpenChange: (open: boolean) => void }) {
  const after = useGenreMutationHelpers();
  const [sources, setSources] = useState<string[]>([]);
  const [error, setError] = useState<string | null>(null);
  const exclude = useMemo(() => [...descendantIds(genres, genre.id)], [genres, genre.id]);
  const names = sources.map((id) => genres.find((g) => g.id === id)?.name ?? "a genre");
  const merge = useMutation({
    mutationFn: () => genresApi.merge(genre.id, sources),
    onSuccess: () => {
      after();
      toast.success(`Merged ${names.length} genre${names.length === 1 ? "" : "s"} into “${genre.name}”`);
      onOpenChange(false);
    },
    onError: (err) => setError(isApiError(err) && err.fieldErrors.source_ids ? sentence(err.fieldErrors.source_ids) : errorMessage(err, "Couldn’t merge the genres.")),
  });
  return (
    <Dialog open={open} onOpenChange={(o) => !merge.isPending && onOpenChange(o)}>
      <DialogContent className="sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>Merge into “{genre.name}”</DialogTitle>
          <DialogDescription>Pick genres that are really {genre.name}. Their tracks, sub-genres and spellings move here and their names become aliases.</DialogDescription>
        </DialogHeader>
        <FormAlert>{error}</FormAlert>
        <GenrePicker value={sources} onChange={setSources} max={100} label="genres to merge" exclude={exclude} />
        {sources.length > 0 && (
          <p role="note" className="rounded-xl border border-destructive/40 bg-destructive/10 p-3 text-sm">
            <span className="font-medium">This can’t be undone.</span> {names.join(", ")} will be deleted after their tracks move to {genre.name}.
          </p>
        )}
        <DialogFooter>
          <Button type="button" variant="outline" onClick={() => onOpenChange(false)} disabled={merge.isPending}>
            Cancel
          </Button>
          <Button type="button" variant="destructive" disabled={sources.length === 0 || merge.isPending} onClick={() => merge.mutate()}>
            {merge.isPending ? "Merging…" : "Merge permanently"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

// ---------------------------------------------------------------------------
// Rows

type RowDialog = { kind: "edit" | "aliases" | "merge" | "delete"; genre: Genre };

function GenreRow({ node, highlighted, onAction, onReviewed }: { node: GenreNode; highlighted: boolean; onAction: (d: RowDialog) => void; onReviewed: (g: Genre) => void }) {
  const review = needsReview(node);
  const deleteBlocked = node.is_system ? "Built-in genres can’t be deleted; rename or merge them instead." : node.children.length > 0 ? "Move or delete its sub-genres first." : null;
  return (
    <li
      id={`genre-${node.id}`}
      className={cn("flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1 px-3 py-2", highlighted && "bg-brand/10")}
      style={{ paddingLeft: `${0.75 + (node.depth - 1) * 1.25}rem` }}
      data-testid="genre-row"
      aria-label={node.name}
    >
      <div className="grid min-w-0 flex-1 basis-40 gap-0.5">
        <div className="flex min-w-0 flex-wrap items-center gap-1.5">
          <Link href={`/genres/${node.id}`} className="truncate rounded-sm text-sm font-medium outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring">
            {node.name}
          </Link>
          {node.is_system && <Badge variant="outline">Built-in</Badge>}
          {review && <span className="rounded-full border border-warning/40 bg-warning/10 px-1.5 py-px text-[0.65rem] font-medium text-warning">New from your tags</span>}
        </div>
        <p className="truncate text-xs text-muted-foreground">
          {node.track_count.toLocaleString()} track{node.track_count === 1 ? "" : "s"}
          {node.aliases.length > 0 && ` · ${node.aliases.length} other spelling${node.aliases.length === 1 ? "" : "s"}`}
        </p>
      </div>
      <div className="flex shrink-0 items-center gap-1">
        {review && (
          <Button size="sm" variant="outline" onClick={() => onReviewed(node)}>
            <CheckCheck aria-hidden /> Mark reviewed
          </Button>
        )}
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <Button size="icon-sm" variant="ghost" aria-label={`Actions for ${node.name}`}>
              <MoreHorizontal aria-hidden />
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end" className="w-56">
            <DropdownMenuItem onSelect={() => onAction({ kind: "edit", genre: node })}>
              <PencilLine aria-hidden /> Rename or move…
            </DropdownMenuItem>
            <DropdownMenuItem onSelect={() => onAction({ kind: "aliases", genre: node })}>
              <Tags aria-hidden /> Other spellings…
            </DropdownMenuItem>
            <DropdownMenuItem onSelect={() => onAction({ kind: "merge", genre: node })}>
              <Merge aria-hidden /> Merge others into this…
            </DropdownMenuItem>
            <DropdownMenuSeparator />
            <DropdownMenuItem variant="destructive" disabled={Boolean(deleteBlocked)} onSelect={() => onAction({ kind: "delete", genre: node })}>
              <Trash2 aria-hidden /> Delete…
            </DropdownMenuItem>
            {deleteBlocked && <p className="px-2 pb-1.5 text-xs text-muted-foreground">{deleteBlocked}</p>}
          </DropdownMenuContent>
        </DropdownMenu>
      </div>
    </li>
  );
}

function IgnoredSpellings({ ignored }: { ignored: string[] }) {
  const after = useGenreMutationHelpers();
  const [spelling, setSpelling] = useState("");
  const [error, setError] = useState<string | null>(null);
  const add = useMutation({
    mutationFn: () => genresApi.ignore(spelling.trim()),
    onSuccess: () => {
      after();
      setSpelling("");
      setError(null);
      toast.success("Spelling ignored");
    },
    onError: (err) => setError(isApiError(err) && err.fieldErrors.alias ? sentence(err.fieldErrors.alias) : errorMessage(err, "Couldn’t ignore that spelling.")),
  });
  const remove = useMutation({
    mutationFn: (s: string) => genresApi.removeAlias(s),
    onSuccess: () => {
      after();
      toast.success("Spelling no longer ignored; tracks tagged with it are re-classified.");
    },
    onError: (err) => toast.error(errorMessage(err, "Couldn’t remove that spelling.")),
  });
  return (
    <SettingsSection
      id="ignored-spellings"
      title="Ignored spellings"
      description="Genre tags with these spellings are skipped (placeholders such as “unknown” or “misc”, and the spellings of genres you deleted). Remove one to bring it back."
    >
      {ignored.length === 0 ? (
        <p className="text-sm text-muted-foreground">Nothing is ignored.</p>
      ) : (
        <ul className="flex flex-wrap gap-1.5" aria-label="Ignored spellings">
          {ignored.map((s) => (
            <li key={s}>
              <span className="inline-flex h-7 items-center gap-1 rounded-full border bg-muted/50 pl-2.5 pr-1 font-mono text-xs">
                {s}
                <button
                  type="button"
                  disabled={remove.isPending}
                  onClick={() => remove.mutate(s)}
                  className="grid size-5 place-items-center rounded-full text-muted-foreground outline-none hover:bg-accent hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring"
                  aria-label={`Stop ignoring ${s}`}
                >
                  <X className="size-3" aria-hidden />
                </button>
              </span>
            </li>
          ))}
        </ul>
      )}
      <form
        noValidate
        onSubmit={(e) => {
          e.preventDefault();
          if (!spelling.trim()) return setError("Type a spelling to ignore.");
          add.mutate();
        }}
      >
        <FormField label="Ignore a spelling" error={error} hint="Tracks tagged only with it become uncategorized.">
          {(control) => (
            <div className="flex gap-2">
              <Input {...control} value={spelling} onChange={(e) => setSpelling(e.target.value)} placeholder="e.g. Other" maxLength={120} className="min-w-0 flex-1 sm:max-w-xs" />
              <Button type="submit" variant="outline" disabled={add.isPending}>
                <Ban aria-hidden /> Ignore
              </Button>
            </div>
          )}
        </FormField>
      </form>
    </SettingsSection>
  );
}

// ---------------------------------------------------------------------------
// Page

export function GenresManager() {
  const genres = useGenres();
  const router = useRouter();
  const params = useSearchParams();
  const after = useGenreMutationHelpers();
  const filter = params.get("filter") === "review" ? "review" : "all";
  const highlight = params.get("genre");
  const [query, setQuery] = useState("");
  const [creating, setCreating] = useState(false);
  const [dialog, setDialog] = useState<RowDialog | null>(null);
  const [ignoredNotice, setIgnoredNotice] = useState<{ name: string; spellings: string[] } | null>(null);
  const items = useMemo(() => genres.data?.items ?? [], [genres.data]);
  const tree = useMemo(() => buildGenreTree(items), [items]);
  const rows = useMemo(
    () => flattenTree(filterTree(tree, (n) => matchesGenre(n, query) && (filter === "all" || needsReview(n)))),
    [tree, query, filter],
  );
  const reviewCount = items.filter(needsReview).length;
  // Keep the dialog's genre fresh after edits (e.g. alias changes).
  const dialogGenre = dialog ? (items.find((g) => g.id === dialog.genre.id) ?? dialog.genre) : null;

  useEffect(() => {
    if (highlight && genres.isSuccess) document.getElementById(`genre-${highlight}`)?.scrollIntoView({ block: "center" });
  }, [highlight, genres.isSuccess]);

  const reviewed = useMutation({
    mutationFn: (g: Genre) => genresApi.update(g.id, { needs_review: false }),
    onSuccess: (g) => {
      after();
      toast.success(`“${g.name}” marked as reviewed`);
    },
    onError: (err) => toast.error(errorMessage(err, "Couldn’t update the genre.")),
  });

  const setFilter = (value: string) => router.replace(value === "review" ? "/settings/genres?filter=review" : "/settings/genres", { scroll: false });

  return (
    <div className="grid min-w-0 gap-6">
      <PageIntro
        title="Genres"
        description="The genre list tags are sorted into. Spellings are merged automatically; unknown genres found in your files are added and flagged for review."
        actions={
          <Button onClick={() => setCreating(true)}>
            <Plus aria-hidden /> New genre
          </Button>
        }
      />
      {ignoredNotice && (
        <div role="status" className="flex items-start gap-3 rounded-xl border border-warning/40 bg-warning/10 p-3 text-sm">
          <p className="min-w-0 flex-1">
            Deleted “{ignoredNotice.name}”.{" "}
            {ignoredNotice.spellings.length > 0 ? (
              <>
                Your files are tagged with{" "}
                <span className="font-mono">{ignoredNotice.spellings.join(", ")}</span>, so {ignoredNotice.spellings.length === 1 ? "that spelling is" : "those spellings are"} now
                ignored instead of recreating the genre. Remove {ignoredNotice.spellings.length === 1 ? "it" : "them"} from Ignored spellings below to bring{" "}
                {ignoredNotice.spellings.length === 1 ? "it" : "them"} back.
              </>
            ) : (
              "No files were tagged with it, so nothing needed to be ignored."
            )}
          </p>
          <Button size="icon-sm" variant="ghost" aria-label="Dismiss" onClick={() => setIgnoredNotice(null)}>
            <X aria-hidden />
          </Button>
        </div>
      )}
      <SettingsSection title="Genre list" description="Counts are tracks tagged with that exact genre.">
        <div className="flex min-w-0 flex-wrap items-center gap-2">
          <div className="relative min-w-0 flex-1 basis-48">
            <Search className="pointer-events-none absolute left-2.5 top-1/2 size-4 -translate-y-1/2 text-muted-foreground" aria-hidden />
            <Input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Find a genre" aria-label="Find a genre" className="pl-8" />
          </div>
          <SelectField
            aria-label="Show"
            className="w-56"
            value={filter}
            onValueChange={setFilter}
            options={[
              { value: "all", label: "All genres" },
              { value: "review", label: `New from your tags (${reviewCount})` },
            ]}
          />
        </div>
        {genres.isPending ? (
          <ListSkeleton rows={6} />
        ) : genres.isError ? (
          <ErrorState error={genres.error} title="Couldn’t load genres" onRetry={() => void genres.refetch()} />
        ) : rows.length === 0 ? (
          <p className="py-6 text-center text-sm text-muted-foreground">{filter === "review" ? "Nothing needs review." : `No genre matches “${query}”.`}</p>
        ) : (
          <ul className="divide-y rounded-xl border" aria-label="Genre list">
            {rows.map((node) => (
              <GenreRow key={node.id} node={node} highlighted={node.id === highlight} onAction={setDialog} onReviewed={(g) => reviewed.mutate(g)} />
            ))}
          </ul>
        )}
      </SettingsSection>
      {genres.data && <IgnoredSpellings ignored={genres.data.ignored} />}

      {creating && <GenreFormDialog genre={null} genres={items} open onOpenChange={setCreating} />}
      {dialog?.kind === "edit" && dialogGenre && <GenreFormDialog key={dialogGenre.id} genre={dialogGenre} genres={items} open onOpenChange={(o) => !o && setDialog(null)} />}
      {dialog?.kind === "aliases" && dialogGenre && <AliasesDialog genre={dialogGenre} open onOpenChange={(o) => !o && setDialog(null)} />}
      {dialog?.kind === "merge" && dialogGenre && <MergeGenresDialog genre={dialogGenre} genres={items} open onOpenChange={(o) => !o && setDialog(null)} />}
      {dialog?.kind === "delete" && dialogGenre && (
        <ConfirmDialog
          open
          onOpenChange={(o) => !o && setDialog(null)}
          title={`Delete “${dialogGenre.name}”?`}
          description={
            <>
              {`Its ${dialogGenre.track_count.toLocaleString()} track${dialogGenre.track_count === 1 ? "" : "s"} lose this genre. Spellings your files use are added to the ignored list so the next scan doesn’t recreate it.`}
              <RecycleBinNote />
            </>
          }
          confirmLabel="Delete genre"
          destructive
          onConfirm={async () => {
            try {
              const result = await genresApi.remove(dialogGenre.id);
              setIgnoredNotice({ name: dialogGenre.name, spellings: result.ignored });
              after();
            } catch (error) {
              toast.error(errorMessage(error, "Couldn’t delete the genre."));
              throw error;
            }
          }}
        />
      )}
    </div>
  );
}
